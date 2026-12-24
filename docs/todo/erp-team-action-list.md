# ERP Team Action List (BG e-invoicing tests)

Source: `BG_E-Invoicing_ERP_Team_Action_List.xlsx`. Decisions below were agreed point by point. Tick each item when it is done and committed.

The approved `UAE_E-Invoice_Validation_Proposal_Reviewed_EN.pdf` and the customer status decision of 17 December 2026 supersede the earlier rules in points 8, 12 and 15 for version 16.

## Make mandatory

- [x] **1. Company registration type** (High). Block at Company save and at Sales Invoice submit, for companies enabled in UAE E-Invoice Settings.
- [x] **2. Company licence authority** (High). Checked: the field is already required for Trade License (commit 598a277). Now also blocked at Company save and at invoice submit, together with point 1.
- [x] **3. Exemption reason code on Exempt lines** (High). An in-scope e-invoice needs an exemption code and description on each Exempt line at Save. Submit rechecks the invoice.
- [x] **4. Customer licence authority** (Medium). Required when the type is Trade License, for all customers. The form already enforced it; the server check is new.
- [x] **5. Customer passport country** (Medium). Required when the ID type is Passport, on the form and on the server.
- [x] **6. Customer registration type** (Medium). Required when a registration ID is entered, on the form and on the server. Existing customers with no type are listed in the UAE Master Data Issues report.
- [x] **7. Address emirate** (Medium). Required when the country is United Arab Emirates, on the form and on the server. Existing addresses with no emirate are listed in the UAE Master Data Issues report. For new addresses in Customer, Supplier and Address Quick Entry, the selected UAE emirate overrides the Address default. Without a selection, the existing UAE default still applies. Saving a new address outside the UAE clears the emirate and keeps State/Province. Existing address edits are unchanged (user decision on PR #11, 2026-12-13).
- [x] **8. Sales Invoice completeness** (High). After customer or address changes and defaulting, show one warning for missing buyer, address, invoice and item details. Link to the affected record, field or row. Require the company, billing and shipping addresses for in-scope invoices. Check each address by its own country. Block incomplete drafts, including imports and automated invoices, and recheck on Submit. Retain seller, date, consumer and transaction exclusions. The 17 December 2026 user decision after Microvista Sandbox tests replaces the dates-only rule for Continuous Supply in the approved proposal. For Microvista, entering either period date or Frequency of Billing requires all three fields. All three can be blank. A rejected invoice is corrected by cancellation and amendment under a new number.

## Create field

- [x] **9. VAT category for Exempt and Out-of-scope** (High). No new field. The category comes from the Item Tax Template. Checked: a wrong template was not caught when a zero template was overridden by the item; point 17 now blocks that.
- [x] **10. Exemption reason code master** (High). New DocType UAE Exemption Reason, seeded with the four FTA codes and maintained by finance. It is a Link on the Item Tax Template, the Item and the line items. The line takes the template value, else the item's, and is read again on every save. The row field is read-only.
- [x] **11. UOM UN/ECE code** (High). Added `UOM.uae_uncefact_code`. A patch fills blanks from the old dictionary, with Pkt as XPA. An in-scope draft cannot be saved when a UOM has no code, with no H87 fallback. Ctn, Bag, Tin, Bottle and Pcs are not in the old dictionary, so finance must enter their codes.
- [x] **12. Customer registration** (High). Require Buyer Category on Company customers. B2B and B2G companies worldwide need a primary address and explicit UAE VAT and Peppol answers. Require TRN for UAE VAT registration and TIN for UAE Peppol registration. A UAE primary address requires Legal Registration ID except for VAT-only registration. Require a nonblank reason for **Not subject** or **Mandatory From** for **Required from date** when Peppol Registered is No. Support Quick Entry and full form creation with the linked address. Flag existing gaps in UAE Master Data Issues. Leave existing answers blank until confirmed.
- [x] **13. Intra-group exclusion** (Medium). Added `exclude_intra_vat_group` and `intra_group_grace_end` to UAE E-Invoice Settings. A UAE Tax Group lists companies, so a sale is intra-group when the customer is an internal customer (Represents Company) of a company in the same group as the invoicing company. Set the end date to 31-Dec-2028 for 24 months from 1-Jan-2027.
- [x] **14. E-invoice applicability on the invoice** (Medium). Added `uae_einvoice_applicable` and `uae_einvoice_exclusion_reason`, read-only and set at submit for companies that send e-invoices.
- [x] **15. Buyer endpoint** (High). Use the registered buyer’s real address. For B2B and B2G companies off Peppol, route exports by delivery country to `9900000099`. Use `9900000098` domestically with a documented **Not subject** reason or a **Posting Date** strictly before **Mandatory From**. Require registration from that date for ordinary domestic sales. Preserve `9900000097` for deemed supplies. Keep all three codes out of buyer ID and TIN. Check the commercial document legal ID separately. On 17 December 2026 the user replaced the proposal’s TIN alternative after Microvista Sandbox rejected 12 non-export cases. Require an active buyer TRN for every in-scope Microvista non-export invoice and credit note, even with a TIN. Direct staff to contact Microvista for unregistered buyers. Keep the export exception and Customer registration rules. On 24 December 2026 the user required a verified buyer TIN in addition to TRN and legal ID for domestic Microvista invoices (480) using `9900000098`. This replaces the previous allowance to omit TIN in that case only. Sandbox rejected both Exempt and Out of Scope invoices without a TIN (`ibr-135-ae`) and cleared controls with one. Check the invoice on preview, save, submission and manual rebuild. Commercial credits (81) keep the existing rules.
- [ ] **16. PDF sent flag and setting** (Low). Deferred, not part of this pull request.

## Fix

- [x] **17. Item Tax Template overriding Zero and Exempt templates** (High). The old check missed it because the line took its category from the item's own 5% template. New check: a Sales Taxes and Charges Template that charges 0% VAT cannot be overridden by an item's Item Tax Template; the invoice cannot be saved.
- [x] **18. Customer disabling script** (High). Not in this app. Ignored.
- [x] **19. Header discount and extra charge rows** (Medium). Changed after testing. A header discount already exports correctly: ERPNext spreads it into the net amount of each row, for both "Net Total" and "Grand Total", and the e-invoice uses those amounts. So no document-level allowance was built. A charge row in the taxes table (freight) cannot get a VAT category, so submit is now blocked with a message to enter it as an item row.
- [x] **20. Cancellation after the e-invoice was attempted** (Medium). Added `block_cancellation_after_attempt` to UAE E-Invoice Settings (off by default). It blocks cancelling any invoice whose sending was attempted. The workflow button "Request for cancelation" is on the site, not in this app: finance adds the condition `not doc.uae_einvoice_status` to its transition (written in the user guide).
- [x] **21. Rounding method** (Medium). A warning when System Settings do not use Commercial Rounding, on saving UAE E-Invoice Settings with a company enabled and on submitting an e-invoice. The setting itself is not changed.
- [x] **22. Address country data** (Low). The UAE Master Data Issues report lists addresses whose country is another spelling of the UAE, such as "UAE". Nothing is changed.

## Other

- [x] **OCR review workflow.** `.github/workflows/ocr-review.yml`, copied from wahni-green/wahni_it. A review runs only when someone with write access opens the PR, marks it ready, adds the `ocr-review` label or comments `/ocr`.

## Notes

- Points 6, 7, 12 and 22 share the UAE Master Data Issues report. ERPNext can still populate default addresses before the invoice checks run.
