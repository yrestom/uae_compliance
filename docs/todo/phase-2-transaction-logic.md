# Phase 2 – Transaction logic

For Sales Invoices and returns, the [seller registration rule](erp-team-action-list.md#sales-invoice-controls-for-erpnext-15-and-16) governs all VAT checks below, including fixed VAT.

- [x] `overrides/transaction.py::set_vat_category_defaults` (template -> designated-zone address -> default standard)
- [x] Sales Invoice: zero/exempt/out-of-scope rows must carry no VAT; mixed-category same-item check; export detection; simplified invoice flag; emirate required for standard-rated; AED VAT amounts for foreign currency
- [x] Purchase Invoice: RCM requires Output + Input rows; GCC/import/zone-supplier flags; postponed import VAT; blocked/non-recoverable input tax
- [x] `overrides/item_tax_template.py` validation
- [x] Tax credit note: 14-day warning (Art. 61/70)
- [x] Tax group handling (built in Phase 5, PR 5c)
- [x] Verify ERPNext regional hooks (`update_itemised_tax_data`, RCM grand-total) don't double-handle RCM
- [x] `utils/tax_account.py` (item_wise_tax_detail parsing per company VAT accounts)
- [x] Tests (sales, purchase, item tax template, non-UAE company unaffected)

## From verification (see ../UAE_VERIFICATION.md)
- [x] Warn when tax invoice not issued within 14 days of supply (not credit notes)
- [x] Simplified invoice: allowed <= AED 10,000 or unregistered recipient; blocked under reverse charge and for e-invoicing registrants
- [x] Reverse-charge case flag (`uae_reverse_charge_type`): imports, hydrocarbons, electronic devices, precious metals, metal scrap (scrap requires recipient declaration and RCM statement)
- [x] Designated zone goods: default inside UAE per ER Art 51(5); outside only with evidence. A zone address only raises a warning and never auto zero-rates a row

Notes: blocked/non-recoverable input tax is a per-row flag (`uae_input_tax_not_recoverable` on Purchase Invoice Item) for the Phase 4 return; apportionment is Phase 5. A company issues e-invoices when it is enabled in UAE Compliance Settings. The simplified-invoice flag is conservative: unregistered recipient, total (incl. VAT) at or below the threshold, base currency AED, and not an e-invoicing company. Sales Invoice has a new `uae_supply_date` for the 14-day tax invoice warning. ERPNext's regional RCM hooks key off its own hidden `reverse_charge` field (kept at "N"), so they do not double-handle reverse charge.
For reverse charge, add the VAT to the Input VAT account and deduct it from the Output VAT account. The two rows must cancel out so the supplier total is unchanged. A purchase typed "Import of Services" is never flagged as an import of goods. The percentage check for Zero Rated, Exempt and Out of Scope purchases uses the Input VAT account.

**Fixed VAT (user decision, 2026-12-13).** The no-VAT check on Zero Rated, Exempt and Out of Scope items covers both rates and fixed amounts. Block Save and Submit when ERPNext allocates nonzero **Actual** VAT to such an item on a sale (Output VAT) or ordinary purchase (Input VAT), including returns. For reverse-charge purchases and their returns, this decision replaces the input-only check for **Actual** VAT. Check each allocation to the Input VAT Account and Output VAT Account separately, even when the amounts cancel. Identify the item, amount and affected account and show how to exclude both accounts in the Item Tax Template. Keep ERPNext's allocation and existing invoices unchanged.
