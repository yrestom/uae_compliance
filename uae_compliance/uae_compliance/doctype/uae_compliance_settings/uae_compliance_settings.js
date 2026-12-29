// What each provider reads from the Extra Configuration, with placeholder values to replace. Keys that
// would change behaviour when left as a sample (the ClearTax trn and branch) are left out.
const EXTRA_CONFIG_TEMPLATES = {
	ClearTax: { timeout: 60, inbound_days: 30 },
	Microvista: { client_code: "CLIENT_CODE", version: "v1", timeout: 60, inbound_days: 30 },
	"Omega One": { timeout: 60, inbound_days: 30 },
	Tronstride: { timeout: 60, inbound_days: 30 },
	Mock: { behavior: "clear" },
};

// The module of each provider that takes webhooks: its receiver and its registration.
const WEBHOOK_MODULES = {
	"Omega One": "uae_compliance.uae_compliance.einvoice.asp_clients.omega_one_webhook",
	Tronstride: "uae_compliance.uae_compliance.einvoice.asp_clients.tronstride_webhook",
};

const COMPANY_ACTIONS = ["test_connection", "fetch_purchase_invoices", "sync_invoice_status"];

frappe.ui.form.on("UAE Compliance Settings", {
	refresh(frm) {
		if (!frm.has_perm("write")) {
			frm.fields_dict.companies.grid.set_column_disp(COMPANY_ACTIONS, false);
		}
	},

	setup(frm) {
		["output_vat_account", "input_vat_account", "excise_tax_account"].forEach((fieldname) => {
			frm.set_query(fieldname, "vat_accounts", (doc, cdt, cdn) => {
				const row = locals[cdt][cdn];
				return { filters: { company: row.company, is_group: 0 } };
			});
		});
	},
});

function can_run_company_action(frm, row) {
	if (frm.is_dirty() || row.__islocal) {
		frappe.msgprint(__("Save UAE Compliance Settings before running this action."));
		return false;
	}
	if (!row.enabled) {
		frappe.msgprint(__("Enable this company and save UAE Compliance Settings before running this action."));
		return false;
	}
	return true;
}

for (const action of COMPANY_ACTIONS) {
	frappe.ui.form.on("UAE E-Invoice Company Setting", action, (frm, cdt, cdn) => {
		const row = locals[cdt][cdn];
		if (!can_run_company_action(frm, row)) return;

		return frappe.call({
			method: `uae_compliance.uae_compliance.doctype.uae_compliance_settings.uae_compliance_settings.${action}`,
			args: {
				setting: cdn,
				company: row.company,
				provider: row.provider,
				environment: row.environment,
			},
			freeze: true,
			callback({ message }) {
				if (action !== "test_connection") {
					// The worker's final result uses the dialog, even when it arrives immediately.
					frappe.show_alert(frappe.utils.escape_html(message));
					return;
				}
				if (row.provider === "Mock") {
					frappe.msgprint(frappe.utils.escape_html(message));
					return;
				}
				frappe.msgprint({
					title: __("Test Connection"),
					message: frappe.utils.escape_html(message.message ?? message),
					indicator: message.indicator ?? "green",
				});
			},
		});
	});
}

frappe.ui.form.on("UAE E-Invoice Company Setting", {
	form_render(frm, cdt, cdn) {
		// Where the provider is to call, as the server builds it in webhook_url().
		const row = locals[cdt][cdn];
		const webhookModule = WEBHOOK_MODULES[row.provider];
		if (!webhookModule) return;
		let extra = {};
		try {
			extra = JSON.parse(row.extra_config || "{}");
		} catch (e) {
			// Unreadable Extra Configuration: show the site's own address.
		}
		const base = (extra.webhook_base_url || frappe.urllib.get_base_url()).replace(/\/+$/, "");
		row.webhook_url = `${base}/api/method/${webhookModule}.receive?setting=${cdn}`;
		frm.fields_dict.companies.grid.refresh();
	},

	register_webhook(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!can_run_company_action(frm, row)) return;

		return frappe.call({
			method: `${WEBHOOK_MODULES[row.provider]}.register_webhook`,
			args: { setting: cdn },
			freeze: true,
			callback: (r) => frappe.msgprint(r.message),
		});
	},

	provider(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const template = EXTRA_CONFIG_TEMPLATES[row.provider];

		// Never overwrite what has already been typed in.
		if (template && !row.extra_config) {
			frappe.model.set_value(cdt, cdn, "extra_config", JSON.stringify(template, null, 2));
		}
	},
});
