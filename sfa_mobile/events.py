import frappe
from frappe import _

SFA_ROLES = {"Sales User", "Canvasser"}
HR_ROLES = {"HR User", "HR Manager", "System Manager"}


def employee_checkin_before_insert(doc, method=None):
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or roles & HR_ROLES:
		return
	if not roles & SFA_ROLES:
		return

	from sfa_mobile.utils.context import get_employee_for_user, get_sales_person_for_employee

	employee = get_employee_for_user(user)
	if not employee:
		frappe.throw(_("Akun Anda belum terhubung ke data Employee."), frappe.PermissionError)
	if not doc.employee:
		doc.employee = employee.name
	elif doc.employee != employee.name:
		frappe.throw(_("Anda hanya dapat mencatat absensi untuk diri sendiri."), frappe.PermissionError)
	if doc.log_type not in ("IN", "OUT"):
		frappe.throw(_("log_type harus IN atau OUT."), frappe.ValidationError)

	if not doc.time:
		doc.time = frappe.utils.now_datetime()
	doc.custom_sfa_sales_person = get_sales_person_for_employee(employee.name)

	settings = frappe.get_cached_doc("SFA Settings")
	if getattr(doc, "custom_sfa_is_mock_location", 0) and settings.mock_location_action == "Block":
		frappe.throw(_("Mock location terdeteksi. Absensi ditolak."), frappe.ValidationError)


def sales_invoice_before_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_invoice_before_validate

	validate_canvass_invoice_before_validate(doc)


def sales_invoice_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_sales_invoice

	validate_canvass_sales_invoice(doc, method=method)


def payment_entry_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_payment_entry

	validate_canvass_payment_entry(doc, method=method)


def stock_entry_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_stock_entry

	validate_canvass_stock_entry(doc, method=method)
