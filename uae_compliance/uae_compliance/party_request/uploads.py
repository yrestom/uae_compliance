"""Saves the documents a customer uploads on the public form."""

import frappe
from frappe import _

from uae_compliance.uae_compliance.party_request.submission import DOCUMENT_FIELDS

MAX_BYTES = 5 * 1024 * 1024
# Extension and the first bytes a file of that type starts with.
SIGNATURES = {
	"pdf": (b"%PDF",),
	"png": (b"\x89PNG",),
	"jpg": (b"\xff\xd8\xff",),
	"jpeg": (b"\xff\xd8\xff",),
}
LABELS = {
	"trade_licence": "Trade Licence",
	"vat_certificate": "VAT / CT Registration Certificate",
	"address_proof": "Address Proof",
}


class UploadSaver:
	"""Attaches each uploaded file privately to the request and returns its URL by field."""

	def __init__(self, request_doc, files):
		self.request_doc = request_doc
		self.files = files

	def save_all(self) -> dict[str, str]:
		uploads = {field: self.files.get(field) for field in DOCUMENT_FIELDS}
		uploads = {field: upload for field, upload in uploads.items() if upload and upload.filename}
		self.request_doc.require_documents(uploads)

		# Validate the full batch before writing any files.
		contents = {}
		for field, upload in uploads.items():
			contents[field] = upload.read(MAX_BYTES + 1)
			self.check(field, upload.filename, contents[field])

		return {
			field: self.insert_file(field, upload.filename, contents[field]).file_url
			for field, upload in uploads.items()
		}

	def insert_file(self, fieldname: str, filename: str, content: bytes):
		try:
			return self.build_file(fieldname, filename, content).insert(ignore_permissions=True)
		except frappe.ValidationError:
			raise
		except Exception:
			# Frappe reads a PDF for scripts, and a damaged one raises a library error.
			frappe.throw(_("{0} could not be read. Upload another file.").format(_(LABELS[fieldname])))

	def build_file(self, fieldname: str, filename: str, content: bytes):
		return frappe.get_doc(
			{
				"doctype": "File",
				"file_name": filename,
				"content": content,
				"is_private": 1,
				"attached_to_doctype": self.request_doc.doctype,
				"attached_to_name": self.request_doc.name,
				"attached_to_field": fieldname,
			}
		)

	def check(self, fieldname: str, filename: str, content: bytes) -> None:
		label = _(LABELS[fieldname])
		extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
		if len(content) > MAX_BYTES:
			frappe.throw(_("{0} must be at most 5 MB.").format(label))

		if extension not in SIGNATURES or not content.startswith(SIGNATURES[extension]):
			frappe.throw(_("{0} must be a PDF, PNG or JPG file.").format(label))
