import frappe
from frappe import _
from frappe.utils import flt

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.payment_limits import build_daily_summary
from sfa_mobile.utils.supervision import (
	resolve_report_company_filter,
	resolve_report_sales_person_filter,
)
from sfa_mobile.utils.sales_cash import (
	cash_deposit_entries,
	cash_received_entries,
	date_range,
)


def execute(filters=None):
	filters = filters or {}
	require_roles(("Accounts User", "Sales Manager", "System Manager"))
	company = resolve_report_company_filter(filters.get("company"))
	sales_person = resolve_report_sales_person_filter(filters.get("sales_person"))
	start, end, dates = date_range(filters.get("from_date"), filters.get("to_date"))
	columns = [
		{"label": _("Tanggal"), "fieldname": "date", "fieldtype": "Date", "width": 100},
		{
			"label": _("Sales Person"),
			"fieldname": "sales_person",
			"fieldtype": "Link",
			"options": "Sales Person",
			"width": 160,
		},
		{
			"label": _("Akun Kas di Tangan"),
			"fieldname": "cash_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 210,
		},
		{
			"label": _("Saldo Awal"),
			"fieldname": "opening_balance",
			"fieldtype": "Currency",
			"width": 120,
		},
		{
			"label": _("Tunai Diterima"),
			"fieldname": "cash_received",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Sudah Disetor"),
			"fieldname": "deposited",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Belum Disetor"),
			"fieldname": "not_deposited",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Tanggal Terima Tertua"),
			"fieldname": "oldest_receipt_date",
			"fieldtype": "Date",
			"width": 130,
		},
		{
			"label": _("Umur Tertua (Hari)"),
			"fieldname": "age_days",
			"fieldtype": "Int",
			"width": 120,
		},
		{
			"label": _("Payment Entry"),
			"fieldname": "payment_entries",
			"fieldtype": "Data",
			"width": 240,
		},
	]
	receipts, _accounts = cash_received_entries(
		company=company,
		from_date=start,
		to_date=end,
		sales_person=sales_person,
	)
	deposits, _deposit_accounts = cash_deposit_entries(
		company=company,
		to_date=end,
		sales_person=sales_person,
	)
	summary_rows = build_daily_summary(receipts, deposits, dates, start, end)
	data = [
		[
			row["date"],
			row["sales_person"],
			row["cash_account"],
			row["opening_balance"],
			row["cash_received"],
			row["deposited"],
			row["not_deposited"],
			row["oldest_receipt_date"],
			row["age_days"],
			row["payment_entries"],
		]
		for row in summary_rows
	]
	final_by_sales = {}
	for row in summary_rows:
		final_by_sales[row["sales_person"]] = row
	total_received = round(sum(flt(row["cash_received"]) for row in summary_rows), 2)
	total_deposited = round(sum(flt(row["deposited"]) for row in summary_rows), 2)
	total_not_deposited = round(
		sum(flt(row["not_deposited"]) for row in final_by_sales.values()), 2
	)
	summary = [
		{"label": _("Jumlah Baris"), "value": len(data), "datatype": "Int"},
		{"label": _("Total Tunai Diterima"), "value": total_received, "datatype": "Currency"},
		{"label": _("Total Sudah Disetor"), "value": total_deposited, "datatype": "Currency"},
		{"label": _("Total Belum Disetor"), "value": total_not_deposited, "datatype": "Currency"},
		{
			"label": _("Sales Masih Memegang Kas"),
			"value": sum(1 for row in final_by_sales.values() if abs(flt(row["not_deposited"])) > 0.005),
			"datatype": "Int",
		},
	]
	return columns, data, None, None, summary
