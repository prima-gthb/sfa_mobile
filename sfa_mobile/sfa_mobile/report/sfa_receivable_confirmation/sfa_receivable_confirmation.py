import frappe
from frappe import _
from frappe.utils import flt

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.offboarding import receivables_by_customer
from sfa_mobile.utils.supervision import (
	resolve_report_company_filter,
	resolve_report_sales_person_filter,
)


def execute(filters=None):
	filters = filters or {}
	require_roles(("Sales Manager", "System Manager", "Accounts User"))
	sales_person = filters.get("sales_person")
	if not sales_person:
		frappe.throw(_("Sales Person wajib dipilih."), frappe.ValidationError)
	resolve_report_sales_person_filter(sales_person)
	companies = resolve_report_company_filter(filters.get("company"))
	rows = receivables_by_customer(sales_person, company=companies)
	columns = [
		{"label": _("Outlet"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 150},
		{"label": _("Nama Outlet"), "fieldname": "customer_name", "fieldtype": "Data", "width": 200},
		{"label": _("Territory"), "fieldname": "territory", "fieldtype": "Link", "options": "Territory", "width": 140},
		{"label": _("Jumlah Faktur"), "fieldname": "invoice_count", "fieldtype": "Int", "width": 110},
		{"label": _("Total Piutang"), "fieldname": "outstanding_amount", "fieldtype": "Currency", "width": 150},
		{"label": _("Piutang Overdue"), "fieldname": "overdue_amount", "fieldtype": "Currency", "width": 150},
		{"label": _("Jatuh Tempo Terlama"), "fieldname": "oldest_due_date", "fieldtype": "Date", "width": 130},
	]
	data = [
		[
			row["customer"],
			row["customer_name"],
			row.get("territory"),
			row["invoice_count"],
			row["outstanding_amount"],
			row["overdue_amount"],
			row.get("oldest_due_date"),
		]
		for row in rows
	]
	total_outstanding = round(sum(flt(row["outstanding_amount"]) for row in rows), 2)
	total_overdue = round(sum(flt(row["overdue_amount"]) for row in rows), 2)
	summary = [
		{"label": _("Jumlah Outlet"), "value": len(rows), "datatype": "Int"},
		{"label": _("Total Piutang"), "value": total_outstanding, "datatype": "Currency"},
		{"label": _("Piutang Overdue"), "value": total_overdue, "datatype": "Currency"},
	]
	return columns, data, None, None, summary
