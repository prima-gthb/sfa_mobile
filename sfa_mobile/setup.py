import frappe

ROLE_CANVASSER = "Canvasser"
OAUTH_CLIENT_ID = "sfa-mobile"
OAUTH_REDIRECT_URI = "sfa-mobile://oauth/callback"
OAUTH_ALLOWED_ROLES = ["Sales User", "Canvasser", "Sales Manager", "Accounts User", "Stock User"]

SETTINGS_DEFAULTS = {
	"enabled": 1,
	"currency": "IDR",
	"map_provider": "OSM",
	"osm_min_zoom": 3,
	"osm_max_zoom": 19,
	"geocoding_provider": "Server",
	"places_provider": "None",
	"route_optimization_provider": "None",
	"max_checkin_distance_meters": 100,
	"min_gps_accuracy_meters": 30,
	"mock_location_action": "Block",
	"require_photo": 1,
	"require_reason_no_order": 1,
	"allow_checkin_outside_radius": 1,
	"outlet_duplicate_radius_meters": 50,
	"outlet_name_similarity_percent": 85,
	"device_time_skew_minutes": 10,
	"late_sync_minutes": 30,
	"location_tracking_enabled": 1,
	"location_update_interval_seconds": 60,
	"location_distance_filter_meters": 25,
	"location_batch_size": 50,
	"location_retention_days": 30,
	"require_location_consent": 1,
	"attendance_radius_action": "Block",
	"attendance_default_shift_location": "",
	"credit_limit_action": "Warn",
	"overdue_invoice_action": "Warn",
	"canvass_cash_exempt_from_credit": 0,
	"split_invoice_window_hours": 24,
	"split_invoice_threshold_amount": 0,
	"stock_count_interval_days": 30,
	"stock_warning": 1,
	"sync_page_size": 200,
	"max_sync_retries": 5,
	"offline_stock_max_age_hours": 24,
	"min_app_version": "1.1.2",
	"visit_no_order_reasons": (
		"Toko Tutup\nPemilik Tidak Ada\nStok Masih Ada\nTidak Ada Dana\nHarga Tidak Cocok\nLainnya"
	),
}

# (doctype, role, if_owner, permission flags) applied via Custom DocPerm (Document API).
PERMISSION_CHANGES = [
	("Customer", "Sales User", 0, {"read": 1, "write": 0, "create": 0, "delete": 0, "submit": 0, "cancel": 0, "amend": 0}),
	("Customer", "Sales Manager", 0, {"read": 1, "write": 1, "create": 1}),
	("Item", "Sales Manager", 0, {"read": 1, "write": 0, "create": 0}),
	("Address", "Sales User", 0, {"read": 1, "write": 0, "create": 0}),
	("Address", "Sales Manager", 0, {"read": 1, "write": 1, "create": 1}),
	("Contact", "Sales User", 0, {"read": 1, "write": 0, "create": 0}),
	("Sales Order", "Sales User", 0, {"read": 1, "write": 1, "create": 1, "delete": 0, "submit": 0, "cancel": 0, "amend": 0}),
	("Sales Invoice", "Sales User", 0, {"read": 1, "write": 0, "create": 0, "submit": 0, "delete": 0, "cancel": 0, "amend": 0}),
	("Sales Invoice", "Canvasser", 0, {"read": 1, "write": 1, "create": 1, "submit": 1, "delete": 0, "cancel": 0, "amend": 0}),
	("Sales Invoice", "Stock User", 0, {"read": 1, "write": 1, "submit": 1}),
	("Sales Invoice", "Stock Manager", 0, {"read": 1, "write": 1, "submit": 1}),
	("Sales Invoice", "Sales Manager", 0, {"read": 1, "write": 1}),
	("Account", "Sales Manager", 0, {"read": 1}),
	("Account", "Stock User", 0, {"read": 1}),
	("Account", "Stock Manager", 0, {"read": 1}),
	("Payment Entry", "Sales User", 1, {"read": 1, "write": 1, "create": 1, "submit": 0, "delete": 0, "cancel": 0, "amend": 0}),
	("Payment Entry", "Canvasser", 0, {"read": 1, "write": 1, "create": 1, "submit": 0, "delete": 0, "cancel": 0, "amend": 0}),
	("Payment Entry", "Sales Manager", 0, {"read": 1}),
	("Stock Reconciliation", "Stock User", 0, {"read": 1, "write": 1, "create": 1, "submit": 0}),
	("Stock Reconciliation", "Stock Manager", 0, {"read": 1, "write": 1, "create": 1, "submit": 1}),
	("Employee Checkin", "Sales User", 1, {"read": 1, "create": 1, "write": 0, "delete": 0}),
	("Employee Checkin", "Canvasser", 1, {"read": 1, "create": 1, "write": 0, "delete": 0}),
	("Employee Checkin", "Sales Manager", 0, {"read": 1}),
	("Employee Checkin", "Employee", 0, {"write": 0, "delete": 0}),
	("Expense Claim", "Sales Manager", 0, {"read": 1, "write": 1, "submit": 1}),
]


