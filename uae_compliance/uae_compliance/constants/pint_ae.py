"""PINT AE (Peppol UAE e-invoicing) constants, from the specification bundle at
https://docs.peppol.eu/poac/ae/pint-ae/ (version 1.0.4) and the MoF Guidelines. See
docs/UAE_VERIFICATION.md section 4."""

CUSTOMIZATION_ID = "urn:peppol:pint:billing-1@ae-1"
PROFILE_ID = "urn:peppol:bis:billing"

# Participant identifier scheme for the UAE: the 10 digit TIN.
ENDPOINT_SCHEME = "0235"
# Predefined addresses for reporting without delivery over the network.
ENDPOINT_DEEMED_SUPPLY = "9900000097"
ENDPOINT_BUYER_NOT_ON_NETWORK = "9900000098"
ENDPOINT_EXPORT = "9900000099"

INVOICE_TYPE_CODE = "380"
CREDIT_NOTE_TYPE_CODE = "381"
# A document whose lines are all exempt or out of scope is an "out of scope" invoice (rule ibr-151-ae
# keeps such lines off 380/381, and ibr-122-ae keeps 480/81 to E and O).
OUT_OF_SCOPE_INVOICE_TYPE_CODE = "480"
OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE = "81"
INVOICE_TYPE_CODES = {
	"Tax Invoice": INVOICE_TYPE_CODE,
	"Commercial Invoice": OUT_OF_SCOPE_INVOICE_TYPE_CODE,
	"Tax Credit Note": CREDIT_NOTE_TYPE_CODE,
	"Commercial Credit Note": OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE,
}
INVOICE_TYPE_SELECT_OPTIONS = "\n" + "\n".join(INVOICE_TYPE_CODES)
NO_VAT_CATEGORY_CODES = ("E", "O")

# Type of goods subject to the reverse charge (BTAE-09, rule ibr-006-ae). The code list has no entry for
# metal scrap, so a metal scrap supply cannot be sent as an e-invoice. The list names "Gold and
# Diamonds"; precious metals and stones are sent under it as its closest entry.
REVERSE_CHARGE_NATURE_CODES = {
	"Crude or Refined Oil": "DL8.48.3.1",
	"Natural Gas": "DL8.48.3.2",
	"Pure Hydrocarbons": "DL8.48.3.3",
	"Electronic Devices": "DL8.48.8.2",
	"Precious Metals and Stones": "DL8.48.8.1",
}
GTIN_SCHEME = "0160"
GTIN_LENGTHS = (8, 12, 13, 14)

# Tax category codes (IBT-151). There is no code for exports: those are flagged in the transaction
# type (ProfileExecutionID).
CATEGORY_CODES = {"Standard Rated": "S", "Zero Rated": "Z", "Exempt": "E", "Out of Scope": "O"}
REVERSE_CHARGE_CODE = "AE"
# "Standard rate additional VAT": the code of a profit margin scheme line (a Latin N; the code list file
# spells it with a Greek capital nu, but the rules and the official sample use the Latin letter).
MARGIN_SCHEME_CODE = "N"
SUPPORTED_CATEGORIES = tuple(CATEGORY_CODES)

# ProfileExecutionID: eight 0/1 flags (BTAE-02).
FLAG_FREE_TRADE_ZONE = 0
FLAG_DEEMED_SUPPLY = 1
FLAG_MARGIN_SCHEME = 2
FLAG_SUMMARY = 3
FLAG_CONTINUOUS = 4
FLAG_AGENT_BILLING = 5
FLAG_E_COMMERCE = 6
FLAG_EXPORT = 7

# Country subdivision codes of the emirates (IBT-039, IBT-054).
EMIRATE_SUBDIVISIONS = {
	"Abu Dhabi": "AUH",
	"Dubai": "DXB",
	"Sharjah": "SHJ",
	"Ajman": "AJM",
	"Umm Al Quwain": "UAQ",
	"Ras Al Khaimah": "RAK",
	"Fujairah": "FUJ",
}

# Legal registration identifier types (BTAE-15, BTAE-16) and their scheme agency IDs.
LEGAL_REGISTRATION_TYPES = {
	"Trade License": "TL",
	"Emirates ID": "EID",
	"Passport": "PAS",
	"Cabinet Decision": "CD",
}
LEGAL_REGISTRATION_SELECT_OPTIONS = "\n" + "\n".join(LEGAL_REGISTRATION_TYPES)

# VAT exemption reason codes (IBT-186): the starting list of the UAE Exemption Reason master, which
# finance maintains from there.
EXEMPTION_REASONS = {
	"DL8.46.1": "Financial services",
	"DL8.46.2": "Residential units",
	"DL8.46.3": "Bare land",
	"DL8.46.4": "Local passenger transport",
}

# Credit note reason codes (BTAE-03).
CREDIT_REASONS = {
	"DL8.61.1.A": "The supply was cancelled",
	"DL8.61.1.B": "The tax treatment changed because the nature of the supply changed",
	"DL8.61.1.C": "The agreed consideration was altered (for example bad debt relief)",
	"DL8.61.1.D": "Goods or services were returned and the consideration returned",
	"DL8.61.1.E": "Tax was charged or the tax treatment applied in error",
	"VD": "Volume discount",
}
CREDIT_REASON_SELECT_OPTIONS = "\n" + "\n".join(CREDIT_REASONS)

# Payment means: "instrument not defined". Credit transfer (30) would need an account identifier.
PAYMENT_MEANS_CODE = "1"

# UN/ECE Recommendation 20 unit codes the UOM master starts with. Finance keeps the codes from
# there (UOM.uae_uncefact_code); a unit with no code stops the invoice.
UNIT_CODES = {
	"Nos": "H87",
	"Unit": "H87",
	"Kg": "KGM",
	"Gram": "GRM",
	"Litre": "LTR",
	"Meter": "MTR",
	"Box": "XBX",
	"Pair": "PR",
	"Hour": "HUR",
	"Day": "DAY",
	"Month": "MON",
	"Pkt": "XPA",
}

# Item type (BTAE-13): goods need an HS code, services a service accounting code.
ITEM_TYPE_CODES = {"Goods": "G", "Services": "S", "Both": "B"}
ITEM_TYPE_SELECT_OPTIONS = "\n" + "\n".join(ITEM_TYPE_CODES)

# Frequency of billing (BTAE-06). "Others" (OTH) requires an invoice note (ibr-160-ae).
BILLING_FREQUENCIES = {
	"Daily": "DLY",
	"Weekly": "WKY",
	"Once in 15 days": "Q15",
	"Monthly": "MTH",
	"Once in 45 days": "Q45",
	"Once in 60 days": "Q60",
	"Quarterly": "QTR",
	"Yearly": "YRL",
	"Half-Yearly": "HYR",
	"Others": "OTH",
}
BILLING_FREQUENCY_SELECT_OPTIONS = "\n" + "\n".join(BILLING_FREQUENCIES)

# UAE standard time. The e-invoice IssueTime carries an offset.
UTC_OFFSET = "+04:00"

# VAT identifier format from the Schematron (rule ibr-132-ae): 15 digits, starting with 1 and
# ending with 03. The TIN (Peppol participant identifier) is 10 digits starting with 1.
PINT_TRN_PATTERN = r"^1[0-9]{12}03$"
PINT_TIN_PATTERN = r"^1[0-9]{9}$"
