import json
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import add_years, getdate
from lxml import etree

from uae_compliance.tests import enable_einvoicing
from uae_compliance.uae_compliance.doctype.uae_compliance_settings import (
	test_company_actions,
	uae_compliance_settings,
)
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import _source_issues
from uae_compliance.uae_compliance.einvoice import inbound, pipeline
from uae_compliance.uae_compliance.einvoice.asp_clients import test_tronstride as tronstride
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import NAMESPACES, ROOTS, build_xml
from uae_compliance.uae_compliance.einvoice.registry import get_company_setting
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase

NS = {"cac": NAMESPACES["cac"], "cbc": NAMESPACES["cbc"]}


class TestInboundVAT(UnitTestCase):
	def test_credit_note_keeps_signed_quantities_and_all_preceding_invoices(self):
		xml = f"""<CreditNote xmlns="{ROOTS['CreditNote']}" xmlns:cac="{NS['cac']}" xmlns:cbc="{NS['cbc']}">
			<cbc:CreditNoteTypeCode>81</cbc:CreditNoteTypeCode>
			<cac:DiscrepancyResponse><cbc:ResponseCode>DL8.61.1.D</cbc:ResponseCode></cac:DiscrepancyResponse>
			<cac:BillingReference><cac:InvoiceDocumentReference>
				<cbc:ID>INV-42</cbc:ID><cbc:IssueDate>2026-10-05</cbc:IssueDate>
			</cac:InvoiceDocumentReference></cac:BillingReference>
			<cac:BillingReference><cac:InvoiceDocumentReference>
				<cbc:ID>INV-43</cbc:ID>
			</cac:InvoiceDocumentReference></cac:BillingReference>
			<cac:CreditNoteLine>
				<cbc:CreditedQuantity unitCode="H87">-1</cbc:CreditedQuantity>
				<cbc:LineExtensionAmount>-75</cbc:LineExtensionAmount>
				<cac:Item><cac:CommodityClassification><cbc:CommodityCode>G</cbc:CommodityCode>
				</cac:CommodityClassification></cac:Item>
			</cac:CreditNoteLine>
		</CreditNote>"""
		source = inbound.parse_document(xml.encode())["preparation"]
		self.assertEqual(source["credit_note_reason_code"], "DL8.61.1.D")
		self.assertEqual(
			source["preceding_invoices"],
			[
				{"invoice_number": "INV-42", "invoice_date": "2026-10-05"},
				{"invoice_number": "INV-43", "invoice_date": None},
			],
		)
		line = source["items"][0]
		self.assertEqual(line["item_type"], "G")
		self.assertEqual((line["qty"], line["source_uom"], line["net_amount"]), ("-1", "H87", "-75"))

	def test_foreign_invoice_uses_only_document_currency_vat(self):
		xml = f"""<Invoice xmlns="{ROOTS['Invoice']}" xmlns:cac="{NS['cac']}" xmlns:cbc="{NS['cbc']}">
			<cbc:ID>INV-USD</cbc:ID><cbc:UUID>uuid-usd</cbc:UUID>
			<cbc:DocumentCurrencyCode>USD</cbc:DocumentCurrencyCode>
			<cac:AccountingSupplierParty><cac:Party><cbc:EndpointID>1555555555</cbc:EndpointID>
			</cac:Party></cac:AccountingSupplierParty>
			<cac:TaxTotal><cbc:TaxAmount currencyID="AED">367.25</cbc:TaxAmount></cac:TaxTotal>
			<cac:TaxTotal><cbc:TaxAmount currencyID="USD">100.00</cbc:TaxAmount></cac:TaxTotal>
			<cac:InvoiceLine>
				<cbc:InvoicedQuantity unitCode="H87">2</cbc:InvoicedQuantity>
				<cbc:LineExtensionAmount currencyID="USD">2000.00</cbc:LineExtensionAmount>
				<cac:Item><cac:ClassifiedTaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent>
				</cac:ClassifiedTaxCategory></cac:Item>
				<cac:Price><cbc:PriceAmount currencyID="USD">1000</cbc:PriceAmount></cac:Price>
				<cac:ItemPriceExtension>
					<cac:TaxTotal><cbc:TaxAmount currencyID="AED">367.25</cbc:TaxAmount></cac:TaxTotal>
				</cac:ItemPriceExtension>
			</cac:InvoiceLine>
		</Invoice>"""
		details = inbound.parse_document(xml.encode())
		self.assertEqual(details["tax_total"], 100)
		self.assertEqual(details["preparation"]["items"][0]["tax_amount"], "")
		self.assertTrue(list(_source_issues(details, details["preparation"])))

		line_vat = '<cac:TaxTotal><cbc:TaxAmount currencyID="USD">100.00</cbc:TaxAmount></cac:TaxTotal>'
		details = inbound.parse_document(xml.replace("<cac:Item>", line_vat + "<cac:Item>").encode())
		self.assertEqual(details["preparation"]["items"][0]["tax_amount"], "100.00")
		self.assertFalse(list(_source_issues(details, details["preparation"])))


