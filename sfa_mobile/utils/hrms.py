"""Integrasi native HRMS: Shift, Employee Checkin, dan Expense Claim lapangan."""
import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate

FIELD_SHIFT_NAME = "SFA Field"
FIELD_EXPENSE_TYPE = "Biaya Lapangan"
FIELD_SHIFT_TIMES = {
	"start_time": "00:00:00",
	"end_time": "23:58:00",
}


def active_users_for_roles(roles, exclude=None):
	roles = [role for role in (roles or []) if role and frappe.db.exists("Role", role)]
	if not roles:
		return []
	rows = frappe.get_all(
		"Has Role",
		filters={"role": ["in", roles], "parenttype": "User"},
		fields=["parent", "role"],
		limit=500,
	)
	user_roles = {}
	for row in rows:
		if not row.parent or row.parent in ("Guest", "Administrator"):
			continue
		user_roles.setdefault(row.parent, set()).add(row.role)
	priority = {role: index for index, role in enumerate(roles)}
	result = []
	for user, assigned in user_roles.items():
		if exclude and user == exclude:
			continue
		info = frappe.db.get_value(
			"User", user, ["enabled", "user_type"], as_dict=True
		)
		if not info or not info.enabled or info.user_type != "System User":
			continue
		best = min(priority.get(role, 999) for role in assigned)
		result.append((best, user))
	result.sort(key=lambda item: (item[0], item[1]))
	return [user for _, user in result]


def ensure_field_shift():
	if not frappe.db.exists("DocType", "Shift Type"):
		return None
	if frappe.db.exists("Shift Type", FIELD_SHIFT_NAME):
		doc = frappe.get_doc("Shift Type", FIELD_SHIFT_NAME)
	else:
		doc = frappe.new_doc("Shift Type")
		doc.name = FIELD_SHIFT_NAME
	desired = {
		"start_time": FIELD_SHIFT_TIMES["start_time"],
		"end_time": FIELD_SHIFT_TIMES["end_time"],
		"determine_check_in_and_check_out": "Strictly based on Log Type in Employee Checkin",
		"enable_auto_attendance": 0,
		"allow_check_out_after_shift_end_time": 0,
		"begin_check_in_before_shift_start_time": 0,
		"absent_buffer_days": 1,
		"auto_update_last_sync": 0,
	}
	changed = doc.is_new()
	for field, value in desired.items():
		if doc.get(field) != value:
			doc.set(field, value)
			changed = True
	if changed:
		doc.save(ignore_permissions=True)
	return doc.name


def _active_shift_assignment(employee, on_date):
	rows = frappe.db.sql(
		"""
		select name
		from `tabShift Assignment`
		where employee = %s
		  and docstatus = 1
		  and status = 'Active'
		  and start_date <= %s
		  and (end_date is null or end_date >= %s)
		order by start_date desc
		limit 1
		""",
		(employee, on_date, on_date),
	)
	return rows[0][0] if rows else None


def default_attendance_shift_location():
	if not frappe.db.exists("DocType", "Shift Location"):
		return None
	settings = frappe.get_cached_doc("SFA Settings")
	location = settings.get("attendance_default_shift_location")
	if location and frappe.db.exists("Shift Location", location):
		return location
	return None


def resolve_attendance_shift_location(employee, at_time=None):
	"""Ambil Shift Location dari Shift Assignment HRMS, fallback ke setting SFA."""
	if not employee or not frappe.db.exists("DocType", "Shift Location"):
		return None
	employee_meta = frappe.get_meta("Employee")
	if employee_meta.has_field("custom_sfa_allow_outside_radius"):
		if cint(frappe.db.get_value("Employee", employee, "custom_sfa_allow_outside_radius")):
			return {"exempt": True}
	location_name = None
	if frappe.db.exists("DocType", "Shift Assignment"):
		on_date = getdate(at_time or nowdate())
		rows = frappe.db.sql(
			"""
			select shift_location
			from `tabShift Assignment`
			where employee = %s
			  and docstatus = 1
			  and status = 'Active'
			  and start_date <= %s
			  and (end_date is null or end_date >= %s)
			order by (shift_location is not null and shift_location != '') desc,
			         start_date desc, creation desc
			limit 1
			""",
			(employee, on_date, on_date),
			as_dict=True,
		)
		if rows:
			location_name = rows[0].get("shift_location")
	if not location_name:
		location_name = default_attendance_shift_location()
	if not location_name or not frappe.db.exists("Shift Location", location_name):
		return None
	loc = frappe.db.get_value(
		"Shift Location",
		location_name,
		["name", "checkin_radius", "latitude", "longitude"],
		as_dict=True,
	)
	return dict(loc) if loc else None


