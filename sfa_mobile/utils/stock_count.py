import frappe
from frappe import _
from frappe.utils import cint, now_datetime

STOCK_RECON_ROLES = ("Stock User", "Stock Manager", "System Manager")
APPROVER_ROLES = ("Stock Manager", "System Manager")


def validate_stock_reconciliation_guard(doc, method=None):
	user = frappe.session.user
	if user == "Administrator":
		return
	if doc.is_new():
		doc.set("custom_sfa_approved_by", None)
		doc.set("custom_sfa_approved_at", None)
		return
	previous_state = frappe.db.get_value("Stock Reconciliation", doc.name, "workflow_state")
	if (
		cint(doc.get("custom_sfa_blind_count"))
		and previous_state in ("Menunggu Persetujuan", "Disetujui")
		and doc.get("workflow_state") == previous_state
	):
		frappe.throw(
			_("Stock Reconciliation sedang dalam persetujuan dan tidak dapat diubah."),
			frappe.ValidationError,
		)


def before_submit_stock_reconciliation(doc, method=None):
	user = frappe.session.user
	if user == "Administrator":
		return
	if doc.get("workflow_state") != "Disetujui":
		frappe.throw(
			_("Stock Reconciliation harus disetujui Stock Manager melalui Workflow."),
			frappe.ValidationError,
		)
	roles = set(frappe.get_roles(user))
	if not roles & set(APPROVER_ROLES):
		frappe.throw(
			_("Hanya Stock Manager yang dapat menyetujui Stock Reconciliation."),
			frappe.PermissionError,
		)
	if not doc.get("custom_sfa_approved_by"):
		doc.set("custom_sfa_approved_by", user)
		doc.set("custom_sfa_approved_at", now_datetime())
