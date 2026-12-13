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

const REQUEST_API = "uae_compliance.uae_compliance.party_request.sender";
const REQUEST_SCOPES = ["Customers missing TRN or TIN", "All customers"];

// Asks which customers to email, shows how many that is, and queues the send once confirmed.
function send_information_requests() {
	const dialog = new frappe.ui.Dialog({
		title: __("Send Information Requests"),
		fields: [
			{
				fieldname: "scope",
				label: __("Customers"),
				fieldtype: "Select",
				options: REQUEST_SCOPES.join("\n"),
				default: REQUEST_SCOPES[0],
				onchange: () => show_request_counts(dialog),
			},
			{ fieldname: "counts", fieldtype: "HTML" },
		],
		primary_action_label: __("Send"),
		primary_action: ({ scope }) => {
			return frappe
				.call({
					method: `${REQUEST_API}.send_bulk`,
					args: { scope },
					freeze: true,
					btn: dialog.get_primary_btn(),
				})
				.then(() => {
					dialog.hide();
					frappe.show_alert({
						message: __("The emails are being sent."),
						indicator: "green",
					});
				});
		},
	});
	dialog.show();
	show_request_counts(dialog);
}

function show_request_counts(dialog) {
	const scope = dialog.get_value("scope");
	const version = (dialog.count_version || 0) + 1;
	dialog.count_version = version;
	dialog.get_primary_btn().prop("disabled", true);
	dialog.get_field("counts").$wrapper.empty();
	frappe
		.call({ method: `${REQUEST_API}.get_bulk_counts`, args: { scope } })
		.then(({ message }) => {
			if (dialog.count_version !== version) return;
			dialog.get_field("counts").$wrapper.html(
				`<p>${__("{0} customers will get an email.", [message.to_send])}</p>
				<p class="text-muted">${__("{0} more have no email in the primary contact and are skipped.", [
					message.without_email,
				])}</p>`
			);
			if (message.daily_room !== null && message.daily_room < message.to_send) {
				dialog
					.get_field("counts")
					.$wrapper.append(
						`<p class="text-muted">${__(
							"The daily email limit leaves room for {0} more today. Run the action again tomorrow for the rest.",
							[message.daily_room]
						)}</p>`
					);
			}
			dialog
				.get_primary_btn()
				.prop("disabled", !message.to_send || message.daily_room === 0);
		});
}

frappe.ui.form.on("UAE Compliance Settings", {
	refresh(frm) {
		frm.add_custom_button(
			__("Send Information Requests"),
			send_information_requests,
			__("Actions")
		);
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
		frappe
			.call({
				method: `${WEBHOOK_MODULES[locals[cdt][cdn].provider]}.register_webhook`,
				args: { setting: cdn },
				freeze: true,
			})
			.then((r) => frappe.msgprint(r.message));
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
