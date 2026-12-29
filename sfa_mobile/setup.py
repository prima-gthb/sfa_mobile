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
	"location_tracking_enabled": 1,
	"location_update_interval_seconds": 60,
	"location_distance_filter_meters": 25,
	"location_batch_size": 50,
	"location_retention_days": 30,
	"require_location_consent": 1,
	"credit_limit_action": "Warn",
	"stock_warning": 1,
	"sync_page_size": 200,
	"max_sync_retries": 5,
	"offline_stock_max_age_hours": 24,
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
	("Sales Invoice", "Sales Manager", 0, {"read": 1}),
	("Payment Entry", "Sales User", 1, {"read": 1, "write": 1, "create": 1, "submit": 0, "delete": 0, "cancel": 0, "amend": 0}),
	("Payment Entry", "Canvasser", 0, {"read": 1, "write": 1, "create": 1, "submit": 0, "delete": 0, "cancel": 0, "amend": 0}),
	("Payment Entry", "Sales Manager", 0, {"read": 1}),
	("Employee Checkin", "Sales User", 1, {"read": 1, "create": 1, "write": 0, "delete": 0}),
	("Employee Checkin", "Canvasser", 1, {"read": 1, "create": 1, "write": 0, "delete": 0}),
	("Employee Checkin", "Sales Manager", 0, {"read": 1}),
]


def after_install():
	ensure_settings()


def after_sync():
	apply_setup()


def after_migrate():
	apply_setup()


def apply_setup():
	ensure_settings()
	ensure_role()
	apply_role_permissions()
	ensure_oauth_client()


def ensure_settings():
	if not frappe.db.exists("DocType", "SFA Settings"):
		return
	doc = frappe.get_single("SFA Settings")
	changed = False
	for field, value in SETTINGS_DEFAULTS.items():
		if doc.get(field) in (None, ""):
			doc.set(field, value)
			changed = True
	if changed:
		doc.save()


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
