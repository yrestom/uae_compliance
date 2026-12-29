# Phase 6 – E-invoicing (PINT AE)

- [x] Official PINT AE spec, XSD and Schematron confirmed and used in the tests; FTA/MoF timelines are in UAE_VERIFICATION.md
- [x] DocTypes: UAE Compliance Settings (provider, credentials, environment), UAE E-Invoice Log
- [x] Status lifecycle on Sales Invoice (Draft -> ... -> FTA Cleared)
- [x] `einvoice/pint_ae_builder.py`: UBL 2.1, CustomizationID `urn:peppol:pint:billing-1@ae-1`, tax category mapping S/Z/E
- [x] Tax category O (out of scope); exempt/out of scope only documents are types 480/81
- [x] Tax category AE (reverse charge) on sales (PR 6g), for oil, natural gas, pure hydrocarbons, electronic devices and precious metals and stones; metal scrap has no PINT code. The VAT 201 leaves such sales out (conservative: confirm with the FTA where the value belongs). There is no `G` in PINT AE
- [x] Credit notes (type 381), line-level VAT in AED
- [x] `einvoice/validators.py`: Python checks of the rules; the official XSD and Schematron run in the tests when supplied
- [x] `einvoice/asp_client.py` abstract base: submit (idempotency key), get_status, fetch_inbound, credit/cancel, validate_credentials; normalized status enum and error model
- [x] Provider registry + per-company provider selection in UAE Compliance Settings (credentials as Password fields, sandbox/production)
- [x] Mock/sandbox adapter (`asp_clients/mock.py`) used for tests; real adapters added later per provider, no schema changes
- [x] Retries and correlation IDs handled in the shared layer, not in adapters
- [x] Scheduler status polling (`scheduler_events`)
- [x] Inbound handling: documents received through the provider are logged (PR 6c); creating Purchase Invoices from them is not built
- [x] XML retention and permissions
- [x] Tests with sample documents (and the official Schematron/XSD when supplied)