def after_install():
	ensure_settings()
	from sfa_mobile.utils.native_fields import ensure_native_records

	ensure_native_records()
	_apply_stage6_setup()


def after_sync():
	apply_setup()


def after_migrate():
	apply_setup()


def apply_setup():
	ensure_settings()
	ensure_role()
	apply_role_permissions()
	ensure_oauth_client()
	ensure_sales_order_workflow()
	ensure_credit_controller()
	ensure_sales_invoice_workflow()
	ensure_stock_reconciliation_workflow()
	from sfa_mobile.utils.native_fields import ensure_native_records

	ensure_native_records()
	_apply_stage6_setup()


def _apply_stage6_setup():
	from sfa_mobile.utils.hrms import ensure_hrms_setup
	from sfa_mobile.utils.monitoring_setup import (
		ensure_insights_monitoring,
		ensure_monitoring_assignment_rules,
		ensure_monitoring_notifications,
	)

	ensure_monitoring_notifications()
	ensure_monitoring_assignment_rules()
	ensure_hrms_setup()
	ensure_insights_monitoring()


WORKFLOW_NAME = "SFA Sales Order Approval"
WORKFLOW_STATES = [
	{"state": "Draf", "doc_status": "0", "allow_edit": "Sales User"},
	{"state": "Menunggu Persetujuan", "doc_status": "0", "allow_edit": "Sales Manager"},
	{"state": "Menunggu Persetujuan Eskalasi", "doc_status": "0", "allow_edit": "Sales Manager"},
	{"state": "Disetujui", "doc_status": "1", "allow_edit": "Sales Manager"},
	{"state": "Ditolak", "doc_status": "0", "allow_edit": "Sales User"},
]
WORKFLOW_ACTIONS = ["Ajukan", "Setujui", "Tolak", "Perbaiki"]
# (state, action, next_state, allowed role, allow_self_approval, condition)
WORKFLOW_TRANSITIONS = [
	(
		"Draf",
		"Ajukan",
		"Menunggu Persetujuan",
		"Sales User",
		1,
		'not doc.get("custom_sfa_requires_escalation")',
	),
	(
		"Draf",
		"Ajukan",
		"Menunggu Persetujuan",
		"Canvasser",
		1,
		'not doc.get("custom_sfa_requires_escalation")',
	),
	(
		"Draf",
		"Ajukan",
		"Menunggu Persetujuan Eskalasi",
		"Sales User",
		1,
		'doc.get("custom_sfa_requires_escalation")',
	),
	(
		"Draf",
		"Ajukan",
		"Menunggu Persetujuan Eskalasi",
		"Canvasser",
		1,
		'doc.get("custom_sfa_requires_escalation")',
	),
	("Menunggu Persetujuan", "Setujui", "Disetujui", "Sales Manager", 0, None),
	("Menunggu Persetujuan", "Tolak", "Ditolak", "Sales Manager", 0, None),
	(
		"Menunggu Persetujuan Eskalasi",
		"Setujui",
		"Disetujui",
		"Sales Manager",
		0,
		None,
	),
	(
		"Menunggu Persetujuan Eskalasi",
		"Tolak",
		"Ditolak",
		"Sales Manager",
		0,
		None,
	),
	("Ditolak", "Perbaiki", "Draf", "Sales User", 1, None),
	("Ditolak", "Perbaiki", "Draf", "Canvasser", 1, None),
]

