import frappe
from frappe.utils import flt


def get_margin_weights(items, invoice, original_ratios):
	"""Allocate the invoice's Actual VAT by positive margin. ERPNext allocates Actual by net sales."""
	if invoice.is_return:
		# A credit keeps the original purchase price even for a partial return. Without a link,
		# use the value of the credited line.
		return [abs(flt(item.base_net_amount)) * original_ratios.get(item.name, 1) for item in items]

	rate = flt(invoice.conversion_rate) or 1
	return [
		max(0.0, abs(flt(item.base_net_amount)) - abs(flt(item.uae_margin_purchase_price)) * rate)
		for item in items
	]


def get_original_margin_ratios(credit_items) -> dict:
	"""Share of each credited row's value that was margin, keyed by credit note row."""
	credited = {item.name: item.sales_invoice_item for item in credit_items if item.get("sales_invoice_item")}
	if not credited:
		return {}

	originals = {
		row.name: row
		for row in frappe.get_all(
			"Sales Invoice Item",
			filters={"name": ["in", list(set(credited.values()))]},
			fields=["name", "parent", "base_net_amount", "uae_margin_purchase_price"],
		)
	}
	conversion = {
		name: flt(rate) or 1
		for name, rate in frappe.get_all(
			"Sales Invoice",
			filters={"name": ["in", list({row.parent for row in originals.values()})]},
			fields=["name", "conversion_rate"],
			as_list=True,
		)
	}

	ratios = {}
	for name, original_name in credited.items():
		original = originals.get(original_name)
		net = flt(original.base_net_amount) if original else 0
		if not original or net <= 0:
			continue

		cost = abs(flt(original.uae_margin_purchase_price)) * conversion.get(original.parent, 1)
		ratios[name] = max(0.0, net - cost) / net

	return ratios


def share_in_cents(total: float, weights: list[float]) -> list[float]:
	"""`total` divided among the weights in whole cents, so that the shares add up to it exactly. The
	cents that rounding leaves over go to the largest remainders; a zero weight takes nothing."""
	cents = round(abs(total) * 100)
	weight_sum = sum(weights)
	if not cents or weight_sum <= 0:
		return [0.0] * len(weights)

	raw = [weight * cents / weight_sum for weight in weights]
	whole = [int(value) for value in raw]
	leftover = cents - sum(whole)
	for index in sorted(range(len(raw)), key=lambda i: raw[i] - whole[i], reverse=True)[:leftover]:
		whole[index] += 1

	sign = 1 if total >= 0 else -1
	return [sign * value / 100 for value in whole]
