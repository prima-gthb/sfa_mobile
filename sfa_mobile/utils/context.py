from contextlib import contextmanager

import frappe
from frappe import _

SFA_FIELD_ROLES = {"Sales User", "Canvasser"}
SFA_ALL_ROLES = {"Sales User", "Canvasser", "Sales Manager", "Accounts User", "Stock User"}


def existing_fields(doctype, fields):
	"""Filter fields to those present on the DocType/table (e.g. optional workflow_state)."""
	columns = set(frappe.db.get_table_columns(doctype) or [])
	meta = frappe.get_meta(doctype)
	return [field for field in fields if field in columns or meta.has_field(field)]


def get_employee_for_user(user=None):
	user = user or frappe.session.user
	if not user or user in ("Guest",):
		return None
	fields = ["name", "employee_name", "company", "user_id", "custom_sfa_user"]
	employee = frappe.db.get_value(
		"Employee",
		{"custom_sfa_user": user, "status": "Active"},
		fields,
		as_dict=True,
	)
	if not employee:
		employee = frappe.db.get_value(
			"Employee",
			{"user_id": user, "status": "Active"},
			fields,
			as_dict=True,
		)
	return employee


def get_sales_person_for_employee(employee):
	if not employee:
		return None
	return frappe.db.get_value(
		"Sales Person",
		{"employee": employee, "enabled": 1, "is_group": 0},
		"name",
	)


def get_sales_person_for_user(user=None):
	employee = get_employee_for_user(user)
	if not employee:
		return None
	return get_sales_person_for_employee(employee.name)


def user_permission_docs(doctype, user=None):
	"""Return allowed docs for a doctype from User Permission. None means unrestricted (Administrator)."""
	user = user or frappe.session.user
	if user == "Administrator":
		return None
	permissions = frappe.permissions.get_user_permissions(user)
	return [entry.get("doc") for entry in permissions.get(doctype, []) if entry.get("doc")]


def require_user_permissions(doctype, user=None):
	docs = user_permission_docs(doctype, user)
	if docs is None:
		return None
	if not docs:
		frappe.throw(
			_("User Permission {0} belum diatur untuk akun ini.").format(doctype),
			frappe.PermissionError,
		)
	return docs


def get_user_context(require_employee=False, require_sales_person=False):
	user = frappe.session.user
	roles = frappe.get_roles(user)
	employee = get_employee_for_user(user)
	sales_person = get_sales_person_for_employee(employee.name) if employee else None
	if require_employee and not employee:
		frappe.throw(_("Akun Anda belum terhubung ke data Employee."), frappe.PermissionError)
	if require_sales_person and not sales_person:
		frappe.throw(_("Akun Anda belum dipetakan ke Sales Person."), frappe.PermissionError)
	return {
		"user": user,
		"roles": roles,
		"employee": employee,
		"sales_person": sales_person,
		"company": employee.company if employee else None,
		"territories": user_permission_docs("Territory", user),
		"warehouses": user_permission_docs("Warehouse", user),
		"companies": user_permission_docs("Company", user),
		"allowed_sales_persons": user_permission_docs("Sales Person", user),
	}


@contextmanager
def sfa_server_action(scope, action):
    """Penanda internal agar mutasi hanya diterima dari endpoint server, bukan REST langsung."""
    flag = f"sfa_{scope}_action"
    previous = getattr(frappe.flags, flag, None)
    setattr(frappe.flags, flag, action)
    try:
        yield
    finally:
        setattr(frappe.flags, flag, previous)


def require_roles(roles):
	"""frappe.only_for except Administrator is always allowed."""
	user = frappe.session.user
	if user == "Administrator":
		return
	user_roles = set(frappe.get_roles(user))
	if not user_roles & set(roles):
		frappe.throw(_("Anda tidak memiliki izin untuk aksi ini."), frappe.PermissionError)


def check_customer_scope(customer, user=None):
	"""Customer must exist and be inside the user's Territory scope (default deny for field roles)."""
	user = user or frappe.session.user
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer tidak ditemukan."), frappe.DoesNotExistError)
	territories = require_user_permissions("Territory", user)
	if territories is not None:
		territory = frappe.db.get_value("Customer", customer, "territory")
		if territory not in territories:
			frappe.throw(_("Outlet berada di luar wilayah Anda."), frappe.PermissionError)
	doc = frappe.get_doc("Customer", customer)
	doc.check_permission("read")
	return doc


def assert_sales_person_allowed(sales_person, user=None):
	"""For managers: sales_person must be inside the allowed Sales Person subtree."""
	user = user or frappe.session.user
	if user == "Administrator":
		return
	allowed = require_user_permissions("Sales Person", user)
	if sales_person not in allowed:
		frappe.throw(_("Sales Person berada di luar tim Anda."), frappe.PermissionError)
