# UAE Compliance – User Guide

For the people who set up and use UAE VAT in ERPNext. Settings are described in [UAE_COMPLIANCE_CONFIGURATION.md](UAE_COMPLIANCE_CONFIGURATION.md); how the app is built is in [UAE_COMPLIANCE_ARCHITECTURE.md](UAE_COMPLIANCE_ARCHITECTURE.md).

The app works for companies whose country is United Arab Emirates. Its invoice checks apply only to UAE companies, but hiding ERPNext's built-in UAE fields affects the whole site (existing field data is kept). For UAE companies, report with the **UAE VAT Return** instead of ERPNext's UAE VAT report.

## 1. Set up once

1. Open **UAE Compliance Settings**. Under **VAT Accounts**, add your company, select the **Output VAT Account**, **Input VAT Account** and **Filing Frequency**, then save. Include the **Excise Tax Account** if you pay excise.
2. **Company:** enter the **TRN** (15 digits, starting with 1 and ending with 03), the **TIN (Peppol)** (10 digits), the Arabic name if you print Arabic invoices, and the **Legal Registration** type and ID. Add the company address with its **Emirate**.
3. Review the [sales tax templates](#choose-a-sales-item-tax-template). Confirm the **VAT Category** and output account on any existing templates you use.
4. On **Item**, enter the **HSN/SAC Code** for e-invoicing under **Tax** → **UAE Compliance**. Use the HS code for goods and the service accounting code for services.
5. **Customers and suppliers.** Record verified UAE registrations. Mark customers in a **Designated Zone** on their address. Every UAE address needs an **Emirate**. In Address Quick Entry select it separately from **State/Province**. In Customer or Supplier Quick Entry select **United Arab Emirates** under **Primary Address Details**, then choose the **Emirate**. Your selection overrides the address default. Changing a new address to another country clears **Emirate** on save and keeps **State/Province**.
6. **Units of measure.** Open a **UOM** and type a unit name or code in **UN/ECE Code**. For example, type `kilo`, select **KGM** (kilogram) and click **Save**. Only `KGM` is stored. You can also type a code manually and press Tab without selecting a suggestion.

Data from ERPNext's own UAE VAT setup (item flags, VAT accounts, TRNs) is migrated when the app is installed or updated. Check **Error Log** for cases it could not decide.

### Choose a sales Item Tax Template

For ordinary sales, you can use a 5% **Sales Taxes and Charges Template** on the invoice. Use an **Item Tax Template** for a different treatment on a particular line. Select it on the invoice item, or set it in **Taxes** on the **Item** or **Item Group** for repeated use. Creating the templates leaves existing item and group defaults unchanged. Check the effect of shared item defaults on purchases before changing them.

After you save a UAE company's **Output VAT Account**, look for these options in **Item Tax Template**. ERPNext adds the company abbreviation. An existing equivalent can have a different name.

| Template | VAT Category | Output VAT rate | Not Applicable |
|---|---|---:|---|
| UAE Standard Rated | Standard Rated | 5% | No |
| UAE Zero Rated | Zero Rated | 0% | Yes |
| UAE Exempt | Exempt | 0% | Yes |
| UAE Out of Scope | Out of Scope | 0% | Yes |

For **Exempt**, select the correct **VAT Exemption Reason** on the template or the item. The template takes priority. Finance maintains the codes and descriptions in **UAE Exemption Reason**. The app leaves the reason blank on a new template so you can choose the one that applies.

If you maintain your own templates, **Fetch VAT Accounts** adds missing VAT accounts. Check the rate and **Not Applicable** for each account. The supplied sales templates cover the output account only. For automatic **Out of Scope** selection, the company needs an enabled template with just its **Output VAT Account** at 0% and **Not Applicable** checked. Select a custom template with extra accounts manually after checking its effect on charges.

### Set up a company customer

In **Customer** Quick Entry, go to **UAE Compliance**. On the full form, open **Tax** → **UAE Compliance**. If **Customer Type** is **Company**, select **Buyer Category**. Choose **B2B** for a business, **B2G** for government or **B2C** for a consumer. The following steps apply to B2B and B2G companies worldwide.

1. Answer **UAE VAT Registered** and **Peppol Registered** separately. For UAE VAT registration, enter the verified **TRN**. If you select **No** for **UAE VAT Registered**, e-invoicing ignores any old TRN left on the record. For UAE Peppol registration, enter the buyer’s **TIN (Peppol)**. A TIN alone does not establish Peppol registration. The **Tax ID** field does not satisfy the TRN requirement. Keep foreign numbers and reporting addresses out of the UAE identifier fields.
2. If **Peppol Registered** is **No**, select **UAE E-Invoicing Status** using the table below. The status and supporting reason or date are internal controls. Confirm any missing facts with the buyer before saving.
3. In Quick Entry, complete **Primary Address Details**. On a new full form, click **Customer Primary Address** in the toolbar, enter the address and select **Use Address**. You can reopen the same dialog to edit the address before saving. Saving the customer creates and links the address. The **Customer Primary Address** and **Customer Primary Contact** selectors under **Address & Contact** become available after the first save.
   Enter **Postal Code**, **Email Address** and **Phone** when marked required under the address. Address email and phone can differ from **Primary Contact Details**. For a UAE address, select **Emirate** once, even when the site also requires ERPNext’s hidden Emirate field.
4. If the primary address is in the UAE, enter **Legal Registration ID** unless the buyer is registered for UAE VAT only. With any ID, select **Legal Registration Type**. A **Trade License** requires **Licence Issuing Authority**. For a **Passport**, select **Passport Issuing Country** from the passport itself. This field starts blank even if your account has a default country. Save the customer.

| UAE E-Invoicing Status | Required on Customer | Ordinary domestic e-invoice |
|---|---|---|
| **Not subject** | Explain why in **Reason for Non-Applicability**. | The app uses reporting address `9900000098`. |
| **Required from date** | Enter the buyer’s first mandatory implementation date in **Mandatory From**. | The app allows `9900000098` only when **Posting Date** is earlier than **Mandatory From**. |

For example, if **Mandatory From** is 1 July 2027, a 30 June invoice can use the reporting address. From 1 July, the domestic invoice cannot be saved until the buyer has registered. Once registration is confirmed, including early registration, update **Peppol Registered** to **Yes** and enter the actual TIN. See [Complete an invoice before saving](#complete-an-invoice-before-saving) for the separate buyer identity check.

To check existing customers, open **UAE Compliance** → **Reports** → **UAE Master Data Issues**. Follow the **Document** links, correct each **Issue** and refresh the report. A customer with several issues appears on several rows.

### VAT on mixed sales and purchases

You cannot save a **Sales Invoice** or **Purchase Invoice** if a **Zero Rated**, **Exempt** or **Out of Scope** item receives VAT. This also applies to returns. The message identifies the item row and any fixed VAT allocated to it.

- For percentage VAT, set the VAT row's **Type** to **On Net Total** and **Tax Rate** to 5%. On each item that carries no VAT, choose an **Item Tax Template** with its correct **VAT Category** and a 0% rate for the VAT account.
- For a fixed VAT amount, choose **Actual**. ERPNext shares the amount among items even when their rate is 0%. In the **Item Tax Template** for each item that carries no VAT, go to **Tax Rates** and tick **Not Applicable** for the **Output VAT Account** on sales or the **Input VAT Account** on ordinary purchases.
- For a reverse-charge purchase or its return with **Actual** VAT, tick **Not Applicable** for both the **Input VAT Account** and the **Output VAT Account** on each untaxed item's template. If an account is missing from **Tax Rates**, use **Fetch VAT Accounts** first. It adds the account at 0%, so you still need to tick **Not Applicable**.

Save the template, then select it again on the invoice item and save the invoice.

For example, a Standard Rated item and a Zero Rated item each cost AED 100. With **Actual** VAT of AED 5 and only a 0% rate, ERPNext allocates AED 2.50 to each item and the save fails. On an ordinary sale or purchase, use 5% **On Net Total** with a 0% template on the Zero Rated item, or keep **Actual** and tick **Not Applicable** for that item. The VAT is then AED 5 and AED 0. The lines total AED 105 and AED 100, with AED 205 due.

For the same items on an **Import of Services** purchase, **Add** AED 5 to the input account and **Deduct** AED 5 from the output account. The supplier total stays AED 200 even if VAT goes to the wrong item. The app checks each account separately. With both accounts excluded on the Zero Rated item and full recovery, Boxes 3 and 10 each show AED 5 for the purchase and AED −5 for a full return.

If none of the items carries VAT, remove the **Actual** VAT row or set its **Amount** to zero before saving. ERPNext keeps the fixed amount even when every item marks the account **Not Applicable**. For example, if you return only the Zero Rated item above, clear the copied VAT of AED −5 so the credit note is for AED 100 with no VAT.

## 2. Sales

### Create a sales invoice

1. Select the **Company** and **Customer** on **Details**. In **UAE Invoice Details** after the customer fields, check **Supply Date** and correct it if needed.
2. For a sale [in scope for e-invoicing](#6-e-invoicing), choose **Invoice Type** using the table below. The app keeps your choice when you edit the items or taxes. If **Is Return (Credit Note)** is checked, choose a credit note type.
3. Leave **Transaction Type** empty for an ordinary sale. Select all applicable [special transactions](#special-transactions) together. Complete any extra fields that appear on **Details**.
4. Enter the items and review **VAT Category** in **Items**. To correct this read-only value, open the row and select the appropriate **Item Tax Template**. Check **VAT Exemption Reason** on exempt rows.
5. In **Taxes and Charges**, check the output account, rate, amount and total. Standard rated sales need **VAT Emirate** for Box 1. It defaults from the company address and you can edit it on the Sales Invoice. For a reverse charge sale, use **Reverse Charge Supply** near the taxes.
6. Choose **Save** and correct any warnings before **Submit**. Open **UAE Compliance** for **Tourist Refund**. For companies with e-invoicing enabled, this tab also shows **E-Invoice Exclusion** and [submission status](#follow-a-submitted-invoice).

| VAT treatment of the lines on this document | Invoice Type for a sale | Invoice Type for a return |
|---|---|---|
| At least one Standard Rated (S), Zero Rated (Z), reverse charge (AE) or margin scheme (N) line, subject to the scheme rules | Tax Invoice (380) | Tax Credit Note (381) |
| Only Exempt (E), Out of Scope (O) or a mix of these two | Commercial Invoice (480) | Commercial Credit Note (81) |

Choose **Tax Invoice** for an all-zero-rated sale or a mix of Zero Rated and Exempt items. For a commercial document at a company with e-invoicing enabled, leave **Summary Invoice**, **Profit Margin Scheme** and **Deemed Supply** clear. If you change the type, remove any incompatible transaction types.

If you switch to a company without e-invoicing, the form hides **Invoice Type**, **E-Invoice Exclusion** and the **E-Invoice** section, including **E-Invoice Applicable**. All seven **Transaction Type** options remain available. Switch back to see your earlier selections. Issued invoices keep their e-invoice details and any recorded exclusion reason visible even if the company later disables e-invoicing.

**Duplicate** starts with a blank **Invoice Type**. **Auto Repeat** reuses an explicit choice from the reference invoice. If it has none, [review each draft](UAE_COMPLIANCE_CONFIGURATION.md#e-invoicing) before submitting.

### Sell to another VAT group member

1. On **Sales Invoice**, select the seller and the [internal Customer for the other member](UAE_COMPLIANCE_CONFIGURATION.md#sales-within-a-vat-group).
2. If [e-invoicing applies](#6-e-invoicing), select **Commercial Invoice** (480) in **Invoice Type**.
3. Add the items. For an ordinary group sale, the form fills eligible new rows that have no **Item Tax Template**. Check that every **VAT Category** shows **Out of Scope** (O). **Zero Rated** (Z) also gives zero VAT but fails this check.
4. Check **Taxes and Charges**. You can keep the 5% sales template if output VAT is zero. With AED 400 and AED 600 before VAT and no other charges, **Grand Total** is AED 1,000. The same standard sale to an external customer has AED 50 VAT and totals AED 1,050.
5. Choose **Save**. Resolve any warnings before **Submit**, which requires valid Out of Scope templates and zero output VAT.

Check the row numbers in any warning, including on reopened drafts, duplicates and invoices from orders. Choose **Apply Out of Scope** and confirm once to replace all listed eligible templates, including VAT-only 5% templates. Cancel to leave them unchanged.

For skipped rows, including **Exempt** rows, select an Out of Scope template that preserves any freight or excise charges. If no suitable template appears, ask finance to check the [seller’s setup](UAE_COMPLIANCE_CONFIGURATION.md#sales-within-a-vat-group) and item rules. If VAT remains, check fixed **Actual** amounts with finance.

If you change the seller or customer, recheck the templates and totals. Only untouched group defaults from the open form revert to ERPNext defaults. Review any remaining **Out of Scope** rows, especially after reopening a draft.

### Enter a commercial invoice or credit note

For a [linked return](#credit-notes), keep the original line treatment. For other commercial documents, follow these steps.

1. Choose **Commercial Invoice** or **Commercial Credit Note** before adding items. For an in-scope sale, the form fills **Out of Scope** on a new item when ERPNext supplies no template and a suitable company template is available. Check the classification before you submit.
2. For an exempt supply, choose an **Exempt** template and check **VAT Exemption Reason**. The **Item Tax Template** list shows only **Exempt** and **Out of Scope** choices allowed for the item. If none appear, check the **Item** and **Item Group** tax rules with your accountant.
3. Changing **Invoice Type** leaves existing templates in place. To correct several rows, choose **Apply Out of Scope**, review the row numbers and confirm only if all listed supplies are outside the scope of VAT. Existing **Exempt** and **Out of Scope** rows keep their treatment. The action skips templates that also set charges such as freight or excise. For these rows, select a commercial template that keeps the required charges.
4. Check that Output VAT is zero and any other charges are correct. For example, an exempt item of AED 100 and an out-of-scope item of AED 100 total AED 200 before other charges. You can keep a 5% sales template if the item templates bring VAT to zero.

These changes apply to the current invoice only. Imports and API submissions must supply the correct item templates.

### Correct a VAT warning

Follow the warning near the tax table to review **Taxes and Charges** or the affected item. You can save a draft while you choose **Invoice Type** or restore missing output VAT. Existing checks still apply on **Save**, including the [rules for mixed sales](#vat-on-mixed-sales-and-purchases). **Submit** blocks an incorrect or missing type for an in-scope document. It also blocks unresolved VAT errors before posting or sending, even for excluded sales or invoices set for manual sending.

| Example for a registered seller | What to check |
|---|---|
| AED 500 before VAT, standard rated | Apply 5% on the output account. VAT is AED 25 and the total is AED 525. A correct manual output VAT row also works. |
| The VAT row was deleted, or only freight remains | Reapply the correct sales tax template or restore the VAT row. If you remove both the row and template without another valid treatment, **Submit** still fails. Missing VAT never makes the item Zero Rated. |
| AED 500 genuinely zero rated under a 5% sales template | Select **UAE Zero Rated** or an equivalent on the item. VAT is AED 0 and the total is AED 500. Keep **Tax Invoice**. |
| AED 500 standard rated, AED 300 zero rated, AED 200 exempt and AED 100 out of scope | Choose **Tax Invoice**. Only the first line carries AED 25 VAT. The total is AED 1,125. Check the allocation even if the total looks correct. |

For standard sales, check the net amount after discounts and after separating included VAT. For example, AED 525 including 5% VAT contains AED 25 VAT. A full discount or currency rounding can produce zero VAT without changing the category. For **Actual**, check the amount and its distribution. An explicit 0% sales VAT rate cannot be raised by a 5% item template. Choose the correct sales template first.

If the total differs from the e-invoice, check **Round Row Wise Tax** in **Accounts Settings** with your accountant. The e-invoice calculates VAT on the combined taxable amount for each category. Rounding each row separately can make the totals differ by more than two fils, which blocks electronic invoice submission before posting.

An opening balance entered through **Opening Invoice Creation Tool** carries the outstanding debt against a temporary account and needs no second VAT charge. Selecting **Is Opening** on an ordinary sale does not remove its VAT checks.

### Special transactions

- **Exports.** For e-invoices, the app sets **Export** from the delivery country. Changing the delivery address does not change the VAT rate automatically. Check the VAT category of each row.
- **Designated zones** are never zero rated automatically. Whether a supply is zero rated depends on the goods and the customs conditions, so you choose the category.
- **Simplified tax invoices** (under AED 10,000, customer details optional) are flagged **Simplified Tax Invoice** automatically: only for customers without a TRN, up to the threshold in UAE Compliance Settings, and never for companies that send e-invoices.
- In **Transaction Type**, select **Supply Involving Free Trade Zone** and enter **Free Zone Beneficiary ID** for a free zone supply. Select **Supply through E-commerce** for online sales. Check the delivery address for e-commerce and exports. A free zone selection alone does not set a zero rate.
- Select **Deemed Supply** in **Transaction Type** for a supply without consideration. It uses the reporting address `0235:9900000097` for the FTA only. The e-invoice omits the due date and payment details. Keep the customer's actual TIN on **Customer** if available. Tronstride chooses the reporting address from **Deemed Supply** and receives the customer's TIN only when available. Share any copy the recipient needs outside the network.
- For **Disclosed Agent Billing**, select this option in **Transaction Type** and enter the **Principal TRN**. It must differ from your own.
- Select **Summary Invoice** in **Transaction Type** to bill for a period. Include a taxable row and complete **Invoice Period Start**, **Invoice Period End** and **Frequency of Billing**.
- For **Continuous Supply**, select it in **Transaction Type** and enter both period dates or leave both blank.
  - For **Continuous Supply** sent through Microvista, leave **Invoice Period Start**, **Invoice Period End** and **Frequency of Billing** all blank or complete all three. For example, select **Monthly** and enter the first and last dates of the billing month. For Microvista, the invoice period also applies to each line. If you select **Others**, explain the schedule in **Invoice Note** in up to 300 characters. Internal remarks stay private.
  - If Microvista rejected a previous invoice for an incomplete period, follow the [rejection procedure](#follow-a-submitted-invoice). Complete the dates and frequency on the amendment before saving it. The amendment uses a new invoice number.
- **Reverse charge supplies:** when you supply crude or refined oil, natural gas, pure hydrocarbons, electronic devices, or precious metals and stones to a registered recipient who accounts for the VAT, tick **Reverse Charge Supply**, choose the **Reverse Charge Type** and tick **Recipient Declarations Held** (before the supply you must hold the recipient's written declarations of intended use and of registration, and have verified their registration). The invoice charges no VAT, prints the reverse charge statement, and is left out of every box of your VAT 201, because the supplier does not report the tax. The FTA's texts do not say where the *value* of such a sale belongs, so confirm this treatment with the FTA or your tax adviser. Every row must be Standard Rated; it cannot be an export, a margin scheme supply or a zero rated supply, and the customer needs a TRN. For an e-invoice each item needs a barcode of 8, 12, 13 or 14 digits (its GTIN). Metal scrap can be sold this way but cannot be sent as an e-invoice, as the specification has no type of goods for it.
- **Advance payments:** allocate the advance on the Sales Invoice before submission. For AED 7,500 plus AED 375 VAT, the invoice total stays AED 7,875. With AED 300 allocated, the e-invoice XML shows AED 300 prepaid and AED 7,575 due. The app includes both amounts in the invoice currency in requests to Microvista, Tronstride and ClearTax. A retry keeps the original amounts in the XML and the request, even after a later payment.
  - For **Tronstride**, the app checks the amount due on the draft before submitting it.
  - We have not confirmed whether **ClearTax UAE** accepts the prepaid amount field. Before going live, check the prepaid amount and the amount due on a delivered sandbox invoice.
- **Foreign currency:** the invoice shows the VAT in AED as well.
- **Tourist refunds** are entered as **Tax Refund provided to Tourists** (minimum purchase total of AED 250, refund up to AED 35,000) and appear in Box 2. Enter the tourist's **Tourist Passport No** and **Tourist Departure Date** with it: the departure must be within 90 days of the supply, and the refunds given to one passport within 24 hours of each other, across invoices, cannot total more than AED 35,000.
- Select **Profit Margin Scheme** in **Transaction Type** and enter **Margin Scheme Purchase Price** on each item. VAT is charged on the margin only. Since 1 October 2026 the purchase price includes costs and fees only where the input VAT on them is not recoverable (Cabinet Decision 149/2026); the app takes the figure as you enter it, so apply this when you enter it. On an e-invoice every line shows the price (the amount plus the VAT on its margin) with no VAT stated, as the specification requires; every row must be standard rated.
- **Bundles (composite supplies):** since 1 October 2026 a supply of interconnected components that cannot be separated, such as a software licence with support and hosting, is one composite supply taxed by its principal component (Cabinet Decision 149/2026). Sell it as a **Product Bundle**: the invoice then has one row, for the bundle item, and that item carries the one VAT category. On the bundle item, choose an **Item Tax Template** matching the principal component’s category and VAT rate. Enter the component in **Principal Component** on the bundle. The app warns if the categories differ. The components keep their own categories for when they are sold separately. The app cannot tell whether components really are inseparable: that is your judgement.
- **Medical products:** a supply of medical products specified by a Cabinet decision, and the goods that are necessary for supplying zero rated healthcare services, are zero rated. Give such items the **Zero Rated** VAT Category with a template at 0%; the app does not check which products qualify.

### Print an invoice or credit note

1. Open the **Sales Invoice** and choose **Print**. In **Print Format**, select **UAE Tax Invoice**.
2. Check the heading, parties, dates and amounts. The saved invoice determines whether you see a full or simplified tax invoice, a commercial invoice or a credit note. The **UAE Simplified Tax Invoice** and **UAE Tax Credit Note** shortcuts follow the same rules, even when a previous selection is still active.
3. Preview the A4 page and choose **PDF** or **Print**. Use the letterhead option for company branding.

On a full tax invoice, each line shows net, VAT and gross amounts. **Total Payable** reflects rounding, advances and payments recorded at issue. For example, AED 418.00 plus AED 20.90 VAT and AED 0.10 rounding gives AED 439.00 payable. A credit note shows the credit amount, reason and original invoice reference when available.

When a linked e-invoice log contains the prepared invoice, the print uses its amounts and identifiers. Otherwise it uses the Sales Invoice and available party information. Printing does not send the invoice or confirm acceptance by the provider.

### Credit notes

1. Open the submitted **Sales Invoice** and choose **Create → Return / Credit Note**. ERPNext sets **Return Against** and links each item to the correct original line, even when an item appears twice.
2. Under **Details**, enter a short explanation in **Reason for Credit Note**. For an e-invoice, choose **Tax Credit Note** or **Commercial Credit Note** in **Invoice Type** and select a **Credit Note Reason Code**. Read the hint below the selected reason.
3. Check the amounts and VAT before submitting. For example, a return of AED 100 net at 5% reverses AED 5 VAT. An exempt line reverses no VAT. A margin scheme return reverses VAT on the credited share of the original margin.

For a linked return, keep each original line’s VAT treatment even if either company joined or left the group. Returning the AED 400 line of an earlier 5% sale reverses AED 20 VAT. Returning an original **Out of Scope** line reverses zero VAT.

| Credit Note Reason Code | When to choose it |
| --- | --- |
| Supply Cancellation - DL8.61.1.A | The supply was cancelled. |
| Change in Tax Treatment - DL8.61.1.B | The supply changed and now has a different VAT treatment. |
| Price Adjustment - DL8.61.1.C | The parties revised the agreed price after invoicing. |
| Goods or Services Return - DL8.61.1.D | The customer returned some or all of the supply for a refund. |
| Tax Correction - DL8.61.1.E | The original VAT treatment or charge was wrong. |
| Volume Discount - VD | The customer earned a discount based on purchase volume. |

For **Volume Discount - VD**, you can also start a new **Sales Invoice** and tick **Is Return (Credit Note)** without selecting an original invoice. The e-invoice omits the original number and date even if **Return Against** links the documents in ERPNext. All other reasons require the original invoice number and date. The Omega One integration can only create credits against a specific invoice and cannot send a standalone volume discount.

Track the 14-day deadline for issuing a tax credit note from the event that changes the supply. The app does not warn about late credit notes. Credit notes reduce the amount and VAT of the period they are issued in, in the same box as the original.

## 3. Purchases

- For a supplier invoice with a mix of taxable and untaxed items, see [VAT on mixed sales and purchases](#vat-on-mixed-sales-and-purchases).
- Standard rated purchases from UAE suppliers are recoverable when the VAT is posted to the Input VAT account. Tick **Input VAT Not Recoverable** for blocked input VAT such as some entertainment. Since 1 October 2026 the tests for goods and services given to employees, such as accommodation, are stricter (Cabinet Decision 149/2026): tick it when they apply. Input VAT on a purchase above the Minister of Finance's limit that is paid, or intended to be paid, in cash is not recoverable (Executive Regulation Art 54(3)). That amount had not been published on 10 October 2026: enter it in UAE Compliance Settings as the **Cash Payment Limit for Input VAT** when it is; until then the rule is off. Once it is set, the VAT return leaves out the input VAT of such purchases, whether paid in cash on the invoice, by a Payment Entry with a cash Mode of Payment, or marked **Cash Payment Intended** on the Purchase Invoice (tick it when you will pay in cash, before the payment is made). The invoice's total is compared with the limit, and you are warned on the invoice when it is paid or marked for cash.
- **Reverse charge:** tick **Reverse Charge Applicable** and choose the **Reverse Charge Type** (imports of services or goods, hydrocarbons, electronic devices, precious metals and stones, metal scrap, other). Add both the Output and Input VAT rows. For **Actual** VAT, [exclude both accounts on untaxed items](#vat-on-mixed-sales-and-purchases). Purchases other than goods imports are declared in Box 3, with the recoverable VAT in Box 10. For goods imports, see the next bullet. **GCC Supplier** is set for you from the supplier address's country.
- **Imports of goods:** **Import of Goods** is set for you when the Dispatch Address is in another country, or when you choose the **Import of Goods** reverse charge type; entering an **Import Permit Number** alone does not set it. If VAT is postponed through the customs account, tick **Postponed Import VAT**: it is declared in Box 6 and recovered in Box 10. VAT paid at the border is an ordinary purchase.
- **Partial exemption:** if you make both taxable and exempt supplies, mark each purchase's **Input VAT Attribution** as Taxable Supplies, Exempt Supplies or Residual. Exempt VAT is not recovered; residual VAT is recovered at the period's recovery ratio, and the annual apportionment corrects it afterwards.

## 4. Adjustments and schemes

- **UAE VAT Adjustment:** bad debt relief (more than six months after the supply, with the customer notified), its repayment, the annual apportionment and other adjustments. These appear in the adjustment column of the return. Credit notes do not.
- **UAE Capital Asset:** record an asset of AED 5,000,000 or more bought with input VAT; the app calculates the yearly adjustments (5 years, 10 for buildings). For each year, enter the recovery percentage and adjustment date, create the draft **UAE VAT Adjustment**, then review and submit it: the return includes only submitted adjustments.
- **UAE Excise Rate** holds excise rates by category; give an excisable item its **Excise Category**.
- **UAE Tax Group:** list the member companies and the representative. The representative files one return for the group, and supplies between members are left out.

## 5. VAT 201 return

1. Create a **UAE VAT Return** for the company and period. Use the period the FTA assigned you. The app warns if it differs from your configured filing frequency, but allows custom periods, such as a first period starting on the registration date. The due date is the 28th day after the period ends, moved to Monday if it falls on a weekend; public holidays are not considered.
2. Choose **Generate Return**. It fills Boxes 1a to 1g (by emirate), 2 to 11, and the net figures in Boxes 12 to 14. Tick **Request a Refund** for Box 15.
3. Check the figures against the **UAE VAT Sales Register** and **UAE VAT Purchase Register**, which list the invoices behind each box. If invoices or adjustments of the period are submitted, cancelled or changed after you generate, the return warns you and **cannot be filed** until you generate it again.
4. File on EmaraTax, then choose **Mark as Filed**. A filed return cannot be changed.
5. **Download FAF** produces the FTA Audit File for the period.

The app does not calculate penalties.

## 6. E-invoicing

The app checks invoices for enabled UAE sellers from **E-Invoice From** in **UAE Compliance Settings**. Exclusions include individuals, B2C, applicable **E-Invoice Exclusion** values and eligible sales within the VAT group during the configured grace period.

**Exclude Sales Within the VAT Group** excludes eligible invoices from e-invoicing through **Exclude Until**, including that date. An excluded sale or a seller with e-invoicing disabled needs no **Invoice Type**. The [group sale VAT checks](#sell-to-another-vat-group-member) still apply. After the exclusion ends, choose **Commercial Invoice** for the same sale if e-invoicing applies.

### Complete an invoice before saving

1. Select the **Customer** and check **Company Address Name**, **Customer Address** and **Shipping Address Name**. Billing and shipping can use the same record. Each address needs **Address Line 1**, **City/Town**, **Country** and either **Emirate** in the UAE or **State/Province** abroad.
2. If details are missing after defaults load, the app shows **Complete the E-Invoice Details**. Selecting another customer or address updates the warning. Follow a record link to correct the customer, address or item in a new tab. Save the correction and return to the draft. Select **Sales Invoice** or a row number in the message to work directly on the draft.
3. Choose **Save**. Missing required master data and addresses block the draft, including imports and automatically created invoices. Correct the listed issues and save again. Review [Invoice Type and VAT](#create-a-sales-invoice) before **Submit**. The server applies the same checks to imports, API calls and automated invoices.

**Example.** You export goods from the UAE to Muscat for an Omani buyer who has no Peppol registration. The app uses `9900000099`. Change delivery to Dubai and the sale becomes domestic. For Microvista, every in-scope non-export invoice or credit note requires the buyer’s active UAE **TRN**, even when the buyer has a **TIN (Peppol)** or a trade licence. If the buyer is registered, confirm **UAE VAT Registered** and enter the verified **TRN** on **Customer**. If the buyer is unregistered, leave the TRN blank and contact Microvista before proceeding.

**Microvista buyer address.** For invoices and credit notes in both Sandbox and Production, keep **City/Town** on the **Customer Address** within 64 characters. You can save a longer value in a draft. Before **Submit**, follow the **Address** link in the warning, correct the city, save the address and return to the invoice. The app leaves your address text intact.

**Commercial documents.** Choose **Commercial Invoice** (480) for an invoice containing only **Exempt** or **Out of Scope** lines and **Commercial Credit Note** (81) when crediting only those lines. For Microvista the app requires **Legal Registration ID** even for overseas buyers. These documents cannot use **Summary Invoice**, **Profit Margin Scheme** or **Deemed Supply**. Confirm the treatment of wholly exempt invoices with your adviser and provider before issuing them.

**Domestic Microvista invoice (480) for a buyer outside Peppol.** If the invoice uses reporting address `9900000098`, the app also requires the buyer’s verified **TIN (Peppol)** before you can save the invoice. Follow the **Customer** link in the warning, open **Tax** → **UAE Compliance** and enter the TIN. Keep **Peppol Registered** set to **No**. Save the customer and return to the invoice. The reporting address stays the same. This extra check does not apply to credit notes (81) or exports.

### Follow a submitted invoice

1. On submission the app builds and validates the PINT AE document for an in-scope invoice. If validation fails, correct the details in the message and submit again.
2. Check **E-Invoice Applicable** and, for excluded invoices, **Why Not Applicable**.
3. By default, **Submit** posts the invoice and queues it for sending. If **Manual E-Invoice Submission** is checked in **Company** → **UAE Compliance**, **Submit** posts the invoice or credit note and leaves it at **Pending Submission**. The provider has not received it yet.
4. To find documents waiting for you, filter the **Sales Invoice** list by **E-Invoice Status** equal to **Pending Submission**. Open each document and choose **Send E-Invoice**. The button disappears when the document is queued. If you turn off manual sending, documents already waiting still need this step.
5. Follow **E-Invoice Status** on the invoice. Select the status to open its log and read **Processing Details**, **Action Required**, **Status Detail** and **Errors**. **Generated** means queued and **Submitted** means the provider has accepted the document for processing. For **Delivered** and **Cleared**, check which confirmation the provider supplied before treating tax reporting as complete. For **Rejected**, check the reason in **E-Invoice Log**. If Microvista reports only a C3 timeout, follow the instructions below before considering an amendment. With Omega One, if the administrator has registered its webhook, the status usually changes soon after the provider's answer, faster than the next poll; otherwise it follows at the next poll. A rejected number cannot be retried. For validation errors, correct the data and, if cancellation is allowed, **cancel** the invoice and **amend** it. Submit the amendment under its new number. In manual mode, choose **Send E-Invoice** on the amendment. Once an invoice has been Delivered or Cleared it cannot be cancelled; issue a credit note instead.
6. A failed send is retried automatically with increasing waits. After the retry limit the log shows Failed. Fix the cause and use **Retry** on the log. With **Microvista**, a retry checks every page of sales results for the invoice before sending. It checks again if the first search finds no match. If it finds a match, the log records the provider reference and checks its status. If the search is incomplete or the details conflict, check **Errors** on the log and compare the invoice with the one in Microvista before retrying. If Microvista rejects the invoice immediately, check **Errors** for the reason. If it reports the rejection during a status check, read **Status Detail**. Repeated Microvista errors appear once, with separate messages for different rules or fields. When cancellation is allowed, the original log keeps **Rejected** and the reason after cancellation. **Retry** is unavailable for cancelled invoices.
7. **A sent invoice cannot be cancelled.** Issue a credit note. To stop the cancellation of every invoice whose sending was attempted, including a rejected one, tick **Block Cancellation After an E-Invoice Was Sent** in UAE Compliance Settings. A workflow action such as "Request for cancelation" is not covered: add the condition `not doc.uae_einvoice_status` to its transition so that it is hidden once an e-invoice exists. If the connection timed out during sending and the log has no **Provider Reference**, the invoice cannot be cancelled while the outcome is unknown. Use **Retry** when available.
8. Logs are kept for five years, seven for an invoice with an item ticked **Real Estate**, and cannot be deleted before.

**What the provider has confirmed**

| Processing Details | What to check |
|---|---|
| Awaiting Buyer Provider and FTA Confirmation | Both the buyer’s service provider (C3) and the FTA (C5) still need to respond. |
| Awaiting Buyer Provider Confirmation or Awaiting FTA Confirmation | The named party’s response is pending. **Awaiting Confirmation** alone means the provider did not identify a party. |
| Report Received — Awaiting Final Confirmation | The FTA received the report. Its final response is pending. |
| Delivery Confirmed | The provider confirmed delivery. For example, when Microvista repeats the same delivery message, the status can be **Cleared** with only delivery confirmed. |
| Tax Reporting Confirmed | The provider explicitly confirmed final tax reporting. |

**Action Required** is independent of the stage. An invoice can await the FTA and still need a correction. For **Yes**, read the log before acting. For **Pending Manual Submission**, use **Send E-Invoice** on the invoice. For an automatic retry, let the system continue. For an Omega One Tally failure, correct the entry in Omega One. Cancelling an invoice closes the action while preserving the original rejection reason.

**Microvista C3 timeout.** If **Status Detail** shows only “Timed out waiting for MLS from C3”, Microvista is missing a delivery response from the buyer’s service provider. Even if this message repeats on an older log, check the original **Provider Reference** before cancelling or amending. Use **Check Status** on the log or **Sync Invoice Status** for the company. Neither action sends the invoice again.

The app keeps **Rejected** while the timeout persists and checks at most once an hour for 72 hours after the last send attempt. After this window, or if the send time is unknown, use **Check Status** manually. **Retry** is unavailable for this rejection. The invoice must still be submitted and the provider and environment must match the log. When Microvista confirms delivery and FTA reporting, the log and invoice show **Cleared**. This follow-up does not apply to other rejection reasons.

Each receipt appears in **UAE E-Invoice Log** with **Direction** set to **Inbound**. Unreadable documents and those addressed to another company are marked **Invalid** with the reason. Open **UAE Inbound Invoice** in **UAE Compliance** to review the invoices prepared automatically.

### Check one company's connection and invoices

1. Open **UAE Compliance Settings** and save any changes.
2. In **E-Invoice Companies**, expand the enabled row for your company. Check **Provider** and **Environment** before you continue.
3. Choose an action below **E-Invoice From**. Each button uses only that row's saved settings.

| Button | What happens |
|---|---|
| **Test Connection** | Checks access and verifies **Environment** where supported. It sends no invoice and creates no invoice log. **Mock** runs locally. |
| **Fetch Purchase Invoices** | Queues a check for received invoices. New documents appear in **UAE E-Invoice Log** with **Direction** set to **Inbound**. This leaves your Purchase Invoices unchanged. |
| **Sync Invoice Status** | Queues a status check for **Outbound** logs marked **Submitted** or **Delivered** with a provider reference. It also checks eligible Microvista C3 timeouts. It updates the corresponding Sales Invoices without sending or retrying them. |

A green **Test Connection** result confirms access and a matching environment. Orange means the provider responded but the app could not verify the environment. For **Omega One**, confirm that the API key belongs to the intended company and environment. The warning does not block sending or receiving invoices. If the check fails, ask your administrator to [review the provider settings](UAE_COMPLIANCE_CONFIGURATION.md#environment-checks).

For **Fetch Purchase Invoices** and **Sync Invoice Status**, **Queued** confirms that Desk accepted the request. Keep Desk open for the result. If the message reports an environment mismatch, compare the saved **Environment** and **Endpoint URL** with the provider's settings. After correcting the settings, run **Test Connection** and repeat the action.

**Sync Invoice Status** reports how many checks succeeded and how many failed. If any checks fail, the message gives one reason. Orange means some checks succeeded. Red means all checks failed. To review the documents, open **UAE E-Invoice Log** and filter by **Company**, **Provider**, **Environment** and **Direction**.

For a single invoice, open its **Outbound** log and click **Check Status**. This action is available for **Submitted**, **Delivered** and eligible Microvista C3 timeouts. If you see **Status Check Failed**, the log keeps its previous status and **Provider Reference**. Follow the instructions in the message and click **Check Status** again. This does not resend the invoice.

For **Microvista**, large fetches save documents in batches and continue automatically. You can review saved documents while the fetch runs. Wait for one result covering all batches. If the fetch stops, run **Fetch Purchase Invoices** again to pick up the remaining documents.

**Fetch Purchase Invoices** shows how many new documents were logged, including those marked **Invalid**. A green result with zero new documents means there was nothing new to log. If some invoice details could not be fetched, the result shows the failure count in orange, or in red if no new documents were logged. Documents already logged are kept and skipped on the next run.

If **Tronstride** lists a document but its XML file is unavailable, run **Fetch Purchase Invoices** again later to retry the download. If another provider cannot return individual documents, ask your administrator to check **Error Log**.

### Prepare a received invoice

1. After a scheduled fetch or **Fetch Purchase Invoices**, go to **UAE Compliance** → **Shortcuts** → **Inbound Invoices**. Filter by **Company**, **Environment**, **Supplier** or **Status**. Open the invoice and check **Invoice No**, **Invoice Date** and **Seller Name** against the **E-Invoice Log**.
2. Check **Supplier**. A unique TIN or TRN match fills it in. If the identifiers are missing, ambiguous or disagree, select the supplier and save to match its part numbers. This changes only the current invoice.
3. Check **Purchase Order**. A clear supplier reference can select it for you. If needed, choose one submitted order for this company, supplier and currency with goods still to receive or amounts still to bill. You can work without an order where Buying Settings allow it. Select a **Warehouse** if the order and item defaults do not supply the correct one. Ordinary services need no warehouse.
4. Review **Items**. Check the seller's description, quantity, **Net Price**, **Net Amount** and **VAT**. A buyer code, **Supplier Part Number** or order line can identify the item. Expand any **Needs Review** row and check **Seller Item Code** and **Item Code**.
   - **Source UOM** shows what the supplier counted. The system recognizes international codes and names such as `kilogram` and `KGM`. If provided, **Price Base UOM** must identify the same unit. Ask the supplier about conflicting units. **Price Base Qty** is the quantity covered by the price. For example, AED 100 per 10 units means AED 10 each before adjustments.
   - Check any **Allowance** or **Charge** against the line's **Net Amount**. Two units at AED 11 less a line discount of AED 2 give AED 20. The draft uses AED 10 per unit. Do not enter the discount again.
   - If **Confirmed Price Base Qty** appears, Microvista omitted the quantity covered by the price. Verify it on the original electronic invoice and enter the positive quantity for that line. A suggestion accounts for the line's charge and allowance. It is never entered automatically. If 120 units priced at AED 100 total AED 1,000 before adjustments, check whether the original quotes AED 100 per 12 units. For a free item, read the quantity from the original.
   - If the original lacks a positive price basis, or an older line shows zero without a confirmation field, request the correct details from the supplier or provider. A confirmation cannot correct a faulty original. If rounding changes the net amount, use an allowed purchase unit that preserves it or ask Accounts to check rate precision.
   - If **Supplier Unit Equivalent** appears, choose the item unit equal to **one** supplier unit. For example, select **Nos** for `each` only after checking that the supplier meant one piece. If the right unit is missing, have the item conversion set up first. Use **Apply to Matching Rows** only when the same packaging applies. It fills unanswered rows with the same item, supplier and buyer item codes, description, source unit and price basis on this invoice only.
   - **UOM** is the unit for the purchase document. Use the unit on the linked order or receipt. For repeated items choose **Purchase Order Line** by row number, unit, rate and remaining balances. Check the conversion preview, then **Save** to refresh **UOM** and **Mapping Status**. Ten boxes of 24 at AED 120 per box give 240 pieces at AED 5 each. Receiving the full line adds 240 pieces to stock in either unit.
5. Check **Net Total**, **VAT**, **Total incl. VAT** and **Amount Due** separately. A supplier advance of AED 945 on a total of AED 945 leaves zero due on the source. Record or allocate payments separately in ERPNext.
   - **Document Allowance** and **Document Charge** show adjustments to the whole invoice when supplied. For example, lines totalling AED 400.50 less a document allowance of AED 20 give a **Net Total** of AED 380.50. Check the supplier's **Rounding Amount** separately.
6. If the purchase is already recorded, check the links shown above **Purchasing**. To resolve an ambiguous match, select the submitted **Existing Purchase Invoice** or expand the item and choose **Existing Purchase Receipt** and **Purchase Receipt Line**. You can select a receipt even without an order.
7. Choose **Save** to keep these selections. Saving creates no suppliers, items or purchase transactions. Read **Review Reason** for any missing details, differences or remaining quantities.

If Microvista omits required totals, **Review Reason** names the missing amounts. Difference warnings label only those amounts as “provisional total”. If only **Amount Due** is missing, VAT and the grand total still appear as “supplier total” when they differ from the draft. The overall status shows **Needs Review** even when the individual purchase actions are ready. A value taken from the purchase list may exclude VAT, and a displayed zero may stand for a missing amount. You can still open available drafts. Compare their totals with the supplier document before posting. An explicit zero **Amount Due** after full payment is valid.

The same provider reference is skipped on later fetches. A second reference for the same seller and UUID in the same company and environment stays in the log. Different details for that UUID require review. **Invalid** documents and uncertain or unsupported document types stay in the log for investigation. Check **Errors** or **Status Detail**.

### Revalidate a received document

1. Open the **Inbound** record in **UAE E-Invoice Log** and read **Errors**. If the buyer identifiers differ, confirm the document belongs to your company. Correct any mistakes in **Company** → **UAE Compliance** → **TIN (Peppol)** or **TRN** and save.
2. Return to the **Invalid** log and choose **Revalidate**. This checks the saved **XML** without downloading or deleting anything. The button requires Write access to the log and is available only when the log contains XML.
3. If the status becomes **Delivered**, check **Status Detail** for the **UAE Inbound Invoice** or review instructions. No purchase is posted. If the log stays **Invalid**, check the updated **Errors**. Ask the supplier or provider to correct any errors in the original XML.

### Review a supplier credit note

1. In **UAE Inbound Invoice**, filter **Document Type** by **Credit Note**. Open the note and check **Credit Note Reason**, **Preceding Invoices**, **Items** and **Totals**. The quantities and amounts keep the supplier's signs. A positive amount on a supplier credit reduces a purchase.
2. Check **Supplier** and **Item Code**. Check **Supplier Unit Equivalent** and **Confirmed Price Base Qty** against the original credit note if shown. Use the **UOM** from the original purchase invoice line and check the quantity remaining to return. **Save** any changes. Follow **Original Inbound Invoice** to review the source. **Original Purchase Invoice** appears when one submitted bill matches the supplier's reference and date, if supplied, for this company, supplier and currency. Until then, check **Review Reason**. An unbooked original cannot be used for a Debit Note.
3. For a service cancellation or quantity return, use **Check Readiness** if needed. Choose **Create Debit Note** when ready. This opens a draft against the original bill or reopens an existing draft. Check **Supplier Invoice No** and **Supplier Invoice Date** against the credit note itself. Review the negative quantities, VAT and totals. If the credit includes a document allowance or charge, check that the net amount reverses the original adjusted rate for the quantity returned. **Disable Rounded Total** keeps the fils. **Update Stock** starts off and no payment is recorded automatically.
4. Choose **Save**, then **Submit** when correct. Return to the credit note and open **UAE Purchase Reconciliation**. Choose the period and **Run Matching**. Only a submitted Debit Note can match a supplier credit.

For example, cancelling a zero-rated service of AED 75 gives a Debit Note of AED −75. Returning one of the two chairs on INV-42 gives AED −450 net and AED −22.50 VAT, a total of AED −472.50. Review any physical stock return separately.

For a price or tax correction, a volume discount, several originals or an unclear reference, review the note with Accounts. A volume discount can have no preceding invoice. If a manual return applies to a single bill, open the submitted **Purchase Invoice** and use **Create > Return / Debit Note**. Check for an existing Debit Note before entering another.

### Create and track purchases

**Invoicing** and **Receiving** show progress separately. **Ready** means each required path is available. **Partially Ready** means one can proceed. **Needs Review** flags missing information or a conflict. **In Progress** means work has started. **Completed** means the invoice is submitted and all required goods have been received. Check payment and reconciliation separately.

Use **Check Readiness** for an optional preview of both paths. Each action saves any edits and checks the current balances. Review differences in price, tax and totals before posting. Even a small discrepancy needs review here. The AED 1 tolerance applies only to reconciliation.

For an invoice with a document adjustment, check **Apply Additional Discount On** and **Additional Discount Amount** on the draft. ERPNext distributes the allowance less the charge across the items on **Net Total**. A charge of AED 2 on its own appears as a discount of AED −2 and increases the total.

If **Check Readiness** shows conflicting amounts or different VAT categories or rates for the adjustment, review the document with Accounts. A partial receipt cannot take the full document adjustment. Check **Review Differences** for any VAT or total difference, even one fils. **Disable Rounded Total** removes whole-currency rounding only and leaves the VAT calculation unchanged.

- **Create Purchase Receipt** opens a receipt for the remaining goods. Check the warehouse and enter only the quantity delivered. Choose **Save**, then **Submit** when correct. For a **Partial** receipt, return to the inbound invoice when the rest arrives. After submitting the remaining receipts, choose **Create Purchase Invoice** to bill them together.
- **Create Purchase Invoice** opens a bill with the supplier number and date. Review quantities, rates, taxes, totals and payment terms. Choose **Save** and check any warning about **Rounding Adjustment** against the supplier’s **Rounding Amount**. If the supplier kept AED 472.50 and ERPNext rounded it to a whole dirham, select **Disable Rounded Total** and save again. Choose **Submit** when correct. If billing first, return to **Create Purchase Receipt** when the goods arrive. With **Update Stock** on the submitted invoice, a separate receipt is **Not Required**.

After a **Debit Note**, use **Create Purchase Receipt** on the original **UAE Inbound Invoice**. For example, if the supplier billed two chairs and credited one before delivery, this opens a receipt for one. In ERPNext 15, **Create > Purchase Receipt** on the **Purchase Invoice** can still suggest two. If the app reports a lower balance when you save, reduce the quantity or remove the fully credited line.

Opening a form alone records nothing. After saving, follow its link on **UAE Inbound Invoice** or repeat the same action to reopen the draft. Linked cancelled documents remain visible. Review the recalculated balances before creating a replacement.

For example, INV-42 covers two of three ordered chairs at AED 450 each. Receive one now and one later, then bill both together. The invoice records AED 900 net and AED 45 VAT, with AED 945 payable before payments. Stock rises by two chairs and the order has one left to receive and bill. Use **Run Matching** in **UAE Purchase Reconciliation** once the invoice is submitted.

### What cannot be sent yet

A charge in the taxes table that is not VAT, such as freight, cannot be sent: it has no VAT category. Enter it as an item row instead. A discount on the whole invoice is sent, spread into the item rows.

Invoices of metal scrap under the reverse charge and VAT that differs from the rows are refused or logged as Invalid with a clear message. Supplies the system leaves out (exempt financial services, airline e-tickets, sovereign activity) are not detected by themselves: set the **E-Invoice Exclusion** on their Items (an invoice whose rows all carry the same one is left out) or choose it on the invoice. Self-billing invoices are also unsupported, but the app does not detect or reject them: identify them yourself and issue all unsupported invoices outside the app, following your provider's process until support is added. A company whose own currency is not AED cannot send e-invoices.

### Reconciling purchases with received e-invoices
When the log has no supplier, matching uses the **Supplier** saved on **UAE Inbound Invoice**. A conflicting choice is flagged for review and leaves the original log supplier in use. Matching uses submitted Purchase Invoices only.

Open the report **UAE Purchase Reconciliation**, choose the company and period and press **Run Matching**. Received e-invoices are matched with your Purchase Invoices by supplier, bill number, date and amounts (the taxable amount and VAT may differ by AED 1 in total):
- **Exact Match** and **Suggested Match** are linked for you. A suggestion differs in how the number is written or in the date.
- **Mismatch** rows are likely pairs that differ too much: select one and choose **Actions > Link** to accept it.
- **Only Received** rows are e-invoices with no Purchase Invoice; **Only in Books** rows are Purchase Invoices with no received e-invoice (check the supplier sent one before claiming the input VAT). To link two such rows by hand, select one of each and choose **Link**.
- **Unlink** frees a pair so that it is matched again; **Ignore** leaves a row out (**Restore Ignored** brings it back). Reverse charge, GCC and import purchases are not expected to have an e-invoice and are not listed. When you generate a VAT return, or file it, you are warned if Purchase Invoices of the period carry input VAT and have no matching received e-invoice (only for companies that receive e-invoices; ignored invoices are not counted). It is a warning only.

### Compliance Dashboard

Open **UAE Compliance** → **Compliance Dashboard**. If your layout has no shortcut, open `/app/uae-dashboard` on your site. **Refresh** reads local records only. It never contacts a provider, sends an invoice or changes a status. Check the update time and the **Sandbox** or **Production** environment on each log before acting.

**All Companies** includes only companies you can access with **Enabled** checked in **UAE Compliance Settings** → **E-Invoice Companies**. This applies to every dashboard total, comparison, queue and detail. Disabling a company removes its data from the dashboard on refresh. Its invoices and logs stay unchanged. If the list is empty, check the settings with your accounts manager.

1. Start with **All Companies** and **This Month**. Choose a company from **Company** or **By company** to narrow the whole page, including open work. Choose **Show all companies** to return.
2. Select the date range. For **Custom Date Range**, enter **From** and **To**, then choose **Apply range**. Both dates count. Current periods run through today in the site time zone. **Current VAT Period** and **Previous VAT Period** need a known, shared filing calendar. If the dates differ, choose one company or a custom range. Changing companies can reset an unavailable VAT period to **This Month**.
3. In **Invoice activity**, **Group by** changes the chart intervals. Weeks start on Monday and stop at the range boundaries. Set **Compare** to **Outbound vs Inbound** or **Previous period**. On 15 December, **This Month** compares 1–15 December with 1–15 November. A complete December compares with all of November. Rolling and custom ranges use the preceding equal number of days. Check the dates shown. A zero or negative base has no growth percentage.
4. Select a figure to inspect the records behind it. On the activity chart, use the arrow keys to choose a point and Enter to open its records. Open a row to check the original document. **Unavailable** means the source could not be read. A dash for a rate means there is no basis for that rate.

#### Which date counts?

| Figure | What it measures |
|---|---|
| **Invoice activity** | Each log created in the period counts once, including separate company logs for the same provider reference. Retries add no extra count. |
| **Net invoiced sales** | Submitted Sales Invoices with **E-Invoice Applicable** saved at submission, by **Posting Date**, even without a log. Totals include VAT and apply each signed credit note once. Company currencies stay separate. The **Credit notes** trend covers six months ending in the last selected month. |
| **Output VAT** | **UAE VAT Sales Register** for the filing scope. A company with no submitted sales in the period contributes zero even without an **Output VAT Account**. If it has a submitted Sales Invoice, including a credit note or a sale outside e-invoicing, a missing account makes the total **Unavailable** for that period. Set the account under **UAE Compliance Settings** → **VAT Accounts**. A tax group counts once. Selecting only part of it makes the amount **Unavailable**. You can open the representative’s register from the dashboard only when all members are available on the dashboard. |
| **Outbound cleared** | Outbound logs created in the period that are now **Cleared**, divided by all outbound logs created then. Check **Processing Details** for evidence of tax confirmation. |
| **This month** | Outbound by **Cleared On** and inbound by creation in the current month, regardless of the selected range. **Outbound status** covers the previous calendar year. |
| **Exceptions** | Outbound **Rejected** or **Failed** and inbound **Invalid**, as a share of both directions in the period. Review amounts by direction and currency separately. Inbound amounts show the amount due as received. |

For example, in December A posts AED 105 and a credit note of AED 21. B posts AED 210. Net sales are AED 84 for A and AED 294 overall. One of the three December logs clears in December. Another log created in November also clears in December. **Outbound cleared** is 1/3, while the workspace card **E-Invoices Cleared This Month** shows 2.

#### Follow up across all dates

**Invoice follow-up** keeps open work visible when you change dates. Select a **Smart insights** alert to see the matching rows. Tab counts cover all pages. One record can appear on several tabs, so avoid adding their counts.

- **Needs action** follows **UAE E-Invoices Needing Action**. For a Microvista rejection with **Buyer Provider Confirmation Timed Out**, open the log and use **Check Status** if available. Do not resend.
- **In progress** includes **Pending**, **Generated**, **Submitted** and **Delivered**. A **Submitted** or **Delivered** log counts as waiting only if **Processing Details** confirms a wait on an active invoice. The age bands overlap and use **Last Attempt**, which can change after a status check. Missing times have unknown age. **Over 24h** starts strictly after 24 hours. A log awaiting both parties counts once under **Both**.
- **Needs review** opens inbound documents awaiting review. **Unmatched** covers unlinked inbound logs except those marked **Ignore**. Receipt alone does not establish that a Purchase Invoice exists.

If A’s remaining December log needs attention after a timeout and B has waited 25 hours for both parties, **Needs action** and **Over 24h** each show 1. Choose A and the wait disappears. Selecting November still leaves A’s timeout visible.

### Workspace and status report

The **UAE Compliance** workspace (top level) shows number cards and charts for sent e-invoices (in progress, needing action, cleared this month) and received e-invoices (unmatched, needing review, received this month), with shortcuts to the settings, the log, **Inbound Invoices**, the VAT return and the reports.

Under **Received E-Invoices**, **Inbound Invoices Needing Review** counts invoices and credit notes whose overall **Status** is **Needs Review**. Select the card to open the filtered list. Open a record and read **Review Reason** to see what needs attention.

For outgoing documents, open **E-Invoices Needing Action**. The standard card opens the same logs it counts, across the companies and dates you can access. It includes active invoices and credit notes marked **Action Required** = **Yes**, plus older active **Invalid**, **Failed** and **Rejected** logs with no assessment. A blank assessment means the outcome is unknown. Filtering for **Yes** alone omits those older logs.

1. Open **UAE E-Invoice Status** and choose the company and date range. Use **Status**, **Processing Details** and **Action Required** together to narrow the results. Open the invoice or its log from the row.
2. Choose **Awaiting FTA Confirmation** to include documents awaiting both parties and reports awaiting final confirmation. **Awaiting Buyer Provider Confirmation** also includes documents awaiting both. Select **Awaiting Buyer Provider and FTA Confirmation** for the joint wait alone.
3. In the **UAE E-Invoice Log** list, use **Awaiting Confirmation** → **Buyer Provider**, **FTA** or **Both** for the same searches. Use the regular **Processing Details** filter for an exact match.

The report uses **E-Invoice Applicable** saved at submission, based on each company’s settings and **Posting Date**. Changes to **E-Invoice From** leave earlier decisions intact. The upgrade leaves earlier logs untouched. A new provider result can supply details later. **Not Sent** means an eligible invoice has no log, including after a log is removed. Verify the history before taking action. A missing log alone creates no alert.

## 7. When something looks wrong

| You see | Likely cause |
|---|---|
| "Invalid E-Invoice" on submit | A required identifier or address detail is missing; the message lists each. |
| Microvista reports “Data too long for column 'p_City'” | Check **City/Town** on the **Customer Address**. Use up to 64 characters. For an already rejected invoice, follow the [rejection procedure](#follow-a-submitted-invoice). |
| Microvista reports “Buyer VAT identifier (IBT-049-1) is required.” | Open **Errors** in the **E-Invoice Log**. If the buyer is registered for UAE VAT, check **TRN** on **Customer**. Otherwise, leave **TRN** blank and contact Microvista before amending the invoice. Never enter a TIN or trade licence number as the TRN. |
| TRN or TIN rejected | It does not match the pattern in UAE Compliance Settings (15 digits starting 1 ending 03; 10 digits starting 1). |
| Box 1 is zero for a standard rated sale | The invoice has no VAT Emirate, or its VAT is not on the Output VAT account. |
| A purchase is missing from Box 9 | It is blocked input VAT, attributed to exempt supplies, or not Standard Rated. |
| "Company Registration Incomplete" | The company has no Legal Registration Type, or a Trade License with no issuing authority. Set them on the company's UAE Compliance tab. |
| "VAT Exemption Reason Missing" | An exempt row has no reason. Set it on the Item Tax Template or the Item: the row takes it from there. |
| "Unit Code Missing" | The unit of measure has no **UN/ECE Code**. Enter it on the UOM. |
| "Charge in the Taxes Table" | The taxes table holds a charge that is not VAT, such as freight. Enter it as an item row. |
| "VAT Charged Under a Zero Rate Template" | An item's Item Tax Template raised a 0% tax template. Use a tax template that charges VAT, or remove the Item Tax Template from the item. |
| "Customer Address Missing" | Select the customer address on the invoice: the customer has a TRN, or the invoice is sent as an e-invoice. |
| "E-Invoice Was Attempted" | **Block Cancellation After an E-Invoice Was Sent** is on in UAE Compliance Settings. Issue a credit note. |
| E-invoice stays Generated | Check **Errors** on the log for the cause and **Status Detail** for the next retry. |
| Environment check failed before sending | Ask your administrator to [check the provider settings](UAE_COMPLIANCE_CONFIGURATION.md#environment-checks) and run **Test Connection** again. The app retries automatically while the log shows **Generated**. If it reaches **Failed**, use **Retry** on the log after the settings are corrected. |
| Log says provider settings changed | The log was created under another provider or environment. Restore the settings, then use **Retry**. |
| "Return Out of Date" when filing | Documents of the period changed after the return was generated. Generate it again. |