SALES_INVOICE_WORKFLOW_NAME = "SFA Sales Invoice Return Approval"
SALES_INVOICE_WORKFLOW_STATES = [
	{"state": "Draf", "doc_status": "0", "allow_edit": "Canvasser"},
	{"state": "Menunggu Supervisor", "doc_status": "0", "allow_edit": "Sales Manager"},
	{"state": "Disetujui Supervisor", "doc_status": "0", "allow_edit": "Sales Manager"},
	{"state": "Ditolak", "doc_status": "0", "allow_edit": "Canvasser"},
	{"state": "Selesai", "doc_status": "1", "allow_edit": "Accounts User"},
	{"state": "Diterima Gudang", "doc_status": "1", "allow_edit": "Stock User"},
]
SALES_INVOICE_WORKFLOW_ACTIONS = [
	"Ajukan Retur",
	"Setujui Retur",
	"Tolak Retur",
	"Terima Barang",
	"Perbaiki Retur",
]
SALES_INVOICE_WORKFLOW_TRANSITIONS = [
	("Draf", "Ajukan Retur", "Menunggu Supervisor", "Canvasser", 1, None),
	(
		"Menunggu Supervisor",
		"Setujui Retur",
		"Disetujui Supervisor",
		"Sales Manager",
		0,
		None,
	),
	("Menunggu Supervisor", "Tolak Retur", "Ditolak", "Sales Manager", 0, None),
	(
		"Disetujui Supervisor",
		"Terima Barang",
		"Diterima Gudang",
		"Stock User",
		0,
		None,
	),
	(
		"Disetujui Supervisor",
		"Terima Barang",
		"Diterima Gudang",
		"Stock Manager",
		0,
		None,
	),
	(
		"Disetujui Supervisor",
		"Terima Barang",
		"Diterima Gudang",
		"System Manager",
		0,
		None,
	),
	("Ditolak", "Perbaiki Retur", "Draf", "Canvasser", 1, None),
]

STOCK_RECONCILIATION_WORKFLOW_NAME = "SFA Stock Reconciliation Approval"
STOCK_RECONCILIATION_WORKFLOW_STATES = [
	{"state": "Draft Hitung", "doc_status": "0", "allow_edit": "Stock User"},
	{
		"state": "Menunggu Persetujuan",
		"doc_status": "0",
		"allow_edit": "Stock Manager",
	},
	{"state": "Disetujui", "doc_status": "1", "allow_edit": "Stock Manager"},
	{"state": "Ditolak", "doc_status": "0", "allow_edit": "Stock User"},
]
STOCK_RECONCILIATION_WORKFLOW_ACTIONS = [
	"Ajukan Hitung",
	"Setujui Hitung",
	"Tolak Hitung",
	"Perbaiki Hitung",
]
STOCK_RECONCILIATION_WORKFLOW_TRANSITIONS = [
	(
		"Draft Hitung",
		"Ajukan Hitung",
		"Menunggu Persetujuan",
		"Stock User",
		1,
		None,
	),
	(
		"Menunggu Persetujuan",
		"Setujui Hitung",
		"Disetujui",
		"Stock Manager",
		0,
		None,
	),
	(
		"Menunggu Persetujuan",
		"Tolak Hitung",
		"Ditolak",
		"Stock Manager",
		0,
		None,
	),
	("Ditolak", "Perbaiki Hitung", "Draft Hitung", "Stock User", 1, None),
]


