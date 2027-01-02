"""Pengajuan Expense Claim lapangan; approval tetap native Desk HRMS."""
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from sfa_mobile.api.v1.common import get_user_context, server_time
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.hrms import resolve_expense_approver
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.queue_actions import guard_queue_decision

FIELD_ROLES = ("Sales User", "Canvasser")
MAX_EXPENSES = 20
MAX_DESCRIPTION_LENGTH = 500


def _claim_dict(doc):
	return {
		"name": doc.name,
		"uuid": doc.get("custom_sfa_uuid"),
		"employee": doc.employee,
		"employee_name": doc.get("employee_name"),
		"company": doc.company,
		"posting_date": str(doc.posting_date) if doc.posting_date else None,
		"currency": doc.currency,
		"total_claimed_amount": flt(doc.total_claimed_amount),
		"approval_status": doc.approval_status,
		"status": doc.status,
		"docstatus": doc.docstatus,
		"expense_approver": doc.expense_approver,
		"remark": doc.remark,
		"expenses": [
			{
				"expense_date": str(row.expense_date) if row.expense_date else None,
				"expense_type": row.expense_type,
				"amount": flt(row.amount),
				"description": row.description,
			}
			for row in doc.get("expenses") or []
		],
	}


def _existing_by_uuid(uuid_value, employee):
	if not uuid_value:
		return None
	name = frappe.db.get_value(
		"Expense Claim", {"custom_sfa_uuid": str(uuid_value)}, "name"
	)
	if not name:
		return None
	doc = frappe.get_doc("Expense Claim", name)
	if doc.employee != employee:
		frappe.throw(_("Pengajuan biaya ini milik pengguna lain."), frappe.PermissionError)
	return exists(_claim_dict(doc))


def _parse_expenses(expenses, expense_type, amount, expense_date, description):
	if expenses:
		if isinstance(expenses, str):
			try:
				expenses = json.loads(expenses)
			except ValueError:
				frappe.throw(_("Format expenses tidak valid."), frappe.ValidationError)
		if not isinstance(expenses, list) or not expenses:
			frappe.throw(_("expenses harus berupa daftar."), frappe.ValidationError)
		return expenses
	if expenses is not None and expenses != []:
		frappe.throw(_("expenses harus berupa daftar."), frappe.ValidationError)
	if not expense_type:
		frappe.throw(_("expense_type wajib diisi."), frappe.ValidationError)
	return [
		{
			"expense_type": expense_type,
			"amount": amount,
			"expense_date": expense_date,
			"description": description,
		}
	]


def _normalize_rows(raw_rows, posting_date):
	if len(raw_rows) > MAX_EXPENSES:
		frappe.throw(
			_("Maksimal {0} baris biaya per pengajuan.").format(MAX_EXPENSES),
			frappe.ValidationError,
		)
	today = getdate(nowdate())
	rows = []
	for index, raw in enumerate(raw_rows, start=1):
		if not isinstance(raw, dict):
			frappe.throw(
				_("Baris biaya #{0} tidak valid.").format(index), frappe.ValidationError
			)
		expense_type = str(raw.get("expense_type") or "").strip()
		if not expense_type or not frappe.db.exists("Expense Claim Type", expense_type):
			frappe.throw(
				_("Baris #{0}: jenis biaya tidak valid.").format(index),
				frappe.ValidationError,
			)
		amount = flt(raw.get("amount"))
		if amount <= 0:
			frappe.throw(
				_("Baris #{0}: nominal biaya harus lebih dari 0.").format(index),
				frappe.ValidationError,
			)
		raw_date = raw.get("expense_date")
		expense_date = getdate(raw_date) if raw_date else posting_date
		if expense_date > today:
			frappe.throw(
				_("Baris #{0}: tanggal biaya tidak boleh di masa depan.").format(index),
				frappe.ValidationError,
			)
		if expense_date > posting_date:
			frappe.throw(
				_("Baris #{0}: tanggal biaya melebihi tanggal pengajuan.").format(index),
				frappe.ValidationError,
			)
		description = str(raw.get("description") or "").strip()
		if len(description) > MAX_DESCRIPTION_LENGTH:
			frappe.throw(
				_("Baris #{0}: keterangan terlalu panjang.").format(index),
				frappe.ValidationError,
			)
		rows.append(
			{
				"expense_date": expense_date,
				"expense_type": expense_type,
				"amount": amount,
				"description": description,
			}
		)
	return rows


@frappe.whitelist()
def options():
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	company = ctx.get("company") or frappe.db.get_value(
		"Employee", ctx["employee"].name, "company"
	)
	currency = frappe.db.get_value("Company", company, "default_currency") if company else None
	types = frappe.get_all(
		"Expense Claim Type",
		fields=["name", "description"],
		order_by="name asc",
		limit=100,
	)
	return success(
		{
			"expense_types": types,
			"company": company,
			"currency": currency,
			"posting_date": str(nowdate()),
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
@guard_queue_decision("expense_claim")
def create_claim(
	uuid=None,
	expense_type=None,
	amount=None,
	expense_date=None,
	description=None,
	expenses=None,
	remark=None,
	posting_date=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	existing = _existing_by_uuid(uuid, employee)
	if existing:
		return existing

	today = getdate(nowdate())
	posting_date = getdate(posting_date) if posting_date else today
	if posting_date > today:
		frappe.throw(_("Tanggal pengajuan tidak boleh di masa depan."), frappe.ValidationError)
	raw_rows = _parse_expenses(
		expenses, expense_type, amount, expense_date, description
	)
	rows = _normalize_rows(raw_rows, posting_date)
	company = ctx.get("company") or ctx["employee"].company
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("Company karyawan tidak ditemukan."), frappe.ValidationError)
	currency = frappe.db.get_value("Company", company, "default_currency")
	cost_center = frappe.db.get_value("Company", company, "cost_center")
	for row in rows:
		row["cost_center"] = cost_center
	approver = resolve_expense_approver(employee, frappe.session.user)
	doc = frappe.get_doc(
		{
			"doctype": "Expense Claim",
			"employee": employee,
			"company": company,
			"posting_date": posting_date,
			"currency": currency,
			"exchange_rate": 1,
			"approval_status": "Draft",
			"expense_approver": approver,
			"remark": (remark or "").strip()[:MAX_DESCRIPTION_LENGTH] or None,
			"custom_sfa_uuid": str(uuid),
			"expenses": rows,
		}
	)
	doc.insert(ignore_permissions=True)
	return success(_claim_dict(doc))


@frappe.whitelist()
def list_claims(limit=50):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	limit = min(max(cint(limit) or 50, 1), 100)
	rows = frappe.get_all(
		"Expense Claim",
		filters={"employee": ctx["employee"].name},
		fields=[
			"name",
			"custom_sfa_uuid",
			"posting_date",
			"currency",
			"total_claimed_amount",
			"approval_status",
			"status",
			"docstatus",
			"expense_approver",
			"remark",
		],
		order_by="posting_date desc, creation desc",
		limit=limit,
	)
	return success({"claims": rows, "server_time": server_time()})


@frappe.whitelist()
def detail(name=None):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	if not name or not frappe.db.exists("Expense Claim", name):
		frappe.throw(_("Pengajuan biaya tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Expense Claim", name)
	if doc.employee != ctx["employee"].name:
		frappe.throw(_("Pengajuan biaya ini milik pengguna lain."), frappe.PermissionError)
	return success(_claim_dict(doc))
