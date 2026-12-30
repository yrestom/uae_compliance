import json
from unittest.mock import MagicMock, patch

import frappe
import requests

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.tests import make_einvoice_item
from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_DELIVERED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.asp_client import OutgoingDocument, ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import (
	MicrovistaASP,
	map_status,
	to_payload,
)
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError, ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase

TOKEN = {"success": True, "data": {"access_token": "tok-1"}}
POST = "uae_compliance.uae_compliance.einvoice.asp_clients.microvista.requests.post"


def reply(body, status=200):
	response = MagicMock()
	response.status_code = status
	response.json.return_value = body
	return response


def sales_page(*rows):
	return {"success": True, "data": {"paginationData": list(rows)}}


def sales_row(model, **overrides):
	return {
		"invoiceMasterId": "inv-9",
		"invoiceNumber": model["number"],
		"invoiceDate": frappe.utils.getdate(model["issue_date"]).strftime("%d-%m-%Y"),
		"sellerTRN": model["seller"]["trn"],
		"buyerTRN": model["buyer"]["trn"],
		"totalAmount": model["totals"]["tax_exclusive"],
		"taxAmount": model["totals"]["tax_total"],
		"totalCount": 1,
		**overrides,
	}


class TestMicrovista(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		self.provider = MicrovistaASP(
			ProviderConfig(
				company=self.company,
				environment="Sandbox",
				endpoint_url="https://sandbox-api-ae.microvistatech.com/",
				client_id="api-secret",
				client_secret="secret-key",
				extra={"client_code": "CC1"},
			)
		)
		frappe.cache().delete_value(self.provider._token_key())
		self.addCleanup(frappe.cache().delete_value, self.provider._token_key())

	def document(self):
		doc = self.invoice(submit=True)
		xml, _summary, model = build_document(doc)
		return OutgoingDocument(number=doc.name, uuid="u-1", xml=xml, model=model)

	def calls(self, post):
		return [c.args[0] for c in post.call_args_list]

	# ---------------------------------------------------------------- authentication

	def test_only_the_sandbox_api_is_verified(self):
		self.assertTrue(self.provider.validate_environment())
		for url in (
			"https://api.example",
			"https://sandbox-api-ae.microvistatech.com.example",
			"https://sandbox-api-ae.microvistatech.com:8443",
			"http://sandbox-api-ae.microvistatech.com",
		):
			self.provider.config.endpoint_url = url
			with self.subTest(url=url), patch(POST) as post:
				self.assertRaises(ProviderEnvironmentError, self.provider.validate_credentials)
				post.assert_not_called()

		self.provider.config.environment = "Production"
		self.provider.config.endpoint_url = "https://api.example"
		self.assertFalse(self.provider.validate_environment())

	def test_production_cannot_use_the_sandbox_even_on_retry_or_with_a_cached_token(self):
		document = self.document()
		self.provider.config.environment = "Production"
		key = self.provider._token_key()
		frappe.cache().set_value(key, "cached", expires_in_sec=300)
		self.addCleanup(frappe.cache().delete_value, key)
		with patch(POST) as post:
			self.assertRaises(ProviderEnvironmentError, self.provider.submit, document, "log")
			document.metadata["retrying"] = True
			self.assertRaises(ProviderEnvironmentError, self.provider.submit, document, "log")
			self.assertRaises(ProviderEnvironmentError, self.provider.fetch_inbound)
			self.assertRaises(ProviderEnvironmentError, self.provider.get_status, "1")
			post.assert_not_called()

	def test_a_redirect_cannot_move_the_credentials_to_another_environment(self):
		with patch(POST, return_value=reply({}, 307)) as post:
			self.assertRaisesRegex(ServiceProviderError, "redirected", self.provider.validate_credentials)
			self.assertFalse(post.call_args.kwargs["allow_redirects"])

	def test_the_token_is_fetched_once_and_cached(self):
		with patch(POST, side_effect=[reply(TOKEN), reply({"success": True, "data": {}})] * 2) as post:
			self.provider._call("get-invoice-status", json={})
			self.provider._call("get-invoice-status", json={})

		self.assertEqual(sum("generate-authtoken" in url for url in self.calls(post)), 1)
		headers = post.call_args_list[1].kwargs["headers"]
		self.assertEqual(headers["Authorization"], "Bearer tok-1")
		self.assertEqual(headers["x-clientCode"], "CC1")

	def test_refused_credentials(self):
		with patch(POST, return_value=reply({"success": False, "message": "Bad key"})):
			self.assertRaises(ServiceProviderError, self.provider.validate_credentials)

	def test_a_rejected_token_is_renewed_once(self):
		answers = [reply(TOKEN), reply({}, 401), reply({"success": True, "data": {"access_token": "tok-2"}})]
		answers.append(reply({"success": True, "data": {}}))
		with patch(POST, side_effect=answers) as post:
			body = self.provider._call("get-invoice-status", json={})

		self.assertTrue(body["success"])
		self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer tok-2")

	def test_transient_failures_are_distinguished(self):
		for outcome, error in (
			(requests.Timeout(), GatewayTimeoutError),
			(requests.ConnectionError("down"), ServiceProviderError),
			(reply({}, 429), ServiceProviderLimitExceededError),
			(reply({}, 503), ServiceProviderError),
		):
			effect = outcome if isinstance(outcome, Exception) else None
			with patch(POST, side_effect=effect, return_value=outcome):
				self.assertRaises(error, self.provider._send, "/x")

	# ---------------------------------------------------------------- submit

	def test_submit_returns_the_invoice_id(self):
		document = self.document()
		ok = {"success": True, "statusCode": 1, "data": "inv-1", "message": "Invoice saved successfully."}
		with patch(POST, side_effect=[reply(TOKEN), reply(ok)]) as post:
			result = self.provider.submit(document, "key")

		self.assertEqual(result.provider_reference, "inv-1")
		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.processing_details, "Processing")
		sent = post.call_args.kwargs["json"]
		self.assertEqual(sent["invoice"]["invoiceNumber"], document.number)
		self.assertEqual(sent["invoice"]["invoiceTypeCode"], "380")
		self.assertEqual(sent["seller"]["vatIdentifier"], document.model["seller"]["trn"])
		self.assertEqual(sent["payment"], [{"paymentMeansTypeCode": "1", "paymentDueDate": str(self.date)}])

	def test_a_validation_failure_is_a_rejection(self):
		failed = {
			"success": False,
			"statusCode": 3,
			"message": "Validation failed",
			"data": [{"message": "Buyer TRN is invalid"}],
		}
		with patch(POST, side_effect=[reply(TOKEN), reply(failed)]):
			with self.assertRaisesRegex(ProviderRejectedError, "Buyer TRN is invalid"):
				self.provider.submit(self.document(), "key")

	def submit_for_microvista(self):
		from uae_compliance.tests import disable_einvoicing, enable_einvoicing

		invoice = self.invoice(
			[{"item_code": "_Test EInv Service", "qty": 10, "rate": 750}], uae_invoice_type="Tax Invoice"
		)
		previous = enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://sandbox-api-ae.microvistatech.com/",
			client_id="api-secret",
			client_secret="secret-key",
			extra_config='{"client_code":"CC1"}',
		)
		self.addCleanup(disable_einvoicing, self.company, previous)
		with patch("frappe.enqueue"):
			invoice.submit()
		log = pipeline.get_log(invoice.name)
		return invoice, log

	def test_missing_buyer_vat_rejection_keeps_the_reason_and_guides_the_user(self):
		invoice, log = self.submit_for_microvista()
		# An invoice queued before the non-export TRN check may still receive this rejection.
		model = json.loads(log.payload)
		model["buyer"]["trn"] = ""
		log.db_set("payload", frappe.as_json(model))
		reason = "Buyer VAT identifier (IBT-049-1) is required."
		failed = {"success": True, "statusCode": 3, "data": [{"message": reason}]}
		with patch(POST, side_effect=[reply(TOKEN), reply(failed)]) as post:
			pipeline.submit_log(log.name)

		sent = post.call_args.kwargs["json"]
		self.assertEqual(sent["invoiceDetail"]["amountDueForPayment"], 7875)
		self.assertNotIn("vatIdentifier", sent["buyer"])
		log.reload()
		self.assertEqual(log.status, STATUS_REJECTED)
		self.assertIn(reason, log.errors)
		self.assertIn("TRN on the Customer", log.errors)
		self.assertIn("leave TRN blank and ask Microvista", log.errors)
		self.assertEqual(invoice.reload().uae_einvoice_status, STATUS_REJECTED)

	def test_buyer_guidance_is_specific_to_the_missing_domestic_trn(self):
		document = self.document()
		buyer = document.model["buyer"]
		reason = "Buyer VAT identifier (IBT-049-1) is required."
		for trn, country, message in (
			(buyer["trn"], "AE", reason),
			("", "IN", reason),
			("", "AE", "Buyer address is required."),
		):
			buyer["trn"] = trn
			buyer["address"]["country"] = country
			failed = {"success": True, "statusCode": 3, "data": message}
			with patch.object(self.provider, "_call", return_value=failed):
				with self.assertRaises(ProviderRejectedError) as error:
					self.provider.submit(document, "key")
			self.assertEqual(str(error.exception), message)

	def test_repeated_validation_errors_keep_the_field_and_first_seen_order(self):
		document = self.document()
		first = {"field": "Items[1].Name", "message": "Required"}
		second = {"field": "Items[2].Name", "message": "Required"}
		body = {"statusCode": 3, "data": [first, second, first, "Invalid date", "Invalid date"]}
		with (
			patch.object(self.provider, "_call", return_value=body),
			self.assertRaises(ProviderRejectedError) as exc,
		):
			self.provider.submit(document, "key")
		self.assertEqual(str(exc.exception), "Items[1].Name: Required; Items[2].Name: Required; Invalid date")

	def test_rule_errors_keep_different_rules_and_lines_and_the_original_response(self):
		timeout = {"errorText": "Timed out waiting for MLS from C3"}
		rule = {"errorId": "rule-a", "errorFieldName": "Line[1]", "errorText": "Required"}
		errors = [timeout] * 5 + [
			rule,
			dict(rule, errorId="rule-b"),
			dict(rule, errorFieldName="Line[2]"),
			rule,
		]
		body = {"success": True, "data": {"invoicestatuscode": 4, "invoiceErrors": errors}}
		with patch.object(self.provider, "_call", return_value=body):
			result = self.provider.get_status("inv-1")
		self.assertEqual(
			result.detail,
			"Timed out waiting for MLS from C3; rule-a: Line[1]: Required; rule-b: Line[1]: Required; rule-a: Line[2]: Required",
		)
		self.assertEqual(len(json.loads(result.raw_response)["data"]["invoiceErrors"]), 9)
		self.assertEqual(result.processing_details, "Correction Required")

	def test_city_length_rejections_keep_the_original_reason_and_explain_the_correction(self):
		document = self.document()
		reason = "Failed: Data too long for column 'p_City' at row 1"
		for body in (
			{"status": 400, "message": reason},
			{"statusCode": 3, "data": [{"message": reason}]},
		):
			with (
				patch.object(self.provider, "_call", return_value=body),
				self.assertRaises(ProviderRejectedError) as exc,
			):
				self.provider.submit(document, "key")
			for text in (reason, "City/Town", "64", "Customer Address"):
				self.assertIn(text, str(exc.exception))

	def test_a_bad_request_is_a_rejection(self):
		with patch(POST, side_effect=[reply(TOKEN), reply({"status": 400, "message": "Nope"})]):
			self.assertRaises(ProviderRejectedError, self.provider.submit, self.document(), "key")

	def test_a_missing_invoice_id_is_transient(self):
		with patch(POST, side_effect=[reply(TOKEN), reply({"success": True, "statusCode": 1})]):
			self.assertRaises(ServiceProviderError, self.provider.submit, self.document(), "key")

	def test_the_period_and_the_principal_are_sent(self):
		document = self.document()
		document.model["invoice_period"] = {"start": "2026-09-01", "end": "2026-09-30", "frequency": "MTH"}
		document.model["principal_id"] = "100987654300003"
		ok = {"success": True, "statusCode": 1, "data": "inv-2"}
		with patch(POST, side_effect=[reply(TOKEN), reply(ok)]) as post:
			self.provider.submit(document, "key")

		sent = post.call_args.kwargs["json"]["invoice"]
		self.assertEqual(sent["invoicingPeriodStartDate"], "2026-09-01")
		self.assertEqual(sent["invoicingPeriodEndDate"], "2026-09-30")
		self.assertEqual(sent["frequencyOfBilling"], "MTH")
		self.assertEqual(sent["principleID"], "100987654300003")
		items = post.call_args.kwargs["json"]["items"]
		self.assertTrue(items)
		for item in items:
			self.assertEqual(item["invoiceLinePeriodStartDate"], "2026-09-01")
			self.assertEqual(item["invoiceLinePeriodEndDate"], "2026-09-30")

	def test_no_line_period_without_an_invoice_period(self):
		items = to_payload(self.document().model)["items"]
		self.assertTrue(items)
		for item in items:
			self.assertNotIn("invoiceLinePeriodStartDate", item)
			self.assertNotIn("invoiceLinePeriodEndDate", item)

	def test_a_duplicate_number_is_recovered(self):
		document = self.document()
		duplicate = {
			"success": False,
			"statusCode": 3,
			"data": [{"message": "Invoice number already exists"}],
		}
		listing = sales_page(sales_row(document.model))
		status = {
			"success": True,
			"data": {"invoicestatuscode": 200, "invoicestatus": "Delivered", "ftastatus": "Delivered"},
		}
		with patch(POST, side_effect=[reply(TOKEN), reply(duplicate), reply(listing), reply(status)]):
			result = self.provider.submit(document, "key")

		self.assertEqual(result.provider_reference, "inv-9")
		self.assertEqual(result.status, STATUS_CLEARED)
		self.assertEqual(result.processing_details, "Delivery Confirmed")

	def test_a_recovered_invoice_not_yet_at_the_fta_is_not_cleared(self):
		document = self.document()
		duplicate = {"success": False, "statusCode": 3, "data": ["Invoice number already exists"]}
		listing = sales_page(sales_row(document.model, invoiceStatus=200))
		status = {
			"success": True,
			"data": {"invoicestatuscode": 200, "invoicestatus": "Delivered", "ftastatus": "Pending"},
		}
		with patch(POST, side_effect=[reply(TOKEN), reply(duplicate), reply(listing), reply(status)]):
			result = self.provider.submit(document, "key")

		self.assertEqual(result.status, STATUS_DELIVERED)

	def test_a_duplicate_not_yet_listed_remains_retryable(self):
		duplicate = {"success": True, "statusCode": 3, "data": "Invoice number already exists."}
		with patch(POST, side_effect=[reply(TOKEN), reply(duplicate), reply(sales_page())]):
			self.assertRaises(ServiceProviderError, self.provider.submit, self.document(), "key")

	def test_retry_recovers_delayed_rejection_without_reissuing_the_invoice(self):
		invoice, log = self.submit_for_microvista()
		model = json.loads(log.payload)
		listing = sales_page(sales_row(model, totalAmount=7500, taxAmount=375))
		status = {
			"success": True,
			"data": {
				"invoicestatuscode": 3,
				"invoicestatus": "Failed at C2",
				"invoiceErrors": [{"errorId": "ibr-102-ae", "errorText": "Additional VAT"}],
			},
		}
		answers = [reply(TOKEN), requests.Timeout(), reply(sales_page()), reply(listing), reply(status)]
		with patch(POST, side_effect=answers) as post:
			pipeline.submit_log(log.name)
			log.reload()
			self.assertEqual(log.status, "Generated")
			self.assertFalse(log.provider_reference)
			pipeline.retry_log(log.name)

		log.reload()
		self.assertEqual((log.status, log.provider_reference), ("Rejected", "inv-9"))
		self.assertEqual(log.status_detail, "ibr-102-ae: Additional VAT")
		self.assertEqual(invoice.reload().uae_einvoice_status, "Rejected")
		self.assertEqual(invoice.grand_total, 7875)
		self.assertEqual(
			[url.rsplit("/", 1)[-1] for url in self.calls(post)],
			[
				"generate-authtoken",
				"generate-invoice",
				"get-invoice-details",
				"get-invoice-details",
				"get-invoice-status",
			],
		)

	def test_retry_sends_after_confirming_absence(self):
		document = self.document()
		document.metadata["retrying"] = True
		saved = {"success": True, "statusCode": 1, "data": "inv-2"}
		with patch.object(self.provider, "_call", side_effect=[sales_page(), sales_page(), saved]) as call:
			self.assertEqual(self.provider.submit(document, "key").provider_reference, "inv-2")
		self.assertEqual(
			[c.args[0] for c in call.call_args_list],
			["get-invoice-details", "get-invoice-details", "generate-invoice"],
		)

		self.assertEqual(
			call.call_args.kwargs["json"]["payment"],
			[{"paymentMeansTypeCode": "1", "paymentDueDate": str(self.date)}],
		)

	def test_retry_requires_one_consistent_match_before_accepting_a_reference(self):
		document = self.document()
		document.metadata["retrying"] = True
		row = sales_row(document.model)
		other = dict(row, invoiceNumber="OTHER", invoiceMasterId="other")
		for listing in (
			{"success": True, "data": {}},
			sales_page(dict(row, totalCount=2)),
			sales_page(dict(row, totalCount=0)),
			sales_page(dict(other, totalCount=-1)),
			sales_page(dict(row, totalCount=2), dict(row, invoiceMasterId="inv-10", totalCount=2)),
			sales_page(dict(row, buyerTRN="different")),
			sales_page(dict(row, sellerTRN="different")),
			sales_page(dict(row, invoiceDate="01-01-2020")),
			sales_page(dict(row, totalAmount=2100)),
			sales_page(dict(row, taxAmount=0)),
			sales_page(other, dict(other, invoiceNumber="ANOTHER", invoiceMasterId="another")),
		):
			with (
				self.subTest(listing=listing),
				patch.object(self.provider, "_call", return_value=listing) as call,
			):
				self.assertRaises(ServiceProviderError, self.provider.submit, document, "key")
				self.assertEqual([c.args[0] for c in call.call_args_list], ["get-invoice-details"])

	def test_retry_checks_every_page_and_keeps_the_id_when_status_is_unavailable(self):
		document = self.document()
		document.metadata["retrying"] = True
		for count, starts in ((499, [0]), (500, [0]), (501, [0, 1]), (747, [0, 1]), (1001, [0, 1, 2])):
			rows = [
				{"invoiceMasterId": str(i), "invoiceNumber": str(i), "totalCount": count}
				for i in range(count - 1)
			]
			rows.append(sales_row(document.model, totalCount=count))
			pages = [sales_page(*rows[i : i + 500]) for i in range(0, count, 500)]
			with (
				self.subTest(count=count),
				patch.object(self.provider, "_call", side_effect=[*pages, GatewayTimeoutError()]) as call,
			):
				result = self.provider.submit(document, "key")
				self.assertEqual((result.status, result.provider_reference), ("Submitted", "inv-9"))
				self.assertEqual([c.kwargs["json"]["pageStart"] for c in call.call_args_list[:-1]], starts)
				self.assertEqual(call.call_args.args[0], "get-invoice-status")

	def test_retry_stops_on_an_inconsistent_second_page(self):
		document = self.document()
		document.metadata["retrying"] = True
		first = sales_page(
			*[{"invoiceMasterId": str(i), "invoiceNumber": str(i), "totalCount": 501} for i in range(500)]
		)
		for last in (
			first,
			sales_page(),
			sales_page(sales_row(document.model, totalCount=502)),
			sales_page(sales_row(document.model, totalCount=501, invoiceMasterId="")),
		):
			with patch.object(self.provider, "_call", side_effect=[first, last]) as call:
				self.assertRaises(ServiceProviderError, self.provider.submit, document, "key")
				self.assertEqual([c.args[0] for c in call.call_args_list], ["get-invoice-details"] * 2)

	def test_retry_recovers_a_new_invoice_when_the_count_lags_behind_the_rows(self):
		document = self.document()
		document.metadata["retrying"] = True
		row = sales_row(document.model)
		listing = sales_page(dict(row, invoiceNumber="OTHER", invoiceMasterId="other"), row)
		status = {"success": True, "data": {"invoicestatuscode": 3, "invoicestatus": "Failed at C2"}}
		with patch.object(self.provider, "_call", side_effect=[listing, status, GatewayTimeoutError()]):
			result = self.provider.submit(document, "key")
		self.assertEqual(
			(result.status, result.provider_reference, result.detail), ("Rejected", "inv-9", "Failed at C2")
		)

	# ---------------------------------------------------------------- status

	def test_processing_uses_the_invoice_not_the_request_code(self):
		both = "Awaiting Buyer Provider and FTA Confirmation"
		for code, text, expected in (
			(-100, "Waiting for C3 and C5 MLS", both),
			(None, "Waiting for C3 MLS and C5", both),
			(None, "Waiting for C3 and C5 MLS", both),
			("1", "", "Awaiting Buyer Provider Confirmation"),
			(None, "Waiting for C3 MLS", "Awaiting Buyer Provider Confirmation"),
			(2, "", "Awaiting FTA Confirmation"),
			(None, "Waiting for C5 MLS", "Awaiting FTA Confirmation"),
			(None, "Waiting", "Awaiting Confirmation"),
			(None, "Saved", None),
			(1, "Waiting for C5 MLS", None),
			(200, "Delivered Successfully", "Delivery Confirmed"),
			(None, "Delivered Successfully", "Delivery Confirmed"),
		):
			data = {"invoicestatus": text, "buyerstatus": text, "ftastatus": text}
			if code is not None:
				data["invoicestatuscode"] = code
			body = {"success": True, "statusCode": 1, "data": data}
			with self.subTest(data=data), patch.object(self.provider, "_call", return_value=body):
				result = self.provider.get_status("inv-1")
				self.assertEqual(result.processing_details, expected)
				self.assertEqual(result.detail, text)
				self.assertEqual(json.loads(result.raw_response), body)

	def test_delivery_does_not_prove_tax_acknowledgement(self):
		for fta, expected in ((None, "Delivery Confirmed"), ("Pending", "Awaiting FTA Confirmation")):
			data = {"invoicestatuscode": 200, "buyerstatus": "Delivered", "ftastatus": fta}
			with patch.object(self.provider, "_call", return_value={"success": True, "data": data}):
				self.assertEqual(self.provider.get_status("inv-1").processing_details, expected)

	def test_buyer_failure_can_coexist_with_an_fta_wait(self):
		data = {"invoicestatuscode": 4, "ftastatus": "Pending", "invoiceErrors": [{"errorText": "Refused"}]}
		with patch.object(self.provider, "_call", return_value={"success": True, "data": data}):
			result = self.provider.get_status("inv-1")
		self.assertEqual(result.status, STATUS_REJECTED)
		self.assertEqual(result.processing_details, "Awaiting FTA Confirmation")
		self.assertEqual(result.detail, "Refused")

	def test_withdrawal_needs_review(self):
		for code in (8, 9):
			body = {"success": True, "data": {"invoicestatuscode": code}}
			with patch.object(self.provider, "_call", return_value=body):
				result = self.provider.get_status("inv-1")
				self.assertEqual(result.status, STATUS_SUBMITTED)
				self.assertEqual(result.processing_details, "Review Required")
				self.assertTrue(result.action_required)

	def test_status_mapping(self):
		self.assertEqual(map_status(200, "Delivered Successfully", "Delivered")[0], STATUS_CLEARED)
		self.assertEqual(map_status(200, "Delivered", None)[0], STATUS_CLEARED)
		self.assertEqual(map_status(200, "Delivered", "Pending", "Delivered")[0], STATUS_DELIVERED)
		self.assertEqual(map_status(3, "Failed at ASP", None)[0], STATUS_REJECTED)
		for code in (4, 5, 6):
			self.assertEqual(map_status(code, "", None)[0], STATUS_REJECTED)
		self.assertEqual(map_status(None, "Failed validation", None)[0], STATUS_REJECTED)
		self.assertEqual(map_status(1, "Saved", None)[0], STATUS_SUBMITTED)

	def test_get_status_cleared(self):
		status = {
			"success": True,
			"data": {
				"invoicestatuscode": 200,
				"invoicestatus": "Delivered Successfully",
				"ftastatus": "Delivered",
			},
		}
		with patch(POST, side_effect=[reply(TOKEN), reply(status)]) as post:
			result = self.provider.get_status("inv-1")

		self.assertEqual(result.status, STATUS_CLEARED)
		self.assertEqual(post.call_args.kwargs["params"], {"invoiceId": "inv-1"})

	def test_a_failed_status_carries_the_rule_errors(self):
		status = {"success": True, "data": {"invoicestatuscode": 3, "invoicestatus": "Failed"}}
		errors = {"data": [{"errorId": "ibr-001-ae", "errorText": "Something wrong"}]}
		with patch(POST, side_effect=[reply(TOKEN), reply(status), reply(errors)]):
			result = self.provider.get_status("inv-1")

		self.assertEqual(result.status, STATUS_REJECTED)
		self.assertEqual(result.detail, "ibr-001-ae: Something wrong")

	def test_an_unusable_status_answer_is_transient(self):
		with patch(POST, side_effect=[reply(TOKEN), reply({"success": False, "message": "x"})]):
			self.assertRaises(ServiceProviderError, self.provider.get_status, "inv-1")

	# ---------------------------------------------------------------- inbound

	def test_inbound_skips_known_references_and_reads_the_rest(self):
		listing = {
			"data": {
				"paginationData": [
					{"invoiceMasterId": "known"},
					{
						"invoiceMasterId": "new-1",
						"invoiceNumber": "S-1",
						"invoiceType": "380",
						"invoiceDate": "05-10-2026",
						"sellerElectronicID": "1555555555",
						"buyerElectronicID": "0235:1234567890",
						"taxAmount": 5,
						"totalAmount": 105,
					},
				]
			}
		}
		detail = {"success": True, "data": {"Invoice": {"invoiceCurrencyCode": "AED"}, "Items": [{}, {}]}}
		with patch(POST, side_effect=[reply(TOKEN), reply(listing), reply(detail)]):
			documents = self.provider.fetch_inbound({"known"})

		self.assertEqual([d.provider_reference for d in documents], ["new-1"])
		model = documents[0].model
		self.assertEqual(model["issue_date"], "2026-10-05")
		self.assertEqual(model["lines"], 2)
		self.assertEqual((model["taxable"], model["tax_total"], model["payable"]), (100, 5, 105))
		self.assertEqual(model["kind"], "Invoice")
		# The list gives the bare scheme where it does not hold the buyer's id.
		self.assertEqual(model["seller_tin"], "1555555555")
		self.assertEqual(model["buyer_tin"], "1234567890")

	def test_inbound_keeps_the_invoice_currency_and_zero_amount_due(self):
		row = {"invoiceMasterId": "paid", "totalAmount": 900}
		detail = {
			"invoice": {"invoiceCurrencyCode": "US Dollar"},
			"invoiceDetail": {
				"invoiceTotalAmountWithoutTax": 900,
				"invoiceTotalTaxAmount": 45,
				"invoiceTotalAmountWithTax": "",
				"amountDueForPayment": 0,
			},
		}
		with patch(POST, side_effect=[reply(TOKEN), reply({"data": detail})]):
			model = self.provider.fetch_purchase(row).model

		self.assertEqual(model["currency"], "USD")
		self.assertEqual((model["taxable"], model["tax_total"], model["payable"]), (900, 45, 0))

	def test_inbound_falls_back_to_the_tax_inclusive_detail_total(self):
		row = {"invoiceMasterId": "unpaid", "totalAmount": 900, "taxAmount": 45}
		detail = {
			"Invoice": {"InvoiceCurrencyCode": "USD"},
			"InvoiceDetail": {"InvoiceTotalAmountWithTax": 945, "AmountDueForPayment": None},
		}
		with patch(POST, side_effect=[reply(TOKEN), reply({"data": detail})]):
			model = self.provider.fetch_purchase(row).model

		self.assertEqual(model["currency"], "USD")
		self.assertEqual((model["taxable"], model["tax_total"], model["payable"]), (900, 45, 945))

	def test_purchase_listing_restarts_once_for_the_complete_sandbox_count(self):
		rows = [{"invoiceMasterId": str(i), "totalCount": 1082} for i in range(1082)]
		with (
			patch.object(self.provider, "_purchase_rows", side_effect=[rows[:100], rows]) as listing,
			patch.object(self.provider, "_purchase_detail", return_value={}) as details,
		):
			documents = self.provider.fetch_inbound()

		self.assertEqual([call.args[2:] for call in listing.call_args_list], [(0, 100), (0, 1082)])
		self.assertEqual(len({doc.provider_reference for doc in documents}), 1082)
		self.assertEqual(details.call_count, 1082)

	def test_larger_counts_keep_a_bounded_page_size_after_restart(self):
		rows = [{"invoiceMasterId": str(i), "totalCount": 2100} for i in range(2100)]
		with patch.object(
			self.provider, "_purchase_rows", side_effect=[rows[:100], rows[:2000], rows[2000:]]
		) as listing:
			headers = self.provider.purchase_headers(self.provider.purchase_period())

		self.assertEqual([call.args[2:] for call in listing.call_args_list], [(0, 100), (0, 2000), (1, 2000)])
		self.assertEqual(len(headers), 2100)

	def test_capped_pages_advance_by_one_and_overlapping_ids_are_attempted_once(self):
		rows = [{"invoiceMasterId": ref, "totalCount": 4} for ref in "abcd"]
		known = {"a", "b"}
		with (
			patch.object(
				self.provider, "_purchase_rows", side_effect=[rows[:2], rows[1:3], rows[2:]]
			) as listing,
			patch.object(
				self.provider, "_purchase_detail", side_effect=[ServiceProviderError(), {}]
			) as details,
			patch("frappe.log_error"),
		):
			documents = self.provider.fetch_inbound(known)

		self.assertEqual([call.args[2] for call in listing.call_args_list], [0, 1, 2])
		self.assertEqual(known, {"a", "b"})
		self.assertEqual([call.args[0]["invoiceMasterId"] for call in details.call_args_list], ["c", "d"])
		self.assertEqual([doc.provider_reference for doc in documents], ["d"])
		self.assertEqual(self.provider.inbound_failures, 1)

	def test_full_page_without_a_total_needs_another_page_even_when_all_are_known(self):
		rows = [{"invoiceMasterId": str(i)} for i in range(100)]
		with patch.object(self.provider, "_purchase_rows", side_effect=[rows, []]) as listing:
			self.assertEqual(self.provider.fetch_inbound({str(i) for i in range(100)}), [])
		self.assertEqual([call.args[2] for call in listing.call_args_list], [0, 1])

	def test_an_incomplete_or_repeating_listing_fails_before_any_details(self):
		page = [{"invoiceMasterId": str(i)} for i in range(100)]
		capped = [{"invoiceMasterId": "a", "totalCount": 3}]
		for pages in ([page, page], [capped, capped], [capped, []], [[{"totalCount": 1}]]):
			listings = [{"data": {"paginationData": rows}} for rows in pages]
			with (
				self.subTest(pages=len(pages)),
				patch.object(self.provider, "_call", side_effect=listings),
				patch.object(self.provider, "_purchase_detail") as details,
			):
				self.assertRaises(ServiceProviderError, self.provider.fetch_inbound)
				details.assert_not_called()

	def test_a_failed_detail_fetch_is_skipped_and_the_others_are_received(self):
		listing = {
			"data": {
				"paginationData": [
					{"invoiceMasterId": "bad", "invoiceDate": "05-10-2026"},
					{"invoiceMasterId": "ok", "invoiceDate": "05-10-2026"},
				]
			}
		}
		detail = {"success": True, "data": {"Invoice": {"invoiceCurrencyCode": "AED"}, "Items": [{}]}}
		with (
			patch(POST, side_effect=[reply(TOKEN), reply(listing), reply({"success": False}), reply(detail)]),
			patch("frappe.log_error"),
		):
			documents = self.provider.fetch_inbound(set())

		self.assertEqual([d.provider_reference for d in documents], ["ok"])
		self.assertEqual(self.provider.inbound_failures, 1)

		with patch(POST, side_effect=[reply(listing), reply(detail)]):
			retried = self.provider.fetch_inbound({"ok"})
		self.assertEqual([d.provider_reference for d in retried], ["bad"])
		self.assertEqual(self.provider.inbound_failures, 0)

	def test_a_bare_scheme_is_not_taken_for_a_tin(self):
		from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import _tin

		self.assertEqual(_tin("0235"), "")
		self.assertEqual(_tin(None), "")
		self.assertEqual(_tin("0235:1005018055"), "1005018055")

	def test_a_failed_listing_is_an_error_not_an_empty_page(self):
		with patch(POST, side_effect=[reply(TOKEN), reply({"success": False, "message": "busy"})]):
			self.assertRaises(ServiceProviderError, self.provider.fetch_inbound, set())

	def test_a_failed_lookup_of_a_duplicate_is_retryable_not_a_rejection(self):
		duplicate = {"success": False, "statusCode": 3, "data": ["Invoice number already exists"]}
		with patch(POST, side_effect=[reply(TOKEN), reply(duplicate), reply({"success": False})]):
			with self.assertRaises(ServiceProviderError) as ctx:
				self.provider.submit(self.document(), "key")

		self.assertNotIsInstance(ctx.exception, ProviderRejectedError)

	# ---------------------------------------------------------------- configuration

	def test_a_missing_client_code_is_reported(self):
		self.provider.config.extra = {}
		with patch(POST) as post, self.assertRaisesRegex(ServiceProviderError, "client_code"):
			self.provider.validate_credentials()

		post.assert_not_called()

	def test_a_changed_account_does_not_reuse_the_old_token(self):
		old = self.provider._token_key()
		self.provider.config.client_secret = "another-key"

		self.assertNotEqual(self.provider._token_key(), old)

	# ---------------------------------------------------------------- payload

	def test_only_categories_on_the_invoice_are_sent(self):
		doc = self.invoice([{"item_code": "_Test EInv Service", "qty": 10, "rate": 750}])
		detail = to_payload(build_document(doc)[2])["invoiceDetail"]
		self.assertEqual(
			{key: value for key, value in detail.items() if key.startswith("tax")},
			{
				"taxableStandardRate": 7500,
				"taxAmountStandardRate": 375,
				"taxCategoryCodeStandardRate": "S",
				"taxCategoryRateStandardRate": 5,
			},
		)
		self.assertEqual(detail["invoiceTotalAmountWithTax"], 7875)
		mixed = self.invoice(
			[
				{"item_code": "_Test EInv Service", "rate": 150},
				{"item_code": "_Test EInv Zero", "rate": 100, "vat_rate": 0},
			]
		)
		detail = to_payload(build_document(mixed)[2])["invoiceDetail"]
		self.assertEqual(
			(
				detail["taxCategoryCodeZeroRated"],
				detail["taxCategoryRateZeroRated"],
				detail["taxAmountZeroRated"],
			),
			("Z", 0, 0),
		)
		self.assertIn("taxableStandardRate", detail)

	def test_only_a_passport_reports_the_issuing_country(self):
		_xml, _summary, model = build_document(self.invoice())
		model["buyer"].update(legal_type="Trade License", passport_country="AE")
		self.assertEqual(to_payload(model)["buyer"]["passportIssuingCountryCode"], "")
		model["buyer"].update(legal_type="Passport", passport_country="OM")
		self.assertEqual(to_payload(model)["buyer"]["passportIssuingCountryCode"], "OM")

	def test_legacy_box_uses_xbx_for_xml_and_payload_without_converting_quantity(self):
		frappe.db.savepoint("legacy_box")
		self.addCleanup(frappe.clear_document_cache, "UOM", "Box")
		self.addCleanup(frappe.db.rollback, save_point="legacy_box")
		frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "BX")
		item = make_einvoice_item("_Test EInv Box")
		item.reload()
		item.append("uoms", {"uom": "Box", "conversion_factor": 24})
		item.save()
		doc = self.invoice([{"item_code": item.name, "qty": 10, "uom": "Box", "rate": 120}])
		xml, _summary, model = build_document(doc)
		self.assertEqual(xml.count(b'unitCode="XBX"'), 2)
		self.assertEqual(model["lines"][0]["unit_code"], "XBX")
		line = to_payload(model)["items"][0]
		self.assertEqual(line["invoicedQuantityUnitOfMeasureCode"], "XBX")
		self.assertEqual(
			(line["invoicedQuantity"], line["itemNetPrice"], line["invoiceLineNetAmount"]), (10, 120, 1200)
		)
		self.assertEqual(frappe.db.get_value("UOM", "Box", "uae_uncefact_code"), "BX")

	def test_payload_keeps_required_buyer_keys_and_drops_other_empties(self):
		_xml, _summary, model = build_document(self.invoice(submit=True))
		payload = to_payload(model)

		for key in (
			"emailID",
			"postCode",
			"buyerCode",
			"contactNo",
			"addressLine2",
			"passportIssuingCountryCode",
		):
			self.assertIn(key, payload["buyer"])
			self.assertEqual(payload["buyer"][key], "")  # not null: the API reads null as missing

		self.assertEqual(payload["invoice"]["invoiceNumber"], model["number"])
		json.dumps(payload)

	def test_a_credit_note_names_its_original_in_the_nested_list(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original = self.invoice(submit=True)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].qty = -1
		credit.insert()

		payload = to_payload(build_document(credit)[2])

		invoice = payload["invoice"]
		self.assertEqual(invoice["invoiceTypeCode"], "381")
		self.assertEqual(payload["payment"], [])
		self.assertEqual(
			payload["seller"]["vatIdentifier"], frappe.db.get_value("Company", self.company, "uae_trn")
		)
		self.assertEqual(invoice["creditNoteReasonCode"], "DL8.61.1.D")
		self.assertEqual(
			invoice["precedingInvoices"],
			[
				{
					"precedingInvoiceReference": original.name,
					"precedingInvoiceIssueDate": str(frappe.utils.getdate(original.posting_date)),
				}
			],
		)
		self.assertNotIn("precedingInvoiceReference", invoice)
		self.assertNotIn("precedingInvoiceIssueDate", invoice)
		# Amounts are positive, as the provider requires.
		self.assertGreater(payload["items"][0]["invoicedQuantity"], 0)
		self.assertGreater(payload["invoiceDetail"]["invoiceTotalAmountWithTax"], 0)

	def test_free_zone_export_keeps_both_transaction_flags(self):
		from uae_compliance.tests import make_address

		abroad = make_address(
			"_Test Export Addr", "India", customer="_Test UAE Customer", state="Maharashtra"
		)
		doc = self.invoice(
			[{"item_code": "_Test EInv Zero", "rate": 500, "vat_rate": 0}],
			shipping_address_name=abroad.name,
			uae_is_free_zone_supply=1,
			uae_free_zone_beneficiary_id="189098765401003",
		)
		payload = to_payload(build_document(doc)[2])
		self.assertEqual(payload["invoice"]["invoiceTransactionTypeCode"], "10000001")
		self.assertEqual(payload["buyer"]["beneficiaryID"], "189098765401003")

	def test_an_invoice_has_no_preceding_invoices(self):
		_xml, _summary, model = build_document(self.invoice(submit=True))

		self.assertEqual(to_payload(model)["invoice"].get("precedingInvoices", []), [])

	def test_the_payload_follows_the_provider_s_rules_for_each_case(self):
		from uae_compliance.tests import make_einvoice_item

		make_einvoice_item("_Test EInv OOS", "Out of Scope")
		out_of_scope = to_payload(
			build_document(
				self.invoice(
					[
						{"item_code": "_Test EInv Service", "rate": 100},
						{"item_code": "_Test EInv OOS", "rate": 50, "vat_rate": 0},
					]
				)
			)[2]
		)
		line = out_of_scope["items"][1]
		self.assertEqual(line["invoicedItemTaxCategoryCode"], "O")
		self.assertNotIn("invoicedItemTaxRate", line)
		self.assertEqual(out_of_scope["invoiceDetail"]["taxCategoryCodeNotSubjectToVAT"], "O")
		self.assertNotIn("taxCategoryRateNotSubjectToVAT", out_of_scope["invoiceDetail"])

		exempt = to_payload(
			build_document(self.invoice([{"item_code": "_Test EInv Exempt", "rate": 300, "vat_rate": 0}]))[2]
		)
		self.assertEqual(exempt["invoice"]["invoiceTypeCode"], "480")
		self.assertEqual(exempt["invoiceDetail"]["taxCategoryCodeExempted"], "E")
		self.assertNotIn("taxCategoryRateExempted", exempt["invoiceDetail"])
		self.assertEqual(exempt["items"][0]["vatLineAmount"], 0.0)
		self.assertEqual(exempt["items"][0]["vatLineAmountInAED"], 0.0)

		zone = to_payload(
			build_document(
				self.invoice(uae_is_free_zone_supply=1, uae_free_zone_beneficiary_id="189098765401003")
			)[2]
		)
		self.assertEqual(zone["buyer"]["beneficiaryID"], "189098765401003")
		self.assertEqual(zone["invoice"]["invoiceTransactionTypeCode"], "10000000")

		deemed = to_payload(build_document(self.invoice(uae_is_deemed_supply=1))[2])
		self.assertEqual(deemed["payment"], [])

		ecommerce = to_payload(build_document(self.invoice(uae_is_ecommerce_supply=1))[2])
		self.assertEqual(ecommerce["delivery"]["uaeStateCodes"], "AUH")
		self.assertNotIn("deliverToCountrySubdivision", ecommerce["delivery"])
		self.assertTrue(ecommerce["delivery"]["deliverToAddressLine1"])