def _ensure_workflow(
	workflow_name,
	doctype,
	states,
	actions,
	transitions,
	workflow_state_field="workflow_state",
):
	if not frappe.db.exists("DocType", "Workflow"):
		return None
	for state in states:
		if not frappe.db.exists("Workflow State", state["state"]):
			frappe.get_doc(
				{
					"doctype": "Workflow State",
					"workflow_state_name": state["state"],
				}
			).insert()
	for action in actions:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc(
				{
					"doctype": "Workflow Action Master",
					"workflow_action_name": action,
				}
			).insert()

	name = frappe.db.get_value(
		"Workflow", {"workflow_name": workflow_name, "document_type": doctype}, "name"
	)
	if not name:
		active_name = frappe.db.get_value(
			"Workflow", {"document_type": doctype, "is_active": 1}, "name"
		)
		if active_name and active_name != workflow_name:
			other = frappe.get_doc("Workflow", active_name)
			if other.workflow_name != workflow_name:
				other.is_active = 0
				other.save()
	doc = frappe.get_doc("Workflow", name) if name else frappe.new_doc("Workflow")
	desired = {
		"workflow_name": workflow_name,
		"document_type": doctype,
		"workflow_state_field": workflow_state_field,
		"is_active": 1,
		"send_email_alert": 0,
		"enable_action_confirmation": 0,
	}
	changed = False
	for field, value in desired.items():
		if doc.get(field) != value:
			doc.set(field, value)
			changed = True
	current_states = [
		{
			"state": row.state,
			"doc_status": row.doc_status,
			"allow_edit": row.allow_edit,
		}
		for row in doc.get("states") or []
	]
	if current_states != states:
		doc.set("states", [])
		for state in states:
			doc.append("states", state)
		changed = True
	current_transitions = [
		(
			row.state,
			row.action,
			row.next_state,
			row.allowed,
			int(row.allow_self_approval or 0),
			(row.condition or "").strip(),
		)
		for row in doc.get("transitions") or []
	]
	desired_transitions = [
		(
			state,
			action,
			next_state,
			allowed,
			int(allow_self),
			(condition or "").strip(),
		)
		for state, action, next_state, allowed, allow_self, condition in transitions
	]
	if current_transitions != desired_transitions:
		doc.set("transitions", [])
		for state, action, next_state, allowed, allow_self, condition in transitions:
			row = {
				"state": state,
				"action": action,
				"next_state": next_state,
				"allowed": allowed,
				"allow_self_approval": allow_self,
			}
			if condition:
				row["condition"] = condition
			doc.append("transitions", row)
		changed = True
	if changed or doc.is_new():
		doc.save()
	return doc


def ensure_sales_order_workflow():
	return _ensure_workflow(
		WORKFLOW_NAME,
		"Sales Order",
		WORKFLOW_STATES,
		WORKFLOW_ACTIONS,
		WORKFLOW_TRANSITIONS,
	)


def ensure_sales_invoice_workflow():
	return _ensure_workflow(
		SALES_INVOICE_WORKFLOW_NAME,
		"Sales Invoice",
		SALES_INVOICE_WORKFLOW_STATES,
		SALES_INVOICE_WORKFLOW_ACTIONS,
		SALES_INVOICE_WORKFLOW_TRANSITIONS,
	)


def ensure_stock_reconciliation_workflow():
	return _ensure_workflow(
		STOCK_RECONCILIATION_WORKFLOW_NAME,
		"Stock Reconciliation",
		STOCK_RECONCILIATION_WORKFLOW_STATES,
		STOCK_RECONCILIATION_WORKFLOW_ACTIONS,
		STOCK_RECONCILIATION_WORKFLOW_TRANSITIONS,
	)


def ensure_settings():
	if not frappe.db.exists("DocType", "SFA Settings"):
		return
	doc = frappe.get_single("SFA Settings")
	changed = False
	for field, value in SETTINGS_DEFAULTS.items():
		if doc.get(field) in (None, ""):
			doc.set(field, value)
			changed = True
		elif field == "min_app_version" and doc.get(field) == "1.0.0":
			doc.set(field, value)
			changed = True
	if changed:
		doc.save()


