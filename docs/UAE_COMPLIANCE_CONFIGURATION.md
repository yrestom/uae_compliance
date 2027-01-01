# Configuration

## UAE Compliance Settings (Single)
- **VAT Accounts** (one row per company): Output VAT account (required), Input VAT account, Excise Tax account, Filing Frequency (Quarterly Stagger 1/2/3 or Monthly).
- **Thresholds (AED):** simplified tax invoice 10,000; mandatory registration 375,000; voluntary 187,500.
- **Cash Payment Limit for Input VAT** (AED, empty or 0 = off): Executive Regulation Art 54(3), added by Cabinet Decision 149/2026, makes input VAT non-recoverable on a supply above an amount set by the Minister of Finance that is paid in cash. The amount had not been published on 10 October 2026, so it is a setting: enter it when it is, and until then the rule is off. A Purchase Invoice counts as paid in cash when it is paid on the invoice itself, or by a submitted Payment Entry, with a Mode of Payment of type Cash, or when it is marked **Cash Payment Intended** (the regulation covers a payment intended to be made in cash); the supply's value (the invoice total) is compared with the limit, not the cash part, as the regulation refers to the value of the supply. The VAT return reads this when it is generated, so a cash payment made later changes the return: a draft return then has to be generated again. A payment already reported in a filed return is not revisited.
- **Identifier validation:** `TRN Pattern` (default `^1[0-9]{12}03$`, the format the PINT AE Schematron checks: 15 digits, starting with 1 and ending with 03) and `TIN Pattern` (default `^1[0-9]{9}$`). The FTA publishes no checksum, and the patterns are editable. Spaces and hyphens are stripped before matching.