def ensure_shift_assignment(employee, company=None, start_date=None):
	"""Buat Shift Assignment aktif yang sudah submit agar fetch_shift HRMS mengenali shift."""
	if not (
		employee
		and frappe.db.exists("DocType", "Shift Assignment")
		and frappe.db.exists("DocType", "Shift Type")
	):
		return None
	if not frappe.db.exists("Employee", employee):
		return None
	on_date = getdate(start_date or nowdate())
	existing = _active_shift_assignment(employee, on_date)
	if existing:
		return existing
	shift_type = ensure_field_shift()
	if not shift_type:
		return None
	employee_company = company or frappe.db.get_value("Employee", employee, "company")
	if not employee_company or not frappe.db.exists("Company", employee_company):
		return None
	savepoint = "sfa_ensure_shift_assignment"
	frappe.db.savepoint(savepoint)
	try:
		assignment = {
			"doctype": "Shift Assignment",
			"employee": employee,
			"shift_type": shift_type,
			"company": employee_company,
			"start_date": on_date,
			"status": "Active",
		}
		default_location = default_attendance_shift_location()
		if default_location and frappe.get_meta("Shift Assignment").has_field("shift_location"):
			assignment["shift_location"] = default_location
		doc = frappe.get_doc(assignment)
		doc.insert(ignore_permissions=True)
		doc.submit()
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		return None
	else:
		frappe.db.release_savepoint(savepoint)
	return doc.name


def _default_expense_account(company):
	default_account = frappe.db.get_value("Company", company, "default_expense_account")
	if default_account:
		info = frappe.db.get_value(
			"Account", default_account, ["is_group", "root_type", "company"], as_dict=True
		)
		if (
			info
			and not cint(info.is_group)
			and info.root_type == "Expense"
			and info.company == company
		):
			return default_account
	rows = frappe.get_all(
		"Account",
		filters={
			"company": company,
			"root_type": "Expense",
			"is_group": 0,
			"disabled": 0,
		},
		fields=["name"],
		order_by="name asc",
		limit=1,
	)
	return rows[0].name if rows else None


def ensure_expense_claim_types():
	if not (
		frappe.db.exists("DocType", "Expense Claim Type")
		and frappe.db.exists("DocType", "Expense Claim Account")
	):
		return None
	company_accounts = []
	for company in frappe.get_all("Company", pluck="name", limit=50):
		account = _default_expense_account(company)
		if account:
			company_accounts.append((company, account))
	if not company_accounts:
		return None
	if frappe.db.exists("Expense Claim Type", FIELD_EXPENSE_TYPE):
		doc = frappe.get_doc("Expense Claim Type", FIELD_EXPENSE_TYPE)
	else:
		doc = frappe.get_doc(
			{
				"doctype": "Expense Claim Type",
				"expense_type": FIELD_EXPENSE_TYPE,
				"description": "Biaya operasional lapangan SFA (transportasi, konsumsi, akomodasi).",
			}
		)
	existing = {row.company: row for row in doc.get("accounts") or []}
	changed = doc.is_new()
	for company, account in company_accounts:
		row = existing.get(company)
		if row:
			if row.default_account != account:
				row.default_account = account
				changed = True
		else:
			doc.append("accounts", {"company": company, "default_account": account})
			changed = True
	if not doc.get("description"):
		doc.description = (
			"Biaya operasional lapangan SFA (transportasi, konsumsi, akomodasi)."
		)
		changed = True
	if changed:
		doc.save(ignore_permissions=True)
	return doc.name


def resolve_expense_approver(employee, user=None):
	user = user or frappe.session.user
	approver = None
	if frappe.get_meta("Employee").has_field("expense_approver"):
		approver = frappe.db.get_value("Employee", employee, "expense_approver")
	if approver and approver != user and frappe.db.get_value("User", approver, "enabled"):
		return approver
	candidates = active_users_for_roles(["Sales Manager"], exclude=user)
	if candidates:
		return candidates[0]
	candidates = active_users_for_roles(
		["Expense Approver", "HR Manager", "System Manager"], exclude=user
	)
	return candidates[0] if candidates else None


def ensure_hrms_setup():
	return {
		"shift_type": ensure_field_shift(),
		"expense_claim_type": ensure_expense_claim_types(),
	}
