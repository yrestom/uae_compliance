frappe.listview_settings["UAE E-Invoice Log"] = {
	onload(list) {
		const both = "Awaiting Buyer Provider and FTA Confirmation";
		const shortcuts = [
			[__("Buyer Provider"), ["Awaiting Buyer Provider Confirmation", both]],
			[
				__("FTA"),
				[
					"Awaiting FTA Confirmation",
					both,
					"Report Received — Awaiting Final Confirmation",
				],
			],
			[__("Both"), [both]],
		];
		for (const [label, stages] of shortcuts) {
			list.page.add_inner_button(
				label,
				async () => {
					list.start = 0;
					await list.filter_area.remove("processing_details");
					return list.filter_area.add(list.doctype, "processing_details", "in", stages);
				},
				__("Awaiting Confirmation")
			);
		}
	},
};
