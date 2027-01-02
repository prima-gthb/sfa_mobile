import frappe
from frappe import _
from frappe.utils import cint

SFA_ROLES = {"Sales User", "Canvasser"}
HR_ROLES = {"HR User", "HR Manager", "System Manager"}
EXPENSE_APPROVAL_ROLES = {
	"Sales Manager",
	"HR User",
	"HR Manager",
	"Expense Approver",
	"System Manager",
}


def _can_approve_expense_claim(doc, user):
	if user == (doc.get("expense_approver") or "").strip():
		return True
	return bool(set(frappe.get_roles(user)) & EXPENSE_APPROVAL_ROLES)


def expense_claim_has_permission(doc=None, ptype=None, user=None, debug=False):
	user = user or frappe.session.user
	if user == "Administrator" or not doc or ptype not in ("write", "create"):
		return True
	approval_status = (doc.get("approval_status") or "").strip()
	if ptype == "create" or doc.is_new():
		return (
			not approval_status
			or approval_status == "Draft"
			or _can_approve_expense_claim(doc, user)
		)
	previous = frappe.db.get_value("Expense Claim", doc.name, "approval_status")
	if approval_status == (previous or "").strip():
		return True
	return _can_approve_expense_claim(doc, user)


def expense_claim_validate(doc, method=None):
	user = frappe.session.user
	if user == "Administrator":
		return
	approval_status = (doc.get("approval_status") or "").strip()
	if doc.is_new():
		if approval_status and approval_status != "Draft":
			frappe.throw(
				_("Pengajuan biaya baru harus berstatus Draft."), frappe.PermissionError
			)
		return
	before = doc.get_doc_before_save()
	previous = (before.get("approval_status") or "").strip() if before else ""
	if approval_status == previous:
		return
	if _can_approve_expense_claim(doc, user):
		return
	frappe.throw(
		_("Persetujuan biaya hanya dapat dilakukan oleh approver di Desk."),
		frappe.PermissionError,
	)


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

	from sfa_mobile.utils.attendance import (
		apply_attendance_time_guards,
		evaluate_attendance_radius,
	)
	from sfa_mobile.utils.field_guard import validate_photo

	apply_attendance_time_guards(doc, settings)
	doc.custom_sfa_photo = validate_photo(
		doc.get("custom_sfa_photo"),
		user=user,
		label="Selfie absensi",
		required=True,
	)
	radius_result = evaluate_attendance_radius(
		employee.name, doc.time, doc.latitude, doc.longitude, settings
	)
	if radius_result.get("outside"):
		if radius_result.get("action") == "warn":
			doc.custom_sfa_outside_radius = 1
		else:
			frappe.throw(
				_(
					"Absensi di luar radius lokasi kerja. Jarak {0} m, radius {1} m."
				).format(
					radius_result.get("distance_m"), radius_result.get("radius_m")
				),
				frappe.ValidationError,
			)
	else:
		doc.custom_sfa_outside_radius = 0


def sales_order_validate(doc, method=None):
	from sfa_mobile.utils.order_guard import apply_order_guard

	apply_order_guard(doc)


def sales_order_before_submit(doc, method=None):
	from sfa_mobile.utils.order_guard import compute_order_risk, throw_if_order_blocked

	risk = compute_order_risk(doc)
	throw_if_order_blocked(doc, risk)
	user = frappe.session.user
	if user != "Administrator":
		roles = set(frappe.get_roles(user))
		if "System Manager" not in roles and doc.get("workflow_state") != "Disetujui":
			frappe.throw(
				_("Sales Order harus disetujui melalui Workflow."), frappe.ValidationError
			)


def sales_invoice_before_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_invoice_before_validate

	validate_canvass_invoice_before_validate(doc)


def sales_invoice_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_sales_invoice
	from sfa_mobile.utils.canvass_credit import apply_canvass_credit_guard

	validate_canvass_sales_invoice(doc, method=method)
	apply_canvass_credit_guard(doc)
	_guard_stock_role_sales_invoice(doc)
	_guard_manager_sales_invoice(doc)


def sales_invoice_before_submit(doc, method=None):
	if not cint(doc.get("is_return")):
		return
	if doc.get("workflow_state") != "Diterima Gudang":
		frappe.throw(
			_("Retur harus melalui Workflow: Setujui Retur lalu aksi Terima Barang."),
			frappe.ValidationError,
		)
	user = frappe.session.user
	if user == "Administrator":
		return
	roles = set(frappe.get_roles(user))
	if not roles & {"Stock User", "Stock Manager", "System Manager"}:
		frappe.throw(
			_("Penerimaan barang retur hanya dapat dilakukan role gudang."),
			frappe.PermissionError,
		)


def _guard_stock_role_sales_invoice(doc):
	user = frappe.session.user
	if user == "Administrator":
		return
	roles = set(frappe.get_roles(user))
	stock_roles = roles & {"Stock User", "Stock Manager"}
	other_roles = roles & {
		"Canvasser",
		"Sales User",
		"Sales Manager",
		"Accounts User",
		"System Manager",
	}
	if not stock_roles or other_roles:
		return
	if not cint(doc.get("is_return")):
		frappe.throw(
			_("Role gudang hanya dapat memproses penerimaan barang retur."),
			frappe.PermissionError,
		)
	if doc.get("workflow_state") not in ("Disetujui Supervisor", "Diterima Gudang"):
		frappe.throw(
			_("Retur belum disetujui supervisor."), frappe.ValidationError
		)


def _guard_manager_sales_invoice(doc):
	user = frappe.session.user
	if user == "Administrator":
		return
	roles = set(frappe.get_roles(user))
	if not ("Sales Manager" in roles and not roles & {"Canvasser", "Sales User", "Accounts User", "System Manager", "Stock User", "Stock Manager"}):
		return
	if not cint(doc.get("is_return")):
		frappe.throw(
			_("Sales Manager hanya dapat memproses retur melalui Workflow."),
			frappe.PermissionError,
		)


def payment_entry_validate(doc, method=None):
	from sfa_mobile.utils.billing_guard import (
		ensure_receipt_number,
		validate_payment_entry_transfer_proof,
	)
	from sfa_mobile.utils.canvass import validate_canvass_payment_entry
	from sfa_mobile.utils.payment_limits import validate_payment_entry_limits

	validate_canvass_payment_entry(doc, method=method)
	validate_payment_entry_limits(doc)
	validate_payment_entry_transfer_proof(doc, validate_new_file=doc.is_new())
	ensure_receipt_number(doc)


def payment_entry_before_submit(doc, method=None):
	from sfa_mobile.utils.billing_guard import validate_payment_entry_transfer_proof

	validate_payment_entry_transfer_proof(doc, require_attachment=True)


def stock_reconciliation_validate(doc, method=None):
	from sfa_mobile.utils.stock_count import validate_stock_reconciliation_guard

	validate_stock_reconciliation_guard(doc)


def stock_reconciliation_before_submit(doc, method=None):
	from sfa_mobile.utils.stock_count import before_submit_stock_reconciliation

	before_submit_stock_reconciliation(doc)


def stock_entry_validate(doc, method=None):
	from sfa_mobile.utils.canvass import validate_canvass_stock_entry

	validate_canvass_stock_entry(doc, method=method)
