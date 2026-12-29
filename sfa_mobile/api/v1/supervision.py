import frappe
from frappe import _
from frappe.utils import cint, getdate

from sfa_mobile.api.v1.common import server_time
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.response import success
from sfa_mobile.utils.supervision import (
	get_alerts,
	get_call_metrics,
	get_location_tracks,
	get_routes,
	get_summary,
	get_team_status,
	get_visits,
	resolve_period,
	resolve_scope_sales_persons,
)

SUPERVISION_ROLES = ("Sales Manager",)


def _scope(sales_person=None):
	require_roles(SUPERVISION_ROLES)
	scope = resolve_scope_sales_persons(sales_person)
	names = scope["names"]
	if sales_person:
		names = [name for name in names if name == sales_person]
	return scope, names


def _period(period, from_date, to_date):
	resolved = resolve_period(period, from_date, to_date)
	return {
		"period": resolved["period"],
		"from_date": str(resolved["from_date"]),
		"to_date": str(resolved["to_date"]),
	}, resolved["from_date"], resolved["to_date"]


@frappe.whitelist()
def summary(period="today", from_date=None, to_date=None, sales_person=None):
	period_data, start, end = _period(period, from_date, to_date)
	scope, names = _scope(sales_person)
	rows = scope["rows"]
	if sales_person:
		rows = [row for row in rows if row.name == sales_person]
	summary_data = get_summary(start, end, rows)
	return success(
		{
			"period": period_data,
			"rows": summary_data["rows"],
			"totals": summary_data["totals"],
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def team():
	require_roles(SUPERVISION_ROLES)
	scope = resolve_scope_sales_persons(None)
	members = get_team_status(scope["rows"])
	return success({"members": members, "server_time": server_time()})


@frappe.whitelist()
def calls(period="today", from_date=None, to_date=None, sales_person=None):
	period_data, start, end = _period(period, from_date, to_date)
	scope, names = _scope(sales_person)
	metrics = get_call_metrics(start, end, names)
	rows = []
	for sp_row in scope["rows"]:
		if sp_row.name not in metrics:
			continue
		rows.append(
			{
				"sales_person": sp_row.name,
				"sales_person_name": sp_row.sales_person_name,
				**metrics[sp_row.name],
			}
		)
	return success({"period": period_data, "rows": rows, "server_time": server_time()})


@frappe.whitelist()
def visits(period="today", from_date=None, to_date=None, sales_person=None, limit=200):
	period_data, start, end = _period(period, from_date, to_date)
	scope, names = _scope(sales_person)
	rows = get_visits(start, end, names, sales_person=sales_person, limit=limit)
	return success({"period": period_data, "visits": rows, "server_time": server_time()})


@frappe.whitelist()
def routes(period="today", from_date=None, to_date=None, sales_person=None):
	period_data, start, end = _period(period, from_date, to_date)
	scope, names = _scope(sales_person)
	rows = get_routes(start, end, names, sales_person=sales_person)
	return success({"period": period_data, "routes": rows, "server_time": server_time()})


@frappe.whitelist()
def alerts(period="today", from_date=None, to_date=None, sales_person=None):
	period_data, start, end = _period(period, from_date, to_date)
	scope, names = _scope(sales_person)
	result = get_alerts(start, end, names, sales_person=sales_person)
	return success(
		{
			"period": period_data,
			"alerts": result["alerts"],
			"counts": result["counts"],
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def location(date=None, sales_person=None):
	scope, names = _scope(sales_person)
	sp_rows = [row for row in scope["rows"] if not sales_person or row.name == sales_person]
	target_date = getdate(date) if date else getdate(frappe.utils.nowdate())
	if target_date > getdate(frappe.utils.nowdate()):
		frappe.throw(_("Tanggal tidak boleh di masa depan."), frappe.ValidationError)
	result = get_location_tracks(date=target_date, sp_rows=sp_rows)
	result["server_time"] = server_time()
	return success(result)
