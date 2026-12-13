# Production setup

## Received invoices

Use **Role Permission Manager** to check native rights before enabling receipt.

- **System Manager** and **Accounts Manager** can run the saved company actions. The user running **Fetch Purchase Invoices** needs Create, Read and Write on **UAE Inbound Invoice** for the background job.
- **Accounts User** and **Accounts Manager** can open the **UAE Compliance** workspace, read **UAE E-Invoice Log** and read and edit **UAE Inbound Invoice**. Staff need access to the relevant Company, Supplier, Item and UOM records to make selections. No separate permissions are needed on **UAE Inbound Invoice Item**.
- Check **Supplier Part Number** on each Item and **UN/ECE Code** on the relevant UOM records. When several of the item's units share a code, staff choose the intended UOM.

For previously logged invoices, see [Recover earlier Microvista receipts](../UAE_COMPLIANCE_CONFIGURATION.md#recover-earlier-microvista-receipts).
