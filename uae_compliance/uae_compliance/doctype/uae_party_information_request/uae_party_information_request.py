import frappe
from frappe import _
from frappe.model.document import Document

from uae_compliance.uae_compliance.party_request.approval import RequestApproval
from uae_compliance.uae_compliance.party_request.submission import DOCUMENT_FIELDS, SubmissionValidator
from uae_compliance.uae_compliance.party_request.uploads import LABELS


class UAEPartyInformationRequest(Document):
	def validate(self):
		previous = self.get_doc_before_save()
		if self.is_new():
			if not (
				self.flags.from_request_sender
				and self.recipient_email
				and self.token
				and self.expires_on
				and self.sent_on
			):
				frappe.throw(_("Use Send Information Request to create a personal link."))
		elif any(
			self.has_value_changed(field) for field in ("recipient_email", "token", "expires_on", "sent_on")
		):
			frappe.throw(_("The recipient, token and dates of an issued link cannot be edited."))

		status = previous.status if previous else "Sent"
		if self.status != status and not (
			self.flags.from_public_form and status == "Sent" and self.status == "Submitted"
		):
			frappe.throw(_("Use the request actions to change its status."))

		if status in ("Approved", "Rejected", "Expired"):
			frappe.throw(_("A closed information request cannot be edited."))

		if self.attach_documents_to_customer and status != "Submitted":
			frappe.throw(_("Only a reviewer can choose to attach documents to the customer."))
		if self.status == "Submitted":
			self.validate_submission()
			self.require_documents()
			self.validate_attachments()

	def validate_submission(self) -> None:
		SubmissionValidator(self).run()

	def require_documents(self, uploads=None) -> None:
		"""Check the incoming files before upload and the saved fields after reviewer edits."""
		needed = ["address_proof"]
		if self.customer_type != "Individual":
			needed.append("trade_licence")

		if self.trn:
			needed.append("vat_certificate")

		documents = self if uploads is None else uploads
		for fieldname in needed:
			if not documents.get(fieldname):
				frappe.throw(_("{0} is required.").format(_(LABELS[fieldname])), title=_("Missing Document"))

	def validate_attachments(self):
		attached = frappe.get_all(
			"File",
			filters={"attached_to_doctype": self.doctype, "attached_to_name": self.name, "is_private": 1},
			pluck="file_url",
		)
		for field in DOCUMENT_FIELDS:
			if self.get(field) and self.get(field) not in attached:
				frappe.throw(
					_("{0} must be a private file attached to this request.").format(_(LABELS[field]))
				)

	@frappe.whitelist(methods=["POST"])
	def approve(self) -> None:
		self.check_under_review()
		# frm.call includes unsaved edits. Save and validate exactly what will be applied.
		self.save()
		RequestApproval(self).run()
		self.db_set("status", "Approved")

	@frappe.whitelist(methods=["POST"])
	def reject(self, reason: str) -> None:
		self.check_under_review()
		if not isinstance(reason, str) or not reason.strip():
			frappe.throw(_("Enter the reason for the rejection."))

		self.db_set({"status": "Rejected", "rejection_reason": reason.strip()})

	def check_under_review(self) -> None:
		# A document method receives the browser's edits. Lock and authorize the
		# persisted request before accepting them, including on rejection.
		stored = frappe.get_doc(self.doctype, self.name, for_update=True, check_permission="write")
		if self.status != "Submitted" or stored.status != "Submitted" or self.customer != stored.customer:
			frappe.throw(_("Only a submitted request for the original customer can be reviewed."))
