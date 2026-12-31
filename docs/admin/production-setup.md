# Production setup

## Customers and outgoing invoices

1. Test the upgrade on a copy of your site before rollout. Migration adds five Customer fields and leaves the answers blank. Company customers must meet the new requirements on their next save, even if e-invoicing is disabled.
2. In **UAE Compliance**, open **UAE Master Data Issues** as an **Accounts Manager** or **System Manager**. Check Read access to Customer and Address. The report shows one row per issue on accessible records. Open each **Document** and follow [Set up a company customer](../UAE_COMPLIANCE_USER_GUIDE.md#set-up-a-company-customer). Repeat on production after migration. Confirm registration details with buyers before assigning statuses.
3. Check native rights for each task. Staff creating customers with addresses need Create on Customer and Address. Corrections need Read and Write on the affected records. Invoice staff need access to linked records and the relevant Create, Write and Submit rights on Sales Invoice.
4. Test [draft checks](../UAE_COMPLIANCE_USER_GUIDE.md#complete-an-invoice-before-saving) with manual entry, imports and any automated billing. Missing required buyer or address data blocks Save. Include [Invoice Type](../UAE_COMPLIANCE_CONFIGURATION.md#e-invoicing) on all in-scope submissions, including automated credit notes. Missing or inconsistent types block Submit. Correct the source data and rerun the affected operation. Check the day before and the day of a buyer’s **Mandatory From** date.
5. Review buyers taking delivery in the UAE, including foreign buyers. For Microvista, the app blocks non-export invoices and credit notes without an active buyer TRN, even with a Peppol address. Contact Microvista about buyers without UAE VAT registration before rollout. Exports do not require a TRN under this check. For domestic Microvista commercial invoices (480) using reporting address `9900000098`, also confirm the buyer’s **TIN (Peppol)** on **Customer**. Keep **Peppol Registered** set to **No** for off-network buyers. Also confirm the existing type 480 treatment of wholly exempt invoices with the adviser and provider.
6. Check **Company** → **UAE Compliance** with a user who can edit Company. **Manual E-Invoice Submission** is off by default. If enabled, test [sending an invoice and a credit note](../UAE_COMPLIANCE_USER_GUIDE.md#follow-a-submitted-invoice) in Sandbox with staff who have Submit permission on Sales Invoice. Use the **Pending Submission** list filter daily to find unsent documents, including those created automatically.
7. Check **UN/ECE Code** on the **Box** UOM. New installations use `XBX`. If the stored code is still `BX`, the app uses `XBX` when generating outgoing invoices and credit notes. This leaves the UOM record, existing documents, quantities and prices unchanged. Other configured codes are preserved. Fill in any missing code before issuing an e-invoice.
8. Check **Write** on **UAE Compliance Settings** and **Create** on **Item Tax Template** for staff configuring output VAT. **System Manager** and **Accounts Manager** normally have both. Save the account mapping and review the [sales templates](../UAE_COMPLIANCE_USER_GUIDE.md#choose-a-sales-item-tax-template) for each UAE company.
9. On the test site, use a registered seller and a standard sale of AED 500 before VAT. Confirm AED 25 VAT and a total of AED 525. Remove the output VAT row and confirm that unresolved missing VAT stops **Submit** before posting, including on an excluded sale. Restore the 5% row and apply a **Zero Rated** template to an eligible line. Verify zero VAT on that line and **Tax Invoice** for an in-scope sale.

## Compliance Dashboard

- **Accounts User**, **Accounts Manager** and **System Manager** can open the standard Page. Check **Read** on **Company**, **Sales Invoice**, **UAE E-Invoice Log** and **UAE Inbound Invoice** for the intended companies. Check access to **UAE E-Invoices Needing Action** and **UAE VAT Sales Register**, including **Report** on **UAE E-Invoice Log** and **Sales Invoice** respectively. Page access grants no extra document or report rights.
- For VAT, check **UAE Compliance Settings** → **VAT Accounts**. Verify **Filing Frequency** for the filing company and **Output VAT Account** for each covered company. Check the representative and members of each **UAE Tax Group**.
- On a test copy, open **UAE Compliance** as an accounts user. The standard public layout gains one **Compliance Dashboard** shortcut above the existing cards. The automatic sidebar also lists the page, usually after **Reports**. Compare [dashboard figures](../UAE_COMPLIANCE_USER_GUIDE.md#compliance-dashboard) with the source records for the same companies and dates. Check that **Refresh** leaves the logs unchanged.

### Add a shortcut to a customized layout

Installation and upgrade leave custom layouts, existing page links and conflicting labels in place. Check for a renamed shortcut or open `/desk/uae-dashboard` directly. To add a missing shortcut without resetting the layout, use a **Workspace Manager** account with developer mode off.

1. Open **UAE Compliance**, choose **…** → **Edit** and add a **Shortcut** block at the desired position.
2. Set **Type** to **Page**, **Link To** to `uae-dashboard` and **Label** to **Compliance Dashboard**. Choose another label if it is already used.
3. Choose **Add**, then **Save**. If Frappe asks you to **Save Layout**, this preserves the site layout against later app layout updates. Reopen the workspace and test the shortcut with an accounts user.

## Monitoring outgoing invoices

- Check **UAE E-Invoice Status** access and **Report** on **Sales Invoice** for the staff who monitor outgoing documents.
- The standard **E-Invoices Needing Action** card opens **UAE E-Invoices Needing Action**. Check access to that report and both **Read** and **Report** on **UAE E-Invoice Log**, especially for custom roles that previously had only **Read**. **Check Status** and **Retry** require **Write** on the log. The upgrade leaves your role settings unchanged.
- After upgrading a test copy, compare the card count with the rows it opens for an accounts user. The report card shows a count without the daily percentage change. A locally customized card keeps its previous behavior. See [Workspace and status report](../UAE_COMPLIANCE_USER_GUIDE.md#workspace-and-status-report).

## Received invoices

Use **Role Permission Manager** to check native rights before enabling receipt.

- **System Manager** and **Accounts Manager** can run the saved company actions. The user running **Fetch Purchase Invoices** needs Create, Read and Write on **UAE Inbound Invoice** for the background job.
- For [Revalidate](../UAE_COMPLIANCE_USER_GUIDE.md#revalidate-a-received-document), check Read and Write on **UAE E-Invoice Log** and Create, Read and Write on **UAE Inbound Invoice**. **Accounts Manager** and **System Manager** normally have these rights.
- **Accounts User** and **Accounts Manager** can open the **UAE Compliance** workspace, read **UAE E-Invoice Log** and read and edit **UAE Inbound Invoice**. Staff need access to the relevant Company, Supplier, Item and UOM records to make selections. No separate permissions are needed on **UAE Inbound Invoice Item**.
- Check **Supplier Part Number** on each Item and **UN/ECE Code** on the relevant UOM records. Set up the item's units and conversion factors for actual pack sizes before receiving stock. For example, a box of 24 pieces needs a factor of 24 when stock is counted in pieces. Inbound matching accepts both the earlier Box code `BX` and the international code `XBX`. Existing UOM records remain unchanged. Staff confirm ambiguous supplier units on the invoice.
- Give buyers Read access to the appropriate **Purchase Order** and **Warehouse** records. Staff reviewing existing transactions need Read on **Purchase Invoice** and **Purchase Receipt**. For each transaction they handle, check Create and Write for drafts, Submit for posting, and Delete, Cancel or Amend only for staff responsible for those corrections.
- Check **Buying Settings**, supplier exceptions, company warehouse defaults, item conversions, exchange rates and the default purchase tax template. Verify the company's input VAT account in **UAE Compliance Settings**. Test an order with one line partially received and confirm the outstanding quantities and tax before going live.

For previously logged invoices, see [Recover earlier Microvista receipts](../UAE_COMPLIANCE_CONFIGURATION.md#recover-earlier-microvista-receipts).