def ensure_credit_controller():
	"""Izinkan Sales Manager meloloskan order yang sudah dieskalasi via Workflow (override native ERPNext)."""
	if not frappe.db.exists("DocType", "Accounts Settings") or not frappe.db.exists(
		"Role", "Sales Manager"
	):
		return None
	doc = frappe.get_single("Accounts Settings")
	if doc.get("credit_controller") != "Sales Manager":
		doc.credit_controller = "Sales Manager"
		doc.save()
	return doc


def ensure_oauth_client():
	"""Ensure the public PKCE OAuth client for the Flutter app exists (Document API only)."""
	client_id = OAUTH_CLIENT_ID
	desired_roles = [role for role in OAUTH_ALLOWED_ROLES if frappe.db.exists("Role", role)]
	desired = {
		"app_name": "SFA Mobile",
		"grant_type": "Authorization Code",
		"response_type": "Code",
		"token_endpoint_auth_method": "None",
		"skip_authorization": 1,
		"default_redirect_uri": OAUTH_REDIRECT_URI,
		"redirect_uris": OAUTH_REDIRECT_URI,
		"scopes": "all",
	}
	name = frappe.db.get_value("OAuth Client", {"client_id": client_id}, "name")
	if name:
		doc = frappe.get_doc("OAuth Client", name)
	else:
		doc = frappe.new_doc("OAuth Client")
		doc.update(desired)
		doc.allowed_roles = []
		for role in desired_roles:
			doc.append("allowed_roles", {"role": role})
		doc.insert()
		if doc.name != client_id:
			renamed = frappe.rename_doc(
				"OAuth Client", doc.name, client_id, force=True, rebuild_search=False
			)
			doc = frappe.get_doc("OAuth Client", renamed)
	changed = False
	for field, value in desired.items():
		if doc.get(field) != value:
			doc.set(field, value)
			changed = True
	current_roles = [row.role for row in doc.allowed_roles]
	if set(current_roles) != set(desired_roles):
		doc.allowed_roles = []
		for role in desired_roles:
			doc.append("allowed_roles", {"role": role})
		changed = True
	if doc.client_id != doc.name:
		doc.client_id = doc.name
		changed = True
	if changed:
		doc.save()
	return doc


def ensure_role():
	if not frappe.db.exists("Role", ROLE_CANVASSER):
		frappe.get_doc(
			{
				"doctype": "Role",
				"role_name": ROLE_CANVASSER,
				"desk_access": 1,
			}
		).insert()


def apply_role_permissions():
	for doctype, role, if_owner, flags in PERMISSION_CHANGES:
		_set_custom_perm(doctype, role, if_owner=if_owner, flags=flags)
	_set_custom_perm(
		"Expense Claim",
		"Sales Manager",
		if_owner=0,
		flags={"read": 1, "write": 1},
		permlevel=1,
	)
	frappe.clear_cache()


def _set_custom_perm(doctype, role, if_owner=0, flags=None, permlevel=0):
	flags = flags or {}
	if not frappe.db.exists("DocType", doctype) or not frappe.db.exists("Role", role):
		return
	if not frappe.db.exists("Custom DocPerm", {"parent": doctype}):
		frappe.permissions.setup_custom_perms(doctype)
	name = frappe.db.get_value(
		"Custom DocPerm",
		{"parent": doctype, "role": role, "permlevel": permlevel, "if_owner": if_owner},
		"name",
	)
	if name:
		doc = frappe.get_doc("Custom DocPerm", name)
		changed = False
		for key, value in flags.items():
			if doc.get(key) != value:
				doc.set(key, value)
				changed = True
		if changed:
			doc.save()
		return
	doc = frappe.new_doc("Custom DocPerm")
	doc.update(
		{
			"parent": doctype,
			"parenttype": "DocType",
			"parentfield": "permissions",
			"role": role,
			"permlevel": permlevel,
			"if_owner": if_owner,
		}
	)
	for key in ("read", "write", "create", "delete", "submit", "cancel", "amend"):
		doc.set(key, flags.get(key, 0))
	doc.insert()
