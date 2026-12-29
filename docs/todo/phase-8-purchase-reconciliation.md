# Phase 8 – Purchase reconciliation

Modelled on India Compliance's purchase reconciliation: the supplier-side record is the received e-invoice (an inbound UAE E-Invoice Log), the books side is the Purchase Invoice.

- [x] Taxable and VAT amounts stored on received e-invoices (from the XML, or worked out from the total and the VAT for a provider's list)
- [x] Matching per supplier, rule by rule, each document claimed once: exact (number, date, amounts), suggested (close number and date, or the same number with another date), stored as links
- [x] Mismatch candidates (close number, or the same amounts and date) shown for the user to link, never stored
- [x] Tolerance: AED 1 for the taxable amount and the VAT together (fixed)
- [x] Invoices and credit notes are matched apart; the same currency is required; reverse charge, GCC and import purchases are left out
- [x] Link, unlink, ignore and restore; a cancelled Purchase Invoice releases its e-invoice
- [x] Report **UAE Purchase Reconciliation** with Run Matching and the actions, and an Excel export from the report
- [x] Tests (matching rules, tolerance, actions, report rows, non-UAE company)
- [x] Warning on the UAE VAT Return (when generated and before filing) when Purchase Invoices of the period carry input VAT and have no matching received e-invoice; only for companies that receive e-invoices, and ignored invoices are left out. A warning only, filing is not blocked
- The user's approval of the inbound invoice proposal on 13 December 2026 replaces the earlier deferral of purchase creation. A received invoice has a saved preparation record. Staff choose when to open native purchase drafts. Link the order and existing purchases by line, allow partial receipts before billing together, and count stock posted by Update Stock once. Review price and tax differences independently of the matching tolerance. Only a submitted Purchase Invoice can be matched.
- [x] Use the supplier selected on **UAE Inbound Invoice** for matching when the log lacks a supplier. Review conflicting selections and preserve the original sender, log supplier and existing matches.
- The user's approval on 13 December 2026 replaces the deferral of Debit Note drafts for a service cancellation or quantity return against one submitted original Purchase Invoice. Keep **Update Stock** off by default and create no automatic payment. A cancelled zero-rated AED 75 service gives a draft of AED −75. One chair from INV-42 gives AED −450 net and AED −22.50 VAT. Price or tax adjustments, volume discounts, multiple or ambiguous originals and unresolved lines require manual review.
- On 29 December 2026 the user approved carrying explicit adjustments into purchase drafts. Two units at AED 11 less a line allowance of AED 2 give AED 20 once. A document allowance of AED 20 on AED 400.50 gives a taxable amount of AED 380.50. This replaces clearing all document adjustments on the draft. Use the allowance less the charge as a signed discount on Net Total when the allocation matches. Keep rounding separate. Review conflicting amounts, mixed VAT categories or rates and partial receipts that would take the full adjustment. Eligible returns must reverse the original adjusted net rate. Keep the existing price basis and unit checks.
- Match a supplier credit only to a submitted Debit Note. After explicit recovery, use the verified document type, net amount and VAT for invoices and credits, even when an older log shows a different type or amount. Preserve the receipt and any existing match for review.
- Supplier data upload, automatic posting, separate stock returns and scheduled matching remain deferred.
