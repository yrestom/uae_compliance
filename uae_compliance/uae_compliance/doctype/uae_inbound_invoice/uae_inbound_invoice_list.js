frappe.listview_settings["UAE Inbound Invoice"] = {
	hide_name_column: true,
	add_fields: ["currency"],
	get_indicator(doc) {
		const colors = {
			"Needs Review": "orange",
			"Partially Ready": "yellow",
			Ready: "green",
			"In Progress": "blue",
			Completed: "green",
		};
		return [__(doc.status), colors[doc.status], "status,=," + doc.status];
	},
};