class TestInbound(PipelineTestCase):
	def _received_xml(self, seller_tin="1555555555", buyer_tin=None) -> str:
		"""An invoice as a supplier would have sent it to the company."""
		xml = etree.fromstring(build_xml(self.invoice())[0])
		seller = xml.xpath("cac:AccountingSupplierParty/cac:Party/cbc:EndpointID", namespaces=NS)[0]
		seller.text = seller_tin
		buyer = xml.xpath("cac:AccountingCustomerParty/cac:Party/cbc:EndpointID", namespaces=NS)[0]
		buyer.text = buyer_tin or frappe.db.get_value("Company", self.company, "uae_tin")
		buyer_trn = xml.xpath(
			"cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID", namespaces=NS
		)[0]
		buyer_trn.text = frappe.db.get_value("Company", self.company, "uae_trn")
		return etree.tostring(xml).decode()

	def _enable(self, **documents):
		enable_einvoicing(self.company)
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies[0].extra_config = json.dumps({"inbound": documents})
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

	def test_parse_reads_the_header(self):
		details = inbound.parse_document(self._received_xml().encode())

		self.assertEqual(details["kind"], "Invoice")
		self.assertEqual(details["type_code"], "380")
		self.assertEqual(details["seller_tin"], "1555555555")
		self.assertEqual(details["buyer_tin"], "1234567890")
		self.assertEqual(details["currency"], "AED")
		self.assertEqual(details["payable"], 2100)
		self.assertEqual(details["lines"], 1)

	def test_parse_refuses_what_is_not_an_invoice(self):
		self.assertRaises(ValueError, inbound.parse_document, b"<Order/>")
		self.assertRaises(ValueError, inbound.parse_document, b"<Invoice")

	def test_a_document_delivered_as_a_model_is_logged(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		model = {
			"kind": "Invoice",
			"type_code": "380",
			"number": "INV-9",
			"uuid": "u-9",
			"issue_date": "2026-10-01",
			"currency": "AED",
			"seller_tin": "1555555555",
			"seller_trn": "",
			"seller_name": "Model Seller",
			"buyer_tin": frappe.db.get_value("Company", self.company, "uae_tin"),
			"buyer_trn": "",
			"tax_total": 5,
			"payable": 105,
			"lines": 1,
		}
		enable_einvoicing(self.company)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.fetch_inbound",
			return_value=[InboundDocument("MODEL-1", model=model)],
		):
			self.assertEqual(inbound.receive(self.company), 1)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "MODEL-1"})
		self.assertEqual((log.status, log.document_number, log.total_amount), ("Delivered", "INV-9", 105))
		self.assertEqual(log.xml, "")
		self.assertEqual(json.loads(log.payload)["seller_name"], "Model Seller")

	def test_references_already_logged_are_passed_to_the_provider(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		enable_einvoicing(self.company)
		seen = []

		def fetch(self_, known_references=None):
			seen.append(set(known_references))
			return [
				InboundDocument(
					"KNOWN-1",
					model={
						"kind": "Invoice",
						"number": "A",
						"issue_date": "2026-10-01",
						"seller_tin": "",
						"seller_trn": "",
						"seller_name": "",
						"buyer_tin": "",
						"buyer_trn": "",
						"currency": "AED",
						"payable": 1,
						"uuid": "x",
						"type_code": "380",
						"tax_total": 0,
						"lines": 1,
					},
				)
			]

		with patch("uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.fetch_inbound", fetch):
			inbound.receive(self.company)
			inbound.receive(self.company)

		# Other tests of this class leave documents behind, so only what this one logged is checked.
		self.assertNotIn("KNOWN-1", seen[0])
		self.assertIn("KNOWN-1", seen[1])

	def test_a_received_document_is_logged(self):
		self._enable(**{"REF-1": self._received_xml()})

		self.assertEqual(inbound.receive(self.company), 1)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-1"})
		self.assertEqual((log.direction, log.status), ("Inbound", "Delivered"))
		self.assertEqual((log.document_type, str(log.document_date)), ("Invoice", str(self.date)))
		self.assertEqual((log.party_tin, log.total_amount, log.currency), ("1555555555", 2100, "AED"))
		self.assertEqual((log.taxable_amount, log.tax_amount), (2000, 100))
		self.assertEqual(log.errors, "")
		self.assertIn("<Invoice", log.xml)
		work = frappe.get_doc("UAE Inbound Invoice", {"einvoice_log": log.name})
		(line,) = work.items
		self.assertEqual(
			(line.qty, line.source_uom, line.price, line.net_amount, line.tax_amount),
			(2, "H87", 1000, 2000, 100),
		)
		self.assertEqual(work.grand_total, 2100)
		self.assertEqual(work.status, "Needs Review")

	def test_volume_discount_xml_can_arrive_without_a_reference(self):
		xml = (
			self._received_xml()
			.replace(ROOTS["Invoice"], ROOTS["CreditNote"])
			.replace("<Invoice ", "<CreditNote ")
			.replace("</Invoice>", "</CreditNote>")
			.replace("InvoiceLine", "CreditNoteLine")
			.replace("InvoicedQuantity", "CreditedQuantity")
			.replace(
				"<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>",
				"<cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>"
				"<cac:DiscrepancyResponse><cbc:ResponseCode>VD</cbc:ResponseCode></cac:DiscrepancyResponse>",
			)
		)
		self._enable(**{"REF-VD": xml})
		self.assertEqual(inbound.receive(self.company), 1)
		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-VD"})
		self.assertEqual(log.status, "Delivered", log.errors)
		doc = frappe.get_doc("UAE Inbound Invoice", {"einvoice_log": log.name})
		self.assertEqual(
			(doc.credit_note_reason_code, doc.items[0].qty, doc.status), ("VD", 2, "Needs Review")
		)

	def test_tronstride_fetch_reports_unavailable_xml_and_retries_only_missing_documents(self):
		frappe.db.savepoint("before_tronstride_fetch")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="before_tronstride_fetch")
		first, second = self._received_xml().encode(), self._received_xml().encode()
		manager = test_company_actions.make_manager()
		self.enterContext(self.set_user(manager))
		enable_einvoicing(
			self.company,
			provider="Tronstride",
			client_id="20",
			client_secret="test-secret",
			endpoint_url="https://tronstride.example/v1",
		)
		row = get_company_setting(self.company)
		both = tronstride.listing([{"id": 1}, {"id": 2}])
		missing = tronstride.reply({"errorKey": "Document not found"}, status=404)
		fake = tronstride.FakeTronstride(
			{
				("GET", "/eInvoiceEntry"): [both, both, both, tronstride.listing([])],
				("GET", "/print/orgxml/1"): [missing, missing, tronstride.reply(content=first)],
				("GET", "/print/orgxml/2"): [tronstride.reply(content=second)],
			}
		)
		self.enterContext(patch(tronstride.REQUEST, fake))
		self.enterContext(patch.object(frappe.local.db, "commit"))
		self.enterContext(patch.object(frappe, "publish_realtime"))
		filters = {"company": self.company, "provider": "Tronstride", "direction": "Inbound"}
		purchases = frappe.db.count("Purchase Invoice", {"company": self.company})

		def check_fetch(indicator, logged):
			uae_compliance_settings._run_action(
				"fetch", row.name, self.company, row.provider, row.environment
			)
			result = test_company_actions.action_messages()[-1]
			self.assertEqual(result["user"], manager)
			self.assertTrue(result["after_commit"])
			self.assertEqual(result["message"]["indicator"], indicator)
			message = result["message"]["message"]
			self.assertIn(f"{self.company}: {logged}.", message)
			if indicator != "green":
				self.assertIn("could not be fetched: 1.", message)
				self.assertIn("Fetch Purchase Invoices again", message)
				self.assertNotIn("Error Log", message)

		check_fetch("orange", 1)
		self.assertEqual(
			frappe.get_all("UAE E-Invoice Log", filters=filters, fields=["provider_reference", "status"]),
			[{"provider_reference": "2", "status": "Delivered"}],
		)
		check_fetch("red", 0)
		check_fetch("green", 1)
		check_fetch("green", 0)
		self.assertCountEqual(
			frappe.get_all("UAE E-Invoice Log", filters=filters, pluck="provider_reference"), ["1", "2"]
		)
		self.assertEqual(frappe.db.count("Purchase Invoice", {"company": self.company}), purchases)

	def test_a_document_that_breaks_the_specification_is_flagged(self):
		xml = self._received_xml().replace("<cbc:DocumentCurrencyCode>AED<", "<cbc:DocumentCurrencyCode>x<")
		self._enable(**{"REF-SPEC": xml, "REF-SPEC-NEXT": self._received_xml()})
		self.assertEqual(inbound.receive(self.company), 2)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-SPEC"})
		self.assertEqual(log.status, "Invalid")
		self.assertIn("Specification: ", log.errors)
		self.assertIn("currency", log.errors)
		self.assertIn("is not known", log.errors)

		# The next document is still received.
		next_log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-SPEC-NEXT"})
		self.assertEqual(next_log.status, "Delivered")

	def test_the_same_document_is_not_logged_twice(self):
		self._enable(**{"REF-2": self._received_xml()})
		frappe.db.savepoint("before_receive")

		self.assertEqual(inbound.receive(self.company), 1)
		self.assertEqual(inbound.receive(self.company), 0)
		self.assertEqual(frappe.db.count("UAE E-Invoice Log", {"provider_reference": "REF-2"}), 1)
		frappe.db.rollback(save_point="before_receive")
		self.assertFalse(frappe.db.exists("UAE E-Invoice Log", {"provider_reference": "REF-2"}))

	def test_the_sender_is_matched_to_a_supplier_by_tin(self):
		frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": "_Test Sender", "uae_tin": "1555555555"}
		).insert()
		self._enable(**{"REF-3": self._received_xml()})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-3"})
		self.assertEqual(log.supplier, "_Test Sender")

	def test_an_unknown_sender_has_no_supplier(self):
		self._enable(**{"REF-4": self._received_xml(seller_tin="1666666666")})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-4"})
		self.assertFalse(log.supplier)

	def test_a_document_for_someone_else_is_flagged(self):
		self._enable(**{"REF-5": self._received_xml(buyer_tin="1777777777")})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-5"})
		self.assertEqual(log.status, "Invalid")
		self.assertIn("1777777777", log.errors)

	def _invalid_receipt(self, xml):
		frappe.db.savepoint("before_revalidate")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="before_revalidate")
		self.enterContext(self.set_user(test_company_actions.make_manager()))
		self.enterContext(patch.object(frappe.local.db, "commit"))
		self._enable(**{"TO-REVALIDATE": xml})
		self.assertEqual(inbound.receive(self.company), 1)
		log = frappe.get_doc(inbound.LOG, {"provider_reference": "TO-REVALIDATE"})
		self.assertEqual(log.status, "Invalid")
		return log

	def test_revalidate_after_correcting_company_prepares_one_receipt_without_fetching(self):
		log = self._invalid_receipt(self._received_xml(buyer_tin="1777777777"))
		original = (log.xml, log.uuid, log.provider_reference, log.retain_until)
		frappe.db.set_value("Company", self.company, "uae_tin", "1777777777")
		with patch.object(inbound, "build_client") as client:
			self.assertEqual(inbound.revalidate(log.name), "Delivered")
			self.assertRaises(frappe.ValidationError, inbound.revalidate, log.name)
			client.assert_not_called()

		log.reload()
		self.assertEqual((log.xml, log.uuid, log.provider_reference, log.retain_until), original)
		self.assertEqual((log.status, log.errors), ("Delivered", ""))
		(invoice,) = frappe.get_all(inbound.INVOICE, filters={"einvoice_log": log.name}, pluck="name")
		self.assertEqual(log.status_detail, invoice)
		self.assertEqual(frappe.get_doc(inbound.INVOICE, invoice).uuid, log.uuid)

	def test_revalidate_uses_stored_xml_and_refreshes_remaining_errors(self):
		xml = self._received_xml(buyer_tin="1777777777")
		bad = xml.replace("<cbc:DocumentCurrencyCode>AED<", "<cbc:DocumentCurrencyCode>x<")
		log = self._invalid_receipt(bad)
		self.assertIn("1777777777", log.errors)
		frappe.db.set_value("Company", self.company, "uae_tin", "1777777777")
		self.assertEqual(frappe.call(inbound.revalidate, name=log.name, xml=xml), "Invalid")
		log.reload()
		self.assertEqual(log.xml, bad)
		self.assertNotIn("1777777777", log.errors)
		self.assertIn("is not known", log.errors)
		self.assertIn("Specification:", log.errors)
		self.assertFalse(frappe.db.exists(inbound.INVOICE, {"einvoice_log": log.name}))

	def test_revalidate_refuses_outbound_and_missing_xml(self):
		log = self._invalid_receipt(self._received_xml(buyer_tin="1777777777"))
		for values in ({"direction": "Outbound"}, {"direction": "Inbound", "xml": ""}):
			frappe.db.set_value(inbound.LOG, log.name, values)
			self.assertRaises(frappe.ValidationError, inbound.revalidate, log.name)
		self.assertFalse(frappe.db.exists(inbound.INVOICE, {"einvoice_log": log.name}))

	def test_a_document_that_cannot_be_read_is_logged_as_invalid(self):
		self._enable(**{"REF-6": "<not xml"})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-6"})
		self.assertEqual(log.status, "Invalid")
		self.assertTrue(log.errors)

	def _model(self, **changes):
		model = {
			"kind": "Invoice",
			"type_code": "380",
			"number": "INV-X",
			"uuid": "u-x",
			"issue_date": "2026-10-01",
			"currency": "AED",
			"seller_tin": "1555555555",
			"seller_trn": "",
			"seller_name": "Model Seller",
			"buyer_tin": "",
			"buyer_trn": "",
			"tax_total": 0,
			"payable": 1,
			"lines": 1,
		}
		model.update(changes)
		return model

	def _receive_models(self, documents):
		enable_einvoicing(self.company)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.fetch_inbound",
			return_value=documents,
		):
			return inbound.receive(self.company)

	def test_a_bad_date_is_logged_as_invalid_without_stopping_the_others(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		received = self._receive_models(
			[
				InboundDocument("BADDATE-1", model=self._model(issue_date="2026-99-99")),
				InboundDocument("GOOD-1", model=self._model()),
			]
		)

		self.assertEqual(received, 2)
		bad = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "BADDATE-1"})
		self.assertEqual(bad.status, "Invalid")
		self.assertTrue(bad.retain_until)
		self.assertEqual(
			frappe.db.get_value("UAE E-Invoice Log", {"provider_reference": "GOOD-1"}, "status"), "Delivered"
		)

	def test_a_model_missing_keys_is_logged_as_invalid(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		model = self._model()
		del model["seller_name"]
		self._receive_models([InboundDocument("PARTIAL-1", model=model)])

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "PARTIAL-1"})
		self.assertEqual(log.status, "Invalid")
		self.assertIn("seller_name", log.errors)

	def test_an_unreadable_document_still_has_a_retention_date(self):
		self._enable(**{"REF-8": "<not xml"})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-8"})
		self.assertGreaterEqual(getdate(log.retain_until), add_years(getdate(), 5))
		self.assertRaises(frappe.ValidationError, log.delete)

	def test_a_reference_repeated_in_one_response_is_logged_once(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		received = self._receive_models(
			[InboundDocument("DUP-1", model=self._model()), InboundDocument("DUP-1", model=self._model())]
		)

		self.assertEqual(received, 1)
		self.assertEqual(frappe.db.count("UAE E-Invoice Log", {"provider_reference": "DUP-1"}), 1)

	def test_references_of_another_environment_do_not_hide_new_documents(self):
		from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

		self._receive_models([InboundDocument("ENV-1", model=self._model())])
		frappe.db.set_value("UAE E-Invoice Log", {"provider_reference": "ENV-1"}, "environment", "Production")

		received = self._receive_models([InboundDocument("ENV-1", model=self._model())])

		self.assertEqual(received, 1)

	def test_received_documents_are_retained(self):
		self._enable(**{"REF-7": self._received_xml()})
		inbound.receive(self.company)

		log = frappe.get_doc("UAE E-Invoice Log", {"provider_reference": "REF-7"})
		self.assertRaises(frappe.ValidationError, log.delete)

	def test_nothing_is_fetched_for_a_company_that_is_not_enabled(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		self.assertEqual(inbound.receive(self.company), 0)

	def test_the_scheduler_fetches_inbound_documents(self):
		from unittest.mock import patch

		self._enable(**{"REF-8": self._received_xml()})
		for target in ("commit", "rollback"):
			patcher = patch.object(frappe.db, target)
			patcher.start()
			self.addCleanup(patcher.stop)

		pipeline.process_pending()

		self.assertTrue(frappe.db.exists("UAE E-Invoice Log", {"provider_reference": "REF-8"}))


class TestInboundOneAtATime(PipelineTestCase):
	def test_a_run_commits_before_the_company_is_free_for_the_next(self):
		order = []
		with (
			patch.object(inbound, "receive", side_effect=lambda company: order.append("fetch") or 2),
			patch.object(frappe.db, "commit", side_effect=lambda: order.append("commit")),
			patch.object(inbound, "filelock") as lock,
		):
			lock.return_value.__enter__.side_effect = lambda: order.append("acquire")
			lock.return_value.__exit__.side_effect = lambda *args: order.append("release")
			received = inbound.receive_one_at_a_time(self.company)

		self.assertEqual(received, 2)
		self.assertEqual(order, ["acquire", "commit", "fetch", "commit", "release"])
		self.assertIn(self.company.lower().replace(" ", "_"), lock.call_args.args[0])
