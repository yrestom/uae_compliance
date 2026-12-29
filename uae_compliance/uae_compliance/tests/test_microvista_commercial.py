from unittest.mock import patch

from uae_compliance.exceptions import GatewayTimeoutError, ServiceProviderError
from uae_compliance.tests import make_einvoice_item
from uae_compliance.uae_compliance.einvoice.asp_client import OutgoingDocument, ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import MicrovistaASP, to_payload
from uae_compliance.uae_compliance.einvoice.asp_clients.test_microvista import sales_page, sales_row
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase


class TestCommercialInvoice(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		self.provider = MicrovistaASP(ProviderConfig(company=self.company, environment="Sandbox"))
		self.exempt = {"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0}

	def _credit(self, original):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_credit_note_reason = "Cancelled"
		credit.uae_credit_note_reason_code = "DL8.61.1.A"
		return credit.insert()

	def test_commercial_documents_send_a_blank_seller_vat_identifier(self):
		make_einvoice_item("_Test EInv OOS", "Out of Scope")
		original = self.invoice([self.exempt], submit=True)
		for doc in (original, self.invoice([dict(self.exempt, item_code="_Test EInv OOS")])):
			model = build_document(doc)[2]
			payload = to_payload(model)
			self.assertEqual(payload["invoice"]["invoiceTypeCode"], "480")
			self.assertEqual(payload["seller"]["vatIdentifier"], "")
			self.assertEqual(
				payload["payment"], [{"paymentMeansTypeCode": "1", "paymentDueDate": str(self.date)}]
			)
			self.assertEqual(payload["buyer"]["vatIdentifier"], model["buyer"]["trn"])
			self.assertEqual(payload["seller"]["tin"], model["seller"]["endpoint"])
			self.assertEqual(payload["invoiceDetail"]["invoiceTotalAmountWithTax"], 600)

		credit = self._credit(original)
		mixed = self.invoice([self.exempt, {"item_code": "_Test EInv Service", "rate": 100}])
		for doc, expected in ((credit, "81"), (mixed, "380")):
			model = build_document(doc)[2]
			payload = to_payload(model)
			self.assertEqual(payload["invoice"]["invoiceTypeCode"], expected)
			self.assertTrue(model["seller"]["trn"])
			self.assertEqual(
				payload["seller"]["vatIdentifier"], "" if expected == "81" else model["seller"]["trn"]
			)
			self.assertEqual(payload["seller"]["tin"], model["seller"]["endpoint"])
			if expected == "81":
				self.assertEqual(payload["payment"], [])
			self.assertEqual(payload["items"][0]["taxExemptionReasonCode"], "DL8.46.1")
			self.assertEqual(payload["items"][0]["taxExemptionReasonText"], "Financial services")
		self.assertNotIn("taxExemptionReasonText", payload["items"][1])

	def test_volume_discount_keeps_the_erpnext_link_out_of_both_credit_note_types(self):
		for rows, code in ((None, "381"), ([self.exempt], "81")):
			with self.subTest(type_code=code):
				original = self.invoice(rows, submit=True)
				credit = self._credit(original)
				credit.uae_credit_note_reason = "Annual volume discount"
				credit.uae_credit_note_reason_code = "VD"
				credit.save()
				credit.reload()
				xml, _summary, model = build_document(credit)
				self.assertEqual(credit.return_against, original.name)
				self.assertNotIn(b"BillingReference", xml)
				self.assertIn(b"<cbc:ResponseCode>VD</cbc:ResponseCode>", xml)
				self.assertEqual(
					model["credit_note"],
					{"reason_code": "VD", "preceding_number": None, "preceding_date": None},
				)
				invoice = to_payload(model)["invoice"]
				self.assertEqual(invoice["invoiceTypeCode"], code)
				self.assertEqual(invoice["creditNoteReasonCode"], "VD")
				self.assertEqual(invoice["precedingInvoices"], [])

	def test_retry_verifies_the_only_matching_commercial_document_by_id(self):
		original = self.invoice([self.exempt], submit=True)
		for doc, code in ((original, "480"), (self._credit(original), "81")):
			with self.subTest(type_code=code):
				self._check_retry(doc, code)

	def _check_retry(self, doc, code):
		xml, summary, model = build_document(doc)
		document = OutgoingDocument(doc.name, summary["uuid"], xml, model)
		row = sales_row(model, sellerTRN=None, sellerElectronicID=None)
		number = {"InvoiceMasterId": "inv-9", "InvoiceNumber": doc.name, "InvoiceTypeCode": code}
		tin = model["seller"]["endpoint"]
		party = {"TIN": tin, "ElectronicAddress": tin}
		details = {"success": True, "data": {"Invoice": number, "Seller": party}}
		status = {"success": True, "data": {"invoicestatuscode": 200, "ftastatus": "Delivered"}}
		with patch.object(
			self.provider, "_call", side_effect=[GatewayTimeoutError(), sales_page(row), details, status]
		) as call:
			self.assertRaises(GatewayTimeoutError, self.provider.submit, document, "key")
			document.metadata["retrying"] = True
			result = self.provider.submit(document, "key")
		self.assertEqual((result.status, result.provider_reference), ("Cleared", "inv-9"))
		self.assertEqual(
			[c.args[0] for c in call.call_args_list],
			["generate-invoice", "get-invoice-details", "get-invoice-details-by-id", "get-invoice-status"],
		)
		self.assertEqual(call.call_args_list[2].kwargs["params"], {"invoiceId": "inv-9"})

		wrong_type = dict(number, InvoiceTypeCode="480" if code == "81" else "81")
		for bad_detail in (
			GatewayTimeoutError(),
			{"success": False},
			{"success": True, "data": {"Invoice": number}},
			{"success": True, "data": {"Invoice": wrong_type, "Seller": party}},
			{"success": True, "data": {"Invoice": dict(number, InvoiceMasterId="other"), "Seller": party}},
			{"success": True, "data": {"Invoice": number, "Seller": dict(party, TIN="different")}},
			{
				"success": True,
				"data": {"Invoice": number, "Seller": dict(party, ElectronicAddress="different")},
			},
		):
			with (
				self.subTest(detail=bad_detail),
				patch.object(self.provider, "_call", side_effect=[sales_page(row), bad_detail]),
			):
				self.assertRaises(ServiceProviderError, self.provider.submit, document, "key")

		for listing in (
			sales_page(dict(row, totalCount=2), dict(row, totalCount=2, invoiceMasterId="other")),
			sales_page(dict(row, sellerTRN="other")),
			sales_page(dict(row, totalAmount=700)),
		):
			with self.subTest(listing=listing), patch.object(self.provider, "_call", side_effect=[listing]):
				self.assertRaises(ServiceProviderError, self.provider.submit, document, "key")
