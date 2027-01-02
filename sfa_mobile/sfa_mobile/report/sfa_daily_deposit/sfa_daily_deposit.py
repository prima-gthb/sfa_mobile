import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.supervision import (
	resolve_report_company_filter,
	resolve_report_sales_person_filter,
)


def execute(filters=None):
	filters = filters or {}
	require_roles(("Accounts User", "Sales Manager", "System Manager"))
	from_date = getdate(filters.get("from_date") or nowdate())
	to_date = getdate(filters.get("to_date") or nowdate())
	companies = resolve_report_company_filter(filters.get("company"))
	sales_persons = resolve_report_sales_person_filter(filters.get("sales_person"))
	query_filters = {
		"status": ["in", ["Closed", "Reconciled"]],
		"session_date": ["between", [from_date, to_date]],
	}
	if companies is not None:
		query_filters["company"] = ["in", companies]
	if sales_persons is not None:
		query_filters["sales_person"] = ["in", sales_persons]
	sessions = frappe.get_all(
		"Canvass Session",
		filters=query_filters,
		fields=[
			"name",
			"session_date",
			"sales_person",
			"company",
			"status",
			"cash_expected",
			"deposited_amount",
			"variance_amount",
			"reconciled_by",
			"reconciled_at",
		],
		order_by="session_date asc, name asc",
		limit=5000,
	)
	columns = [
		{"label": _("Tanggal"), "fieldname": "session_date", "fieldtype": "Date", "width": 100},
		{"label": _("Sesi Canvass"), "fieldname": "session", "fieldtype": "Link", "options": "Canvass Session", "width": 170},
		{"label": _("Sales Person"), "fieldname": "sales_person", "fieldtype": "Link", "options": "Sales Person", "width": 170},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{"label": _("Kas Seharusnya"), "fieldname": "cash_expected", "fieldtype": "Currency", "width": 140},
		{"label": _("Setoran"), "fieldname": "deposited_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Selisih"), "fieldname": "variance_amount", "fieldtype": "Currency", "width": 120},
		{"label": _("Rincian Setoran"), "fieldname": "deposit_details", "fieldtype": "Data", "width": 320},
		{"label": _("Direkonsiliasi Oleh"), "fieldname": "reconciled_by", "fieldtype": "Link", "options": "User", "width": 180},
	]
	data = []
	for session in sessions:
		deposits = frappe.get_all(
			"Canvass Deposit",
			filters={"parent": session.name},
			fields=["mode_of_payment", "amount", "reference_no", "payment_entry"],
			order_by="idx asc",
			limit=100,
		)
		details = "; ".join(
			"{0} {1}{2}".format(
				row.mode_of_payment or "-",
				flt(row.amount),
				f" ref {row.reference_no}" if row.get("reference_no") else "",
			)
			for row in deposits
		)
		data.append(
			[
				session.session_date,
				session.name,
				session.sales_person,
				session.status,
				flt(session.cash_expected),
				flt(session.deposited_amount),
				flt(session.variance_amount),
				details,
				session.reconciled_by,
			]
		)
	total_cash = round(sum(flt(row.cash_expected) for row in sessions), 2)
	total_deposit = round(sum(flt(row.deposited_amount) for row in sessions), 2)
	total_variance = round(sum(flt(row.variance_amount) for row in sessions), 2)
	summary = [
		{"label": _("Jumlah Sesi"), "value": len(data), "datatype": "Int"},
		{"label": _("Total Kas Seharusnya"), "value": total_cash, "datatype": "Currency"},
		{"label": _("Total Setoran"), "value": total_deposit, "datatype": "Currency"},
		{"label": _("Total Selisih"), "value": total_variance, "datatype": "Currency"},
	]
	return columns, data, None, None, summary
