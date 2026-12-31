from uae_compliance.patches.add_dashboard_shortcut import execute as add_dashboard_shortcut
from uae_compliance.patches.v1.backfill_credit_note_original_value import (
	execute as backfill_credit_note_original_value,
)
from uae_compliance.uae_compliance.setup import (
	create_custom_fields,
	create_designated_zones,
	create_excise_rates,
	create_exemption_reasons,
	create_inbound_purchase_fields,
	fill_unit_codes,
	hide_erpnext_uae_fields,
	set_default_settings,
)
from uae_compliance.uae_compliance.setup.sales_item_tax_templates import create_sales_item_tax_templates
from uae_compliance.uae_compliance.utils.migration import (
	migrate_item_vat_flags,
	migrate_master_data,
	migrate_purchase_reverse_charge,
	migrate_vat_settings,
)


def after_install() -> None:
	create_custom_fields()
	create_inbound_purchase_fields()
	create_designated_zones()
	create_excise_rates()
	create_exemption_reasons()
	fill_unit_codes()
	set_default_settings()
	hide_erpnext_uae_fields()
	add_dashboard_shortcut()

	# Patches don't run on a fresh install, so migrate any existing ERPNext UAE data here too.
	# All of these are idempotent.
	migrate_item_vat_flags()
	backfill_credit_note_original_value()
	migrate_vat_settings()
	create_sales_item_tax_templates()
	migrate_master_data()
	migrate_purchase_reverse_charge()