## From verification (see ../UAE_VERIFICATION.md)
- [x] Pin PINT-AE v1.0.4; code lists and Schematron from resources.zip, XSD from OASIS UBL 2.1 (supplied to the tests through environment variables, not bundled)
- [x] Tax category codes S, E, O, AE, Z (no `G`)
- [x] Tax category N for the margin scheme (PR 6h). The code list file spells N with a Greek capital nu, but the Schematron rules and the official sample use the Latin letter, which is what is sent
- [x] Transaction-type flags: free trade zone, deemed supply, e-commerce, export and margin scheme
- [x] Transaction-type flags: summary (with its invoice period), continuous and disclosed agent billing (with the principal's TRN), checked against the official rules and the UBL schema. Microvista receives the period, frequency of billing and principal from its documentation's field names; summary, continuous and agent billing invoices were sent to its sandbox and Cleared (12 Oct 2026)
- [x] Invoice types 380/480, credit notes 381/81; TaxCurrencyCode AED + `aedtotal-incl-vat` document reference
- [x] Participant ID `0235:<TIN>` with predefined endpoints 9900000097/98/99; legal registration ID type (TL/EID/PAS/CD), with the issuing country for a passport
- [ ] [Self-billing](#deferred-self-billing) (389 and 261) is deferred.
- [x] No QR code; XML retained 5 years
- [x] 7-year retention for real estate: tick **Real Estate** on the Item and its invoices are kept 7 years (inbound documents are kept 5). The period is stored on the log; ticking the item later extends the logs already issued for it
- [x] Exclusions: B2C (customers that are individuals) are not e-invoiced; imports under the reverse charge are purchases and never produce a sales document
- [x] Other exclusions in the specification (exempt financial services, airline e-tickets, sovereign activity): the **E-Invoice Exclusion** on an Item is copied to an invoice whose rows all carry it, or is chosen on the invoice, and such an invoice is not sent. The app cannot tell these supplies apart by itself

## PR 6a: PINT AE XML builder and validators
- [x] Pin PINT-AE v1.0.4: builder follows the official samples; checked against the official Schematron and the OASIS UBL 2.1 schema (not bundled; see the architecture doc)
- [x] Tax category codes S, Z, E (no `G`; N for the margin scheme is not produced yet, so margin invoices are refused)
- [x] ProfileExecutionID flags for the margin scheme and exports; the other flags are not produced
- [x] Exports carry the delivery details (shipping address, else the customer's: ibr-152-ae), and a buyer abroad needs a state or province like a domestic one needs an emirate (ibr-144-ae); both found by the ClearTax sandbox (Phase 9) and now checked by the validators
- [x] Invoice 380 and credit note 381; TaxCurrencyCode AED, exchange rate and `aedtotal-incl-vat` reference for foreign currency
- [x] Participant ID `0235:<TIN>` with predefined endpoints 9900000098 (buyer not on the network) and 9900000099 (export); legal registration ID with type (TL, EID, PAS, CD) on Company and Customer
- [x] No QR code on the e-invoice
- [x] `UAE VAT` TRN default pattern now follows the specification (15 digits, starting with 1 and ending with 03)
- [x] Deemed supply, free trade zone beneficiary, e-commerce and out of scope documents (verified against the official rules and the Microvista sandbox)
- [x] Reverse charge documents for oil, natural gas, pure hydrocarbons, electronic devices and precious metals and stones (PR 6g)
- [x] Margin scheme documents, invoices and credit notes (PR 6h), verified against the official rules and the Microvista sandbox
- [x] Summary, continuous and agent billing documents

## Deferred self-billing

The project manager approved deferring this feature until the app is stable and the core invoicing workflows have been thoroughly tested. The user confirmed the decision on 26 December 2026.

- **As buyer**, issue a self-billed invoice (389) from Purchase Invoice or a self-billed credit note (261) from Purchase Return under a prior written agreement with the supplier. Use the PINT AE self-billing profile. Keep these options out of Sales Invoice.
- **As seller**, review incoming self-billed documents and match them to existing sales records or create the corresponding records. Do not send them again.
- **Before implementation**, retest both types in the Microvista sandbox. Retrieve each document and verify the stored type and the buyer and seller roles. On 12 October 2026, Microvista cleared a 389 submission, but `get-invoice-details-by-id` returned 380 for both account roles.

## PR 6b: provider framework and sending pipeline
- **UAE Compliance Settings** (one row per company: provider, environment, "E-Invoice From" date, endpoint, client ID, client secret as a Password, extra JSON configuration) and **UAE E-Invoice Log** (one per document: status, provider reference, idempotency key, attempts, next attempt, the XML, the provider's response, errors, retention date).
- **Providers:** adapters subclass `ASPClient` (submit an `OutgoingDocument` with an idempotency key, get status, fetch inbound, validate credentials). A document carries the PINT AE XML and the same invoice as a plain-data model (`PintAEBuilder.build_all`), because some providers (Microvista, for one) take the invoice's fields as JSON instead of an XML document, register with `@register_provider`, and are listed in `einvoice/registry.py`. The Mock adapter (behaviours `clear`, `reject`, `timeout`) is the only one so far. A real adapter is one file plus one line in the registry.
- **Statuses:** Pending, Pending Submission, Generated, Invalid, Submitted, Delivered, Cleared (terminal success: reported to the FTA), Rejected, Failed.
- **Flow:** before submission an in-scope invoice is built and checked, and an invoice that would be invalid is not issued (one the builder does not support yet is issued and logged as Invalid). Submission creates the log. The per-company option approved by the user on 24 December 2026 replaces unconditional queueing. By default, a valid invoice or credit note is queued on submission. With **Manual E-Invoice Submission** enabled, the posted document shows **Pending Submission** in the form and Sales Invoice filters. Choosing **Send E-Invoice** queues the document once. The scheduler (every five minutes) sends what is due, retries transient failures with backoff (1, 2, 4 ... minutes, up to the attempt limit) and polls sent documents until Cleared or Rejected. A provider's refusal is final; a manual **Retry** rebuilds the XML from the invoice as it is now.
- **Scope:** companies with e-invoicing enabled, invoices dated on or after "E-Invoice From", and customers that are not individuals (B2C is out of scope).
- **A sent e-invoice cannot be cancelled**; a credit note corrects it. The log cannot be deleted before its retention date (five years from the invoice date, extended to five years from clearance).
- Still open: inbound handling (PR 6c), `UAE VAT` reconciliation of e-invoice status in reports.

## PR 6c: inbound documents
- The scheduler fetches what each enabled company's provider holds for it (`ASPClient.fetch_inbound`) and logs each new document (by provider reference) as an Inbound UAE E-Invoice Log: number, UUID, type, date, sender name and TIN, currency, total, and the XML, kept for five years. The sender is matched to a Supplier by TIN, then by TRN. A document that cannot be read, or that is addressed to another TIN or TRN, is logged as Invalid with the reason.
- The user's approval of the inbound invoice proposal on 13 December 2026 replaces the earlier deferral of purchase preparation. Prepare a saved **UAE Inbound Invoice** automatically with original lines, supplier and item choices and a separate amount due. Retain each receipt, with one work document per seller and UUID within the company and environment. Keep uncertain types and invalid documents in the log. Recover historical Microvista details only for explicitly selected receipts.
- On 29 December 2026 the user approved **Revalidate** for an **Invalid** inbound log with saved XML. This replaces leaving these documents in the log after a local data correction. Recheck the original XML without deleting or fetching it again. Refresh remaining errors or prepare the document once through the normal receipt process. Keep the original receipt and retention date.
- The user's follow-up request on 13 December 2026 replaces the log-only treatment of supplier credit notes. Prepare **Credit Note** documents for types 381 and 81 with the provider's signs, amounts, reason and all preceding invoice numbers and dates. Identify a unique original inbound invoice even before booking. A volume discount can have no reference. See phase 8 for the approved Debit Note cases.
- On 29 December 2026 the user approved explicit allowances and charges on incoming invoices and credit notes for versions 15 and 16. This replaces checking XML amounts as if the quantity and unit price alone determined the line total. Apply line adjustments once to the quantity priced on its stated basis, then apply document adjustments to the matching VAT category and rate. A net unit price already includes its price discount. Preserve the supplier's original values and keep the existing HSN/SAC checks. For Microvista, use only reported adjustments. Missing totals, prepayments and rounding do not establish a discount.
- Acknowledging or disputing a received document and provider acknowledgements remain deferred.

## Providers
- [x] Microvista adapter (PR 6d), verified against its sandbox: submit, duplicate recovery, polling to Cleared, a credit note, the inbound listing (14 received documents), and every case of PRs 6f and 6g (480, out of scope, free trade zone, deemed, e-commerce, reverse charge)
- [ ] Production run with the live account (only the sandbox has been used)
- [x] Prepare received invoices for purchasing, with editable local supplier, item and UOM links.
- The user approved inbound unit matching phase 1 on 26 December 2026. Resolve the supplier unit separately from the purchase unit. This replaces the assumption that an unknown unit uses the selected purchase conversion. Recognize international names and codes, confirm ambiguous meanings in the row, preview conversions and reuse confirmations only across matching rows of this document. Keep order, receipt and original return quantities consistent. Cross-invoice matching remains deferred.
- On 26 December 2026 the user approved replacing the assumed price basis of one. When Microvista omits a line's price base quantity, suggest a value from its amounts where possible and require staff to confirm the original quantity before purchasing. Keep the source unchanged and reconcile the net amount even when units match. Missing or invalid original quantities need a correction.
- The same approval includes outbound Box compatibility. Default new Box codes to XBX and send legacy Box code BX as XBX. Preserve existing UOM records and custom codes. General code validation is deferred.
- On 26 December 2026 the user approved searching **UN/ECE Code** on the **UOM** form by name or code from the local unit catalogue. Save only the selected code and keep manual entry available. No extra step is required on invoices.
- [x] Offer an optional Purchase Order, Check Readiness, Create Purchase Invoice and Create Purchase Receipt. Staff review and save the native drafts.
- [x] Inbound: a received document's XML goes through the app's own PINT AE checks (the same ones used before sending: not the full Schematron) and is flagged Invalid with the problems; a document delivered as a model, without XML, is not checked. An unknown currency no longer stops the run
- [ ] Inbound: full validation of received documents against the official Schematron rules (not bundled; the checks run so far are a subset, so a Delivered document has not passed every rule)
- [ ] Inbound: acknowledge or dispute a received document. Microvista's API (v2.0 documentation and Postman collection) has no endpoint for it, only `get-purchase-invoice-details`; another provider may
