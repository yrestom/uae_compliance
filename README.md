# UAE Compliance for ERPNext

[![ERPNext v15](https://img.shields.io/badge/ERPNext-v15-137866?style=flat-square)](https://github.com/yrestom/uae_compliance/tree/version-15)
[![ERPNext v16](https://img.shields.io/badge/ERPNext-v16-137866?style=flat-square)](https://github.com/yrestom/uae_compliance/tree/version-16)
[![License AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-425466?style=flat-square)](license.txt)

Prepare UAE VAT returns, send and receive e-invoices, and match supplier invoices to your purchases in ERPNext.
Use the **Compliance Dashboard** to compare companies and find invoices that need attention.

![Compliance Dashboard showing invoice activity, net invoiced sales, outbound and inbound counts, output VAT and credit notes](docs/images/compliance-dashboard.png)

*All screenshots use fictional companies and sample invoices.*

[Install](#install) · [First steps](#first-steps) · [User guide](docs/UAE_COMPLIANCE_USER_GUIDE.md) · [Provider setup](#supported-providers)

## Key features

- **VAT reporting** — Prepare the VAT 201 return, check the figures against the sales and purchase registers, and download the FTA Audit File.
- **VAT treatment** — Set VAT categories on item tax templates. Account for reverse charges, designated zones, tax groups and [VAT adjustments](docs/UAE_COMPLIANCE_CONFIGURATION.md#schemes-and-other-documents).
- **Invoices and credit notes** — Print full or simplified tax invoices and credit notes in English and Arabic. Show VAT in AED on foreign currency invoices.
- **PINT AE e-invoicing** — Check buyer details, addresses and unit codes before sending. Queue eligible documents automatically or send them manually.
- **Invoice tracking** — Open **UAE E-Invoice Status** to see which invoices await confirmation and which need action. Inspect the XML, provider response and attempts in **UAE E-Invoice Log**.
- **Purchase reconciliation** — Match received e-invoices to submitted Purchase Invoices by supplier, bill number, date and amounts.

## Supported providers

Each integration can send sales invoices, check their status and fetch supplier invoices. Select a provider for its setup instructions.

| Provider | Status and receipt updates | Environment check |
| --- | --- | --- |
| [Microvista](docs/UAE_COMPLIANCE_CONFIGURATION.md#microvista) | Polling | Requires the approved Sandbox address for testing |
| [Tronstride](docs/UAE_COMPLIANCE_CONFIGURATION.md#tronstride) | Polling and optional webhooks | Checks the company’s default environment at Tronstride |
| [ClearTax](docs/UAE_COMPLIANCE_CONFIGURATION.md#cleartax) | Polling | Checks known Sandbox and Production addresses |
| [Omega One](docs/UAE_COMPLIANCE_CONFIGURATION.md#omega-one) | Polling and optional webhooks | The app cannot verify the environment |

For local tests, [Mock](docs/UAE_COMPLIANCE_CONFIGURATION.md#mock) simulates clearance, rejection or a timeout without contacting a provider.

## Daily work on the dashboard

Open **UAE Compliance → Compliance Dashboard**. Choose one company or **All Companies**.
The dashboard only shows companies you can access that have e-invoicing enabled.

Under **Invoice activity**, choose **Compare → Outbound vs Inbound** to compare the two counts for the selected period.
Switch to **Previous period** to see how activity changed. Select a figure to open its records.

### Follow up on sales invoices

**Invoice follow-up** shows open work across all dates. Choose **Needs action** to see which invoices still need attention, even from earlier periods.

![Invoice follow-up with the Needs action tab selected and a list of sales invoices](docs/images/invoice-follow-up.png)

### Check unmatched supplier invoices

Choose **Unmatched** to find received e-invoices with no linked Purchase Invoice.
Run [UAE Purchase Reconciliation](docs/UAE_COMPLIANCE_USER_GUIDE.md#reconciling-purchases-with-received-e-invoices) to find existing purchases before you create a new one.

![Unmatched tab showing received e-invoices without a linked Purchase Invoice](docs/images/inbound-reconciliation.png)

## Install

Use `version-15` with Frappe 15.116.0 or later 15.x and ERPNext 15.129.1 or later 15.x.
Earlier ERPNext releases can miscount returns in a different unit of measure.
Use the Python version your Frappe release supports.
The development environment uses Python 3.12, Frappe 15.131.1 and ERPNext 15.129.3.

Run these commands from your bench directory. Replace `<site>` with your site name.

```bash
bench get-app --branch version-15 https://github.com/yrestom/uae_compliance
bench --site <site> install-app uae_compliance
bench --site <site> migrate
```

Run `bench --site <site> migrate` after each update. Review the [production checklist](docs/admin/production-setup.md) before rollout.

## First steps

For e-invoicing, start with a test company that uses AED as its base currency and has **Sandbox** credentials.

1. In **UAE Compliance Settings → VAT Accounts**, enter each UAE company’s VAT accounts and filing frequency.
2. Save the settings and check the **VAT Category** on each [sales Item Tax Template](docs/UAE_COMPLIANCE_USER_GUIDE.md#choose-a-sales-item-tax-template).
3. On **Company → UAE Compliance**, enter the TRN, **TIN (Peppol)** and legal registration details. Set the **Emirate** on the company address.
4. For e-invoicing, add the company under **UAE Compliance Settings → E-Invoice Companies**. Set **Provider**, **Environment** and **E-Invoice From**.
5. Enter the [provider credentials](docs/UAE_COMPLIANCE_CONFIGURATION.md#e-invoicing), check **Enabled** and save. Expand the saved row and choose **Test Connection**.

Check an invoice and a credit note with your provider before using **Production**.

## Documentation

| Guide | What you can find |
| --- | --- |
| [User guide](docs/UAE_COMPLIANCE_USER_GUIDE.md) | Daily tasks, VAT returns, [dashboard figures](docs/UAE_COMPLIANCE_USER_GUIDE.md#compliance-dashboard) and troubleshooting |
| [Configuration](docs/UAE_COMPLIANCE_CONFIGURATION.md) | Company settings, master data, VAT schemes and provider connections |
| [Production setup](docs/admin/production-setup.md) | Staff permissions and rollout checks |
| [Architecture](docs/UAE_COMPLIANCE_ARCHITECTURE.md) | How the app builds, checks and sends documents |
| [Verification](docs/UAE_VERIFICATION.md) | Sources for the tax rules |
| [Original plan](docs/UAE_COMPLIANCE_PLAN.md) and [checklists](docs/todo/README.md) | Design decisions and implementation progress |

## Development

Run `pre-commit install` in the app directory. Use a disposable test site with ERPNext and UAE Compliance installed.

```bash
bench --site <site> set-config allow_tests 1 --parse
bench --site <site> run-tests --app uae_compliance --skip-test-records
```

Install the [validation resources](docs/UAE_COMPLIANCE_ARCHITECTURE.md#e-invoicing-pint-ae) to include the PINT AE Schematron and UBL schema tests.

## License

[GNU Affero General Public License v3.0](license.txt)
