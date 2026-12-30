frappe.query_reports["UAE E-Invoice Status"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "customer",
			label: __("Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: [
				"",
				"Not Sent",
				"Pending",
				"Pending Submission",
				"Generated",
				"Invalid",
				"Submitted",
				"Delivered",
				"Cleared",
				"Rejected",
				"Failed",
			],
		},
		{
			fieldname: "processing_details",
			label: __("Processing Details"),
			fieldtype: "Select",
			options: [
				"",
				"Processing",
				"Awaiting Confirmation",
				"Awaiting Buyer Provider Confirmation",
				"Awaiting FTA Confirmation",
				"Awaiting Buyer Provider and FTA Confirmation",
				"Report Received — Awaiting Final Confirmation",
				"Provider Retrying Transmission",
				"Automatic Retry Scheduled",
				"Pending Manual Submission",
				"Buyer Provider Confirmation Timed Out",
				"Correction Required",
				"Review Required",
				"Delivery Confirmed",
				"Tax Reporting Confirmed",
			],
		},
		{
			fieldname: "action_required",
			label: __("Action Required"),
			fieldtype: "Select",
			options: ["", "Yes", "No"],
		},
	],

	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname !== "status" || !data) return value;

		const color = {
			Cleared: "green",
			Delivered: "blue",
			Submitted: "blue",
			Pending: "orange",
			"Pending Submission": "orange",
			Generated: "orange",
			Invalid: "red",
			Rejected: "red",
			Failed: "red",
		}[data.status];
		return color ? `<span class="indicator-pill ${color}">${value}</span>` : value;
	},
};
