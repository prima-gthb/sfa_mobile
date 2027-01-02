app_name = "sfa_mobile"
app_title = "SFA Mobile"
app_publisher = "Prima Mahartanto"
app_description = "Sales Force Automation mobile app for distributors"
app_email = "pmahartanto@gmail.com"
app_license = "mit"

required_apps = ["erpnext", "hrms"]

# Apps screen
# -----------
add_to_apps_screen = [
	{
		"name": app_name,
		"logo": "/assets/sfa_mobile/images/sfa-mobile-logo.svg",
		"title": app_title,
		"route": "/desk/sfa-mobile",
		"sequence_id": 3,
	}
]

# Setup hooks
# -----------
after_install = "sfa_mobile.setup.after_install"
after_migrate = "sfa_mobile.setup.after_migrate"
after_sync = "sfa_mobile.setup.after_sync"

# Fixtures
# --------
fixtures = [
	{"dt": "Custom Field", "filters": [["module", "=", "SFA Mobile"]]},
	{"dt": "Property Setter", "filters": [["module", "=", "SFA Mobile"]]},
	{"dt": "Role", "filters": [["name", "=", "Canvasser"]]},
]

# Auth hooks
# ----------
auth_hooks = [
	"sfa_mobile.utils.security.validate_sfa_mobile_request",
]

# Permission hooks
# ----------------
permission_query_conditions = {
	"Customer": "sfa_mobile.utils.sales_team.sales_team_permission_query",
	"Sales Order": "sfa_mobile.utils.sales_team.sales_team_permission_query",
	"Sales Invoice": "sfa_mobile.utils.sales_team.sales_team_permission_query",
}

has_permission = {
	"Customer": "sfa_mobile.utils.sales_team.sales_team_has_permission",
	"Sales Order": "sfa_mobile.utils.sales_team.sales_team_has_permission",
	"Sales Invoice": "sfa_mobile.utils.sales_team.sales_team_has_permission",
}

# Document Events
# ---------------
has_permission = {
	"Expense Claim": "sfa_mobile.events.expense_claim_has_permission",
}

doc_events = {
	"Employee Checkin": {
		"before_insert": "sfa_mobile.events.employee_checkin_before_insert",
	},
	"Expense Claim": {
		"validate": "sfa_mobile.events.expense_claim_validate",
	},
	"Sales Order": {
		"validate": "sfa_mobile.events.sales_order_validate",
		"before_submit": "sfa_mobile.events.sales_order_before_submit",
	},
	"Sales Invoice": {
		"before_validate": "sfa_mobile.events.sales_invoice_before_validate",
		"validate": "sfa_mobile.events.sales_invoice_validate",
		"before_submit": "sfa_mobile.events.sales_invoice_before_submit",
	},
	"Payment Entry": {
		"validate": "sfa_mobile.events.payment_entry_validate",
		"before_submit": "sfa_mobile.events.payment_entry_before_submit",
	},
	"Stock Entry": {
		"validate": "sfa_mobile.events.stock_entry_validate",
	},
	"Stock Reconciliation": {
		"validate": "sfa_mobile.events.stock_reconciliation_validate",
		"before_submit": "sfa_mobile.events.stock_reconciliation_before_submit",
	},
}

# Scheduled Tasks
# ---------------
scheduler_events = {
	"daily": [
		"sfa_mobile.tasks.purge_location_logs",
		"sfa_mobile.tasks.ensure_periodic_stock_count_reminders",
	],
}
