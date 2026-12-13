# Production setup

## Received invoices

Use **Role Permission Manager** to check native rights before enabling receipt.

- **System Manager** and **Accounts Manager** can run the saved company actions. The user running **Fetch Purchase Invoices** needs Create, Read and Write on **UAE Inbound Invoice** for the background job.
- **Accounts User** and **Accounts Manager** can open the **UAE Compliance** workspace, read **UAE E-Invoice Log** and read and edit **UAE Inbound Invoice**. Staff need access to the relevant Company, Supplier, Item and UOM records to make selections. No separate permissions are needed on **UAE Inbound Invoice Item**.
- Check **Supplier Part Number** on each Item and **UN/ECE Code** on the relevant UOM records. When several of the item's units share a code, staff choose the intended UOM.
- Give buyers Read access to the appropriate **Purchase Order** and **Warehouse** records. Staff reviewing existing transactions need Read on **Purchase Invoice** and **Purchase Receipt**. For each transaction they handle, check Create and Write for drafts, Submit for posting, and Delete, Cancel or Amend only for staff responsible for those corrections.
- Check **Buying Settings**, supplier exceptions, company warehouse defaults, item conversions, exchange rates and the default purchase tax template. Verify the company's input VAT account in **UAE Compliance Settings**. Test an order with one line partially received and confirm the outstanding quantities and tax before going live.

For previously logged invoices, see [Recover earlier Microvista receipts](../UAE_COMPLIANCE_CONFIGURATION.md#recover-earlier-microvista-receipts).