## Master data
- Company, Customer and Supplier hold **TRN**, **TIN (Peppol)** and Arabic names. Address holds the emirate and designated zone.
- **UAE Designated Zone** is seeded from secondary sources and is admin-editable; re-verify against the FTA legislation page.
- **VAT Category** comes from **Item Tax Template** for item exceptions. Select a template directly on a line or set a default in **Taxes** on **Item** or **Item Group**. Staff can review the resulting category on the Sales Invoice row.
- After a UAE company has an **Output VAT Account**, installation, the upgrade patch and saving **UAE Compliance Settings** add missing [sales Item Tax Templates](UAE_COMPLIANCE_USER_GUIDE.md#choose-a-sales-item-tax-template). Use a ledger ERPNext accepts in **Item Tax Template**, normally an account of type **Tax**. An unsupported ledger prevents template creation for that row.
- An enabled template for this company with the same VAT category, output account, rate and **Not Applicable** setting counts even under a local name. A 0% rate alone still permits a share of **Actual** VAT. The supplied 0% templates exclude the output account. If a name is taken, the new template has a numbered title. Existing templates and assignments stay unchanged. After changing accounts, review your existing item defaults and open drafts.
- Item Tax Template has a **Fetch VAT Accounts** button that adds the company's Output/Input accounts.
- With **Automatically Add Taxes and Charges from Item Tax Template** enabled in **Accounts Settings**, ERPNext can add a zero-rate row that takes its rate from each item. UAE Compliance records which rows ERPNext added. Older drafts and orders may lack that information. If a zero-rate warning appears, verify the VAT treatment and reapply the correct template before saving.
- **UAE Exemption Reason** is the list of VAT exemption reason codes (IBT-186). It starts with the four codes of the specification, and finance maintains it: nothing already edited is overwritten on migrate. The **VAT Exemption Reason** is a Link to it on the Item Tax Template, the Item and the item rows. An exempt row takes the reason of its Item Tax Template, else of its Item, and an exempt row without one blocks saving an in-scope e-invoice.
- Each e-invoice line uses the **UN/ECE Code** (`uae_uncefact_code`) on its **UOM**. UAE Compliance fills blank codes at installation. If you install the app before ERPNext setup, it also fills codes when the setup wizard finishes. Existing sites get a one-time update on migration. The app preserves codes you entered and fills blanks only for existing units named Nos (H87), Unit, Kg, Gram, Litre, Meter, Box, Pair, Hour, Day, Month or Pkt. Enter any missing codes on the UOM before saving an e-invoice. There is no fallback to H87.
- **Customer** requires **Buyer Category** for every Company customer, including existing customers on their next save. B2B and B2G companies also require **Customer Primary Address** and explicit answers to **UAE VAT Registered** and **Peppol Registered**. See [Set up a company customer](UAE_COMPLIANCE_USER_GUIDE.md#set-up-a-company-customer) for the conditional identifiers, status, reason and date. These checks apply site-wide regardless of seller settings.
- **Address:** the **Emirate** is required when the country is United Arab Emirates.
- **Company:** a company that sends e-invoices needs its Legal Registration Type, and for a Trade License its issuing authority. This is checked when the company is saved and when an invoice is submitted.
- Use **UAE Master Data Issues** to find incomplete customer records, missing emirates and alternative spellings of United Arab Emirates. The report leaves records unchanged. See [Production setup](admin/production-setup.md#customers-and-outgoing-invoices).

## Sales within a VAT group

1. In **UAE Tax Group**, enter **Group Name** and select **Representative Member**. Include the representative, seller and buyer in **Members**, each company once. Save the group.
2. On the buyer’s **Customer** form, open **Details** and check **Is Internal Customer**. Set **Represents Company** to the buying company. Add the seller under **Allowed To Transact With** and save. A shared TRN or common owner alone does not establish membership.
3. In **UAE Compliance Settings** → **VAT Accounts**, check the seller’s **Output VAT Account**. Save the settings to add missing sales templates.
4. Check the seller’s enabled **Item Tax Template** for **Out of Scope**. For automatic selection, it must contain only the output account at 0% with **Not Applicable** checked.

If **Missing VAT Accounts** lists Input VAT, leave it off this sales template. Adding it with **Fetch VAT Accounts** prevents automatic selection.

A [sale between two members](UAE_COMPLIANCE_USER_GUIDE.md#sell-to-another-vat-group-member) needs no special **Tax Category** or changes to **Item** or **Item Group**. Existing item restrictions still apply.

The app checks current **Members**. **Effective From** does not track when each company joined or left. Ask finance to review backdated sales across membership changes.

## ERPNext's built-in UAE localization
Its custom fields (`is_zero_rated`, `is_exempt`, `vat_emirate`, `company_trn`, `reverse_charge`, ...) are hidden with Property Setters, which apply site-wide. Data is kept. On install and migrate, existing data is migrated: Item flags to VAT Category, UAE VAT Settings accounts to UAE Compliance Settings (liability = Output, asset = Input; ambiguous cases are logged in Error Log), TRN, Arabic names, emirate, tourist refunds and reverse-charge flags. Submitted documents' item rows are never modified.

## VAT 201 return
Create a **UAE VAT Return** for the company and period, then **Generate Return**. It fills boxes 1a-1g, 2-11 and the net figures (boxes 12-14); tick **Request a Refund** for box 15. Standard rated sales need a VAT Emirate on the invoice. **Mark as Filed** locks the return. **Download FAF** produces the FTA Audit File for the period. The **UAE VAT Sales Register** and **UAE VAT Purchase Register** list the invoices behind each box.

## E-invoicing
Open **UAE Compliance Settings** and add a row per company: tick **Enabled**, choose the **Provider** and **Environment** (Sandbox or Production), set **E-Invoice From** (invoices dated earlier are not sent), and fill in the provider's connection fields. **Retry Limit** (default 5) applies to all companies. **Block Cancellation After an E-Invoice Was Sent** (off by default) refuses to cancel any invoice whose sending was attempted, including a rejected one, so that a credit note is issued instead. **Exclude Sales Within the VAT Group** affects e-invoicing only. For the 24 months from 1 January 2027, set **Exclude Until** to 31 December 2028. **Require HSN/SAC Code on Items** is on by default. The company needs its **TIN (Peppol)** (the Peppol endpoint, 10 digits), TRN and **Legal Registration** (type and ID: Trade License with its issuing authority, Emirates ID, Passport with its issuing country, or Cabinet Decision). Invoices to individuals and to customers whose Buyer Category is B2C are not e-invoiced.

**Imports, API and automated billing.** For ordinary [sales within a VAT group](#sales-within-a-vat-group), supply valid Out of Scope item templates even outside e-invoicing. The Desk default does not rewrite imports, API invoices or Auto Repeat rows. The same VAT checks apply at Submit.

Before submitting an in-scope Sales Invoice, supply `uae_invoice_type` with the exact text **Tax Invoice** or **Commercial Invoice**. For `is_return = 1`, use **Tax Credit Note** or **Commercial Credit Note**. Send the label in English. The app maps it to the provider code. Follow the [line category rules](UAE_COMPLIANCE_USER_GUIDE.md#create-a-sales-invoice) and include this field in any process that submits automatically. Previously submitted documents need no backfill or resubmission.

| Source of an in-scope invoice | Before turning on automatic submission |
|---|---|
| **Auto Repeat** | The new invoice reuses the **Invoice Type** selected on the reference. If the reference has no type, clear **Submit on Creation** and choose the type on each draft. Review recurring dates, items and taxes before enabling submission. |
| **Subscription** | Clear **Submit Generated Invoices** to review each draft unless an integration supplies the type before submission. |
| **POS closing** | ERPNext submits the consolidated invoice or credit note during closing. Test the closing process for business customers in Sandbox. If it cannot supply the type, use **Sales Invoice** for those in-scope transactions. |

**Transaction Type** on Desk edits the existing checkboxes. For imports and API calls set the relevant fields to 1 and leave the rest clear. The app calculates **Export** and **Simplified Tax Invoice**.

| Selection | Field |
|---|---|
| Supply Involving Free Trade Zone | `uae_is_free_zone_supply` |
| Supply through E-commerce | `uae_is_ecommerce_supply` |
| Continuous Supply | `uae_is_continuous_supply` |
| Disclosed Agent Billing | `uae_is_agent_billing` |
| Summary Invoice | `uae_is_summary_invoice` |
| Profit Margin Scheme | `uae_is_margin_scheme` |
| Deemed Supply | `uae_is_deemed_supply` |

**When to send.** In **Company** → **UAE Compliance**, leave **Manual E-Invoice Submission** off for automatic sending on **Submit** (the default). To send separately, check it and save the company. Each eligible Sales Invoice or credit note submitted from then on posts normally and waits at **Pending Submission**. Open the invoice and choose **Send E-Invoice** to queue it. Changing this option affects future submissions only. It leaves existing invoices, validation, retries and incoming documents unchanged.

**Buyer routing.** The seller’s **E-Invoice From** controls when the app checks invoices. The buyer’s **Mandatory From** controls eligibility for a reporting address. For an ordinary sale to a B2B or B2G company, the app uses the registered buyer’s UAE Peppol address. For an unregistered buyer, delivery abroad uses `9900000099`. Domestic delivery uses `9900000098` only with a documented **Not subject** status or a **Posting Date** before the buyer’s **Mandatory From** date. **Deemed Supply** uses `9900000097`. Keep these codes separate from buyer identifiers. Before manually rebuilding an older invoice, check for changes in the customer’s registration. A rebuild reads current customer details.

Each Sales Invoice records the result on submission: **E-Invoice Applicable**, and **Why Not Applicable** when it is not (start date, exclusion, B2C or VAT group). Saving an in-scope draft requires company, billing and shipping addresses. Even outside e-invoicing, a UAE invoice for a customer with a TRN requires **Customer Address** at submission. A charge in the taxes table that is not VAT (freight) cannot be sent, and the invoice is refused: enter it as an item row. A discount on the whole invoice is sent, spread into the item rows. A Sales Taxes and Charges Template that charges 0% VAT cannot be combined with an item whose Item Tax Template raises the rate.

**Rounding:** the site's Rounding Method (System Settings) should be Commercial Rounding. Banker's Rounding can make the VAT differ by 0.01 from the network's figure. The app warns and does not change the setting.

**Cancellation workflow:** a workflow action such as "Request for cancelation" is part of the site, not of this app. To hide it once an e-invoice exists, add the condition `not doc.uae_einvoice_status` to its transition.

Each invoice shows its e-invoice status; the **UAE E-Invoice Log** holds the XML, the provider's response, errors and attempts, and has **Retry** and **Check Status** buttons. Changing a company's provider or environment does not move existing logs: they keep using the ones they were created under, so finish or retry them before switching.

### Manual actions for one company

Save **UAE Compliance Settings**, then expand an enabled row in **E-Invoice Companies**. Users need write access to the settings and read access to the table at permission level 1. **Sync Invoice Status** checks only the **UAE E-Invoice Log** records the user can read. The default **System Manager** and **Accounts Manager** roles have these rights.

- **Test Connection** uses the saved provider credentials. Review the [environment check](#environment-checks) before testing an invoice. To verify that the provider accepts an invoice, complete a separate sandbox submission.
- **Fetch Purchase Invoices** and **Sync Invoice Status** require a worker listening on the `long` queue. Both work with the scheduler paused. The user who starts the action receives the result in Desk. If the user sees **Queued** but no result, check the worker and the site's Socket.IO connection. For technical details of a failed action, check **Error Log**. See [the user guide](UAE_COMPLIANCE_USER_GUIDE.md#check-one-companys-connection-and-invoices) for the records each action updates.

### Environment checks

A green **Test Connection** result means the connection succeeded and the provider's company default or known **Endpoint URL** matches **Environment**. An orange result means the connection succeeded but the app could not verify the environment. Confirm the account and address with the provider. The orange warning appears only during **Test Connection** and leaves sending, receiving, retries, status checks and webhook registration available.

Use the direct HTTPS API address for **Microvista** and **ClearTax**. The app stops if either service redirects the request.

If the settings conflict or a required check fails, the app stops the affected operation. Correct the saved settings and run **Test Connection** again. The app checks the environment again when sending or retrying an invoice, fetching purchases, checking status or registering a webhook where supported.

### Microvista
| Field | Value |
|---|---|
| Provider | Microvista |
| Endpoint URL | `https://sandbox-api-ae.microvistatech.com` for Sandbox or the production HTTPS address supplied by Microvista |
| Client ID | the Access Key (`x-apiSecret`) |
| Client Secret | the secret key (`x-secretKey`) |
| Extra Configuration | JSON: `{"client_code": "<code>"}`; optional `version` (default `v1`), `inbound_days` (how far back received invoices are listed, default 30) and `timeout` in seconds (default 60) |

For **Sandbox**, the app accepts only the sandbox API address above. For **Production**, the app blocks the sandbox address. It cannot independently verify a production address, so a successful production connection shows an orange warning.

The **TIN (Peppol)** on the company's **UAE Compliance** tab must match the Microvista account. Use a test company for sandbox credentials. Replace the `CLIENT_CODE` placeholder in **Extra Configuration** with the provider's **Client Code**.

**Test Connection** requests a fresh token and reads the purchase invoice list without importing any records. An empty list confirms access. If Microvista rejects the request or returns an invalid list, the check fails even if it issued a token. Check the **Client Code** and company TIN before trying again. Use the sandbox until a document has been sent, polled to Cleared and checked in Microvista's portal.

### Recover earlier Microvista receipts

Ordinary fetches skip references already logged. Migration does not contact the provider. To recover line details for selected historical receipts, confirm the enabled **Microvista** company and environment in **UAE Compliance Settings**. On the server, replace the examples with your site, company, environment and **UAE E-Invoice Log** names. Start with one name.

```sh
bench --site example.localhost execute uae_compliance.uae_compliance.einvoice.inbound.recover_microvista \
  --kwargs '{"company":"Example LLC","environment":"Sandbox","logs":["UAE-EINV-00042"]}'
```

Check the result against **UAE Inbound Invoice** before including more names in the list. Each name returns the work document or a reason why it was skipped. Retry unavailable details later. Investigate mismatched references with the provider. Recovery keeps the historical log and existing staff choices. It reads current detail amounts, so the amount due can differ from the old log.

**UAE Purchase Reconciliation** uses the recovered document type, net amount and VAT for both invoices and credit notes. A fully paid invoice can have zero due and still match its full net amount and VAT. An older log can say **Invoice** while the recovered **Document Type** is **Credit Note**. Review any existing conflicting match before using **Unlink** and **Run Matching**.

See [production setup](admin/production-setup.md) for the rights needed to receive and prepare invoices.

### Omega One
| Field | Value |
|---|---|
| Provider | Omega One |
| Endpoint URL | the full API base: `https://one.omegainfosystems.net/ords/omega/api/v1` (the host alone returns 404) |
| Client ID | not used |
| Client Secret | the company's API key (`mzk_...`), from *Setup > API Keys* in Omega One |
| Extra Configuration | optional JSON: `inbound_days` (how far back received invoices are listed, default 30) and `timeout` in seconds (default 60), and `webhook_base_url` (the public address of this site, for a site behind a tunnel) |
| Webhook URL | read-only: the address Omega One calls |
| Webhook Secret | filled by *Register Webhook*; paste it by hand if Omega staff made the webhook |

**Test Connection** checks whether Omega One responds. It cannot verify which company or environment the key belongs to, so a successful test shows an orange warning. Use a separate test company and its own API key for **Sandbox**. Changing **Environment** alone does not switch the account.

The key belongs to one company in Omega One, so give each company its own row. It needs the scopes `customers:read`, `customers:write`, `items:read`, `items:write`, `invoices:read`, `invoices:write`, `invoices:post` and `purchases:read`. The customer's legal name must be unique among Omega One's customers and suppliers. A posted document in Omega One is final, so use its test company until a document has been sent and shown as sent in Omega One.

**Webhooks (optional).** Omega One can tell us when a document changes or a purchase invoice arrives, so the status usually shows sooner than at the next poll (how soon depends on Omega One and the background queue). The site must be reachable over public HTTPS, and Omega must open its host first (otherwise registration says to ask Omega to open it). The key also needs the scope `webhooks:manage`. Save the row, then press **Register Webhook**: the secret is stored and Omega One's test call is shown. Pressing it again for the same address gives the webhook a new secret. Omega One allows 3 active webhooks per client. Polling stays on as the backstop; a development site without public HTTPS stays on polling alone.

### Tronstride
| Field | Value |
|---|---|
| Provider | Tronstride |
| Endpoint URL | the API base: `https://app.aigentrix.ai/external/api/v1` |
| Client ID | the company's numeric id at Tronstride (the `id` from `GET /companies`), not a name or a code |
| Client Secret | the organisation's API key (`X-API-KEY`), from *Settings > API Keys* in Tronstride |
| Extra Configuration | optional JSON: `inbound_days` (how far back received invoices are listed, default 30), `timeout` in seconds (default 60) and `webhook_base_url` (the public address of this site, for a site behind a tunnel) |
| Webhook URL | read-only: the address Tronstride calls |
| Webhook Secret | filled by *Register Webhook* |

In [Tronstride](https://www.tronstride.com/api-docs/), open the company identified by **Client ID** under **Settings → Companies**. On the **E-Invoice** tab, set the default environment to match **Environment** in ERPNext. **Sandbox** requires `SANDBOX` and **Production** requires `LIVE`. Choose **Save Configuration**. For testing, keep the test company on `SANDBOX` until an invoice and a credit note have reached **Delivered** and **Cleared**.

In **UAE Compliance Settings**, save and expand the enabled company row, then choose **Test Connection**. The app checks the company's default when you test the connection and before creating or updating a draft, fetching purchases, checking status or registering a webhook. If the default differs, is missing or is unrecognised, the app stops the operation. For example, if ERPNext expects **Sandbox** and Tronstride reports `LIVE`, confirm the test company's **Client ID** and ask the account owner to restore `SANDBOX` in Tronstride. Run **Test Connection** again. If a draft itself reports a different environment, the app stops before submitting it.

The scheduler checks invoice status automatically. Webhooks can show changes sooner.

**Webhooks (optional).** Tronstride can tell us when an invoice changes, its documents are ready or an invoice arrives. The site must be reachable over public HTTPS (Tronstride refuses `http://`, localhost and private addresses), and the site needs at least two web workers: Tronstride verifies the address with a call to this site while the registration is waiting for its answer. Save the row, then press **Register Webhook**: the subscription is made, its secret stored, and Tronstride verifies and tests the address. Pressing it again for the same address gives the subscription a new secret. Tronstride allows one webhook per company and environment, so one that calls another address has to be deleted in Tronstride first; it is never replaced. A development site without public HTTPS stays on polling alone.

### ClearTax
| Field | Value |
|---|---|
| Provider | ClearTax |
| Endpoint URL | the API base, for example `https://api-sandbox.mea.cleartax.com` (production: `https://api.mea.cleartax.com`) |
| Client ID | not used |
| Client Secret | the API client's secret, from the ClearTax portal |
| Extra Configuration | optional JSON: `trn` and `branch` (sent as `x-clear-trn` and `x-clear-branch`; leave them out unless ClearTax asks, as a TRN that does not match is refused with a bare 403), `inbound_days` (default 30) and `timeout` in seconds (default 60) |

The app checks the two addresses above against **Environment** before requesting or using a token. Selecting **Sandbox** with the production address, or **Production** with the sandbox address, stops the operation. If ClearTax supplies a different HTTPS address, confirm it with ClearTax before use. A successful connection to an unrecognised address shows an orange warning.

The company's UAE TIN is the taxpayer. Companies that use the same ClearTax client secret share one access token. **Test Connection** refreshes that token and counts toward the sandbox limit of 10 token requests an hour. Each new token revokes the previous one. **Do not use the same client secret in another system.** If another integration signs this app out, the app tries to renew its token once. The portal may also restrict the client secret to allowed IP addresses.

A document number can be sent once on the sandbox account tested: ClearTax keeps a rejected document and blocks its number. The app therefore never sends a rejected number again, with any provider: the user cancels the rejected invoice and amends it (a new number).

### Mock
Provider `Mock` talks to nobody. Extra Configuration `{"behavior": "clear"}` clears documents over successive status checks. Set `behavior` to `reject` to reject documents, or to `timeout` to simulate a timeout on submission. For development and tests only.

## Schemes and other documents
- **UAE VAT Adjustment:** bad debt relief and other non-transaction adjustments that appear in the adjustment column of the return.
- **UAE Capital Asset:** assets of AED 5,000,000 or more whose input VAT is adjusted over 5 years (10 for buildings).
- **UAE Excise Rate:** excise rates by category; **UAE Tax Group:** the members and representative of a VAT group.
- **Print formats:** UAE Tax Invoice, UAE Simplified Tax Invoice and UAE Tax Credit Note. VAT is shown in AED on foreign-currency documents. QR codes (setting **Show QR Code**) are not printed for e-invoicing companies, as the e-invoice replaces them.
- **Product Bundle > Principal Component:** names the component whose VAT treatment a composite supply (an inseparable bundle) takes. The bundle item must carry that VAT Category, Item Tax Template and rate; a warning shows when its category differs.
