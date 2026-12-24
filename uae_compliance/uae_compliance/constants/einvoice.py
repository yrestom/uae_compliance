# Statuses of an e-invoice, normalized across providers. Cleared is the terminal success: the
# invoice has passed the network and been reported to the FTA.
STATUS_PENDING = "Pending"
STATUS_PENDING_SUBMISSION = "Pending Submission"
STATUS_GENERATED = "Generated"
STATUS_INVALID = "Invalid"
STATUS_SUBMITTED = "Submitted"
STATUS_DELIVERED = "Delivered"
STATUS_CLEARED = "Cleared"
STATUS_REJECTED = "Rejected"
STATUS_FAILED = "Failed"

STATUSES = [
	STATUS_PENDING,
	STATUS_PENDING_SUBMISSION,
	STATUS_GENERATED,
	STATUS_INVALID,
	STATUS_SUBMITTED,
	STATUS_DELIVERED,
	STATUS_CLEARED,
	STATUS_REJECTED,
	STATUS_FAILED,
]
STATUS_SELECT_OPTIONS = "\n".join(STATUSES)

# Buyer categories. B2C is out of scope for e-invoicing.
BUYER_CATEGORIES = ["B2B", "B2G", "B2C"]
BUYER_CATEGORY_SELECT_OPTIONS = "\n" + "\n".join(BUYER_CATEGORIES)

# Once an invoice has been sent it can no longer be cancelled: a credit note corrects it.
SENT_STATUSES = (STATUS_SUBMITTED, STATUS_DELIVERED, STATUS_CLEARED)
# Statuses the scheduler still has work to do on.
SUBMIT_PENDING_STATUSES = (STATUS_GENERATED,)
POLL_STATUSES = (STATUS_SUBMITTED, STATUS_DELIVERED)

DIRECTION_OUTBOUND = "Outbound"
DIRECTION_INBOUND = "Inbound"

ENVIRONMENTS = ["Sandbox", "Production"]

# Transient failures are retried with exponential backoff: 1, 2, 4, 8, 16 minutes ...
DEFAULT_RETRY_LIMIT = 5
BACKOFF_MINUTES = 1

# Supplies the e-invoicing system leaves out (MoF Guidelines section 3): such an invoice is not sent.
EXCLUSION_REASONS = ["Exempt Financial Service", "Airline E-Ticket", "Sovereign Activity"]
EXCLUSION_SELECT_OPTIONS = "\n" + "\n".join(EXCLUSION_REASONS)

# E-invoices are kept for five years (MoF Guidelines section 5.4); the log may not be deleted before.
RETENTION_YEARS = 5
# Records of real estate are kept for seven years.
REAL_ESTATE_RETENTION_YEARS = 7
