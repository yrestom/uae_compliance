# Production setup

## Customers and outgoing invoices

1. Test the upgrade on a copy of your site before rollout. Migration adds five Customer fields and leaves the answers blank. Company customers must meet the new requirements on their next save, even if e-invoicing is disabled.
2. In **UAE Compliance**, open **UAE Master Data Issues** as an **Accounts Manager** or **System Manager**. Check Read access to Customer and Address. The report shows one row per issue on accessible records. Open each **Document** and follow [Set up a company customer](../UAE_COMPLIANCE_USER_GUIDE.md#set-up-a-company-customer). Repeat on production after migration. Confirm registration details with buyers before assigning statuses.
3. Check native rights for each task. Staff creating customers with addresses need Create on Customer and Address. Corrections need Read and Write on the affected records. Invoice staff need access to linked records and the relevant Create, Write and Submit rights on Sales Invoice.
4. Test [draft checks](../UAE_COMPLIANCE_USER_GUIDE.md#complete-an-invoice-before-saving) with manual entry, imports and any automated billing. An incomplete in-scope invoice fails on Save. Correct the source data and rerun the affected operation. Check the day before and the day of a buyer’s **Mandatory From** date.
5. Review buyers taking delivery in the UAE, including foreign buyers. For Microvista, the app blocks non-export invoices and credit notes without an active buyer TRN, even with a Peppol address. Contact Microvista about buyers without UAE VAT registration before rollout. Exports do not require a TRN under this check. For domestic Microvista commercial invoices (480) using reporting address `9900000098`, also confirm the buyer’s **TIN (Peppol)** on **Customer**. Keep **Peppol Registered** set to **No** for off-network buyers. Also confirm the existing type 480 treatment of wholly exempt invoices with the adviser and provider.
6. Check **Company** → **UAE Compliance** with a user who can edit Company. **Manual E-Invoice Submission** is off by default. If enabled, test [sending an invoice and a credit note](../UAE_COMPLIANCE_USER_GUIDE.md#follow-a-submitted-invoice) in Sandbox with staff who have Submit permission on Sales Invoice. Use the **Pending Submission** list filter daily to find unsent documents, including those created automatically.

## Received invoices

Use **Role Permission Manager** to check native rights before enabling receipt.

- **System Manager** and **Accounts Manager** can run the saved company actions. The user running **Fetch Purchase Invoices** needs Create, Read and Write on **UAE Inbound Invoice** for the background job.
- **Accounts User** and **Accounts Manager** can open the **UAE Compliance** workspace, read **UAE E-Invoice Log** and read and edit **UAE Inbound Invoice**. Staff need access to the relevant Company, Supplier, Item and UOM records to make selections. No separate permissions are needed on **UAE Inbound Invoice Item**.
- Check **Supplier Part Number** on each Item and **UN/ECE Code** on the relevant UOM records. Set up the item's units and conversion factors for actual pack sizes before receiving stock. For example, a box of 24 pieces needs a factor of 24 when stock is counted in pieces. Inbound matching accepts both the earlier Box code `BX` and the international code `XBX`. Existing UOM records remain unchanged. Staff confirm ambiguous supplier units on the invoice.
- Give buyers Read access to the appropriate **Purchase Order** and **Warehouse** records. Staff reviewing existing transactions need Read on **Purchase Invoice** and **Purchase Receipt**. For each transaction they handle, check Create and Write for drafts, Submit for posting, and Delete, Cancel or Amend only for staff responsible for those corrections.
- Check **Buying Settings**, supplier exceptions, company warehouse defaults, item conversions, exchange rates and the default purchase tax template. Verify the company's input VAT account in **UAE Compliance Settings**. Test an order with one line partially received and confirm the outstanding quantities and tax before going live.

For previously logged invoices, see [Recover earlier Microvista receipts](../UAE_COMPLIANCE_CONFIGURATION.md#recover-earlier-microvista-receipts).
