import calendar
from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, get_first_day, get_last_day, getdate, now_datetime, nowdate

from sfa_mobile.utils.context import (
	existing_fields,
	get_user_context,
	require_roles,
	require_user_permissions,
	user_permission_docs,
)
from sfa_mobile.utils.sales_team import (
	attach_sales_person,
	get_customer_sales_person_map,
	parents_for_sales_persons,
	scoped_name_filter,
)

FREQUENCY_DAYS = {
	"1x/minggu": 7,
	"2x/minggu": 4,
	"3x/minggu": 2,
	"4x/minggu": 1,
	"2x/bulan": 15,
}
MONTH_NUMBERS = {calendar.month_name[i].lower(): i for i in range(1, 13)}
VISIT_ALERT_FIELDS = [
	"name",
	"uuid",
	"customer",
	"customer_name",
	"sales_person",
	"employee",
	"user",
	"status",
	"checkin_time",
	"checkout_time",
	"checkin_latitude",
	"checkin_longitude",
	"checkin_accuracy",
	"checkin_distance_m",
	"checkin_is_mock",
	"checkout_is_mock",
	"gps_status",
	"geo_status",
	"duration_minutes",
	"device_duration_minutes",
	"has_order",
	"no_order_reason",
	"sales_order",
	"sales_invoice",
	"route_plan",
	"route_plan_stop",
	"notes",
]


def resolve_period(period="today", from_date=None, to_date=None, reference_date=None):
	ref = getdate(reference_date or nowdate())
	if from_date or to_date:
		start = getdate(from_date) if from_date else getdate(to_date)
		end = getdate(to_date) if to_date else getdate(from_date)
		if start > end:
			frappe.throw(_("from_date tidak boleh setelah to_date."), frappe.ValidationError)
		return {"period": "custom", "from_date": start, "to_date": end}
	period = (period or "today").lower()
	if period in ("today", "day", "daily", "hari"):
		return {"period": "day", "from_date": ref, "to_date": ref}
	if period in ("week", "weekly", "minggu"):
		start = getdate(add_days(ref, -ref.weekday()))
		return {"period": "week", "from_date": start, "to_date": add_days(start, 6)}
	if period in ("month", "monthly", "bulan"):
		return {"period": "month", "from_date": get_first_day(ref), "to_date": get_last_day(ref)}
	frappe.throw(_("Periode {0} tidak dikenali.").format(period), frappe.ValidationError)


def period_bounds(from_date, to_date):
	return (
		f"{getdate(from_date)} 00:00:00",
		f"{getdate(to_date)} 23:59:59",
	)


def _enabled_leaf_sales_persons(names=None):
	filters = {"is_group": 0, "enabled": 1}
	if names is not None:
		names = list(names)
		if not names:
			return []
		filters["name"] = ["in", names]
	return frappe.get_all(
		"Sales Person",
		filters=filters,
		fields=["name", "sales_person_name", "employee", "parent_sales_person", "is_group", "enabled"],
		order_by="sales_person_name asc",
		limit=1000,
	)


def allowed_sales_person_names(user=None):
	allowed = user_permission_docs("Sales Person", user=user)
	if allowed is None:
		return None
	if not allowed:
		return set()
	rows = frappe.get_all(
		"Sales Person",
		filters={"name": ["in", allowed]},
		fields=["name", "lft", "rgt", "is_group", "enabled"],
		limit=1000,
	)
	names = set()
	groups = []
	for row in rows:
		if row.is_group:
			groups.append(row)
		elif row.enabled:
			names.add(row.name)
	for group in groups:
		descendants = frappe.get_all(
			"Sales Person",
			filters={
				"lft": [">", group.lft],
				"rgt": ["<", group.rgt],
				"is_group": 0,
				"enabled": 1,
			},
			pluck="name",
			limit=1000,
		)
		names.update(descendants)
	return names


def resolve_scope_sales_persons(sales_person=None, user=None):
	user = user or frappe.session.user
	allowed = allowed_sales_person_names(user=user)
	if user == "Administrator":
		allowed = None
	if allowed is not None and not allowed:
		frappe.throw(
			_("User Permission Sales Person belum diatur untuk akun ini."),
			frappe.PermissionError,
		)
	if sales_person:
		if not frappe.db.exists("Sales Person", sales_person):
			frappe.throw(_("Sales Person tidak ditemukan."), frappe.DoesNotExistError)
		if cint(frappe.db.get_value("Sales Person", sales_person, "is_group")):
			frappe.throw(_("Sales Person harus berupa leaf."), frappe.ValidationError)
		if allowed is not None and sales_person not in allowed:
			frappe.throw(_("Sales Person berada di luar tim Anda."), frappe.PermissionError)
		names = [sales_person]
	else:
		names = None if allowed is None else list(allowed)
	rows = _enabled_leaf_sales_persons(names)
	return {
		"names": [row.name for row in rows],
		"rows": rows,
	}


def resolve_report_company_filter(company=None, user=None):
	"""Scope laporan menurut User Permission Company. None berarti tanpa batas."""
	user = user or frappe.session.user
	if user == "Administrator":
		return [company] if company else None
	allowed = user_permission_docs("Company", user=user)
	if allowed:
		if company and company not in allowed:
			frappe.throw(_("Perusahaan berada di luar izin Anda."), frappe.PermissionError)
		return [company] if company else list(allowed)
	return [company] if company else None


def resolve_report_sales_person_filter(sales_person=None, user=None):
	"""Scope laporan menurut User Permission Sales Person.

	Sales Manager/System Manager/Administrator memakai scope tim yang ketat.
	Role lain (mis. Accounts User) dibatasi bila punya User Permission Sales Person.
	None berarti tanpa batas.
	"""
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or "System Manager" in roles or "Sales Manager" in roles:
		scope = resolve_scope_sales_persons(sales_person, user=user)
		return scope["names"]
	allowed_docs = user_permission_docs("Sales Person", user=user)
	if allowed_docs:
		allowed = allowed_sales_person_names(user=user) or set()
		if not allowed:
			frappe.throw(
				_("User Permission Sales Person belum diatur untuk akun ini."),
				frappe.PermissionError,
			)
		if sales_person:
			if not frappe.db.exists("Sales Person", sales_person):
				frappe.throw(_("Sales Person tidak ditemukan."), frappe.DoesNotExistError)
			if cint(frappe.db.get_value("Sales Person", sales_person, "is_group")):
				frappe.throw(_("Sales Person harus berupa leaf."), frappe.ValidationError)
			if sales_person not in allowed:
				frappe.throw(_("Sales Person berada di luar tim Anda."), frappe.PermissionError)
			return [sales_person]
		return list(allowed)
	if sales_person:
		if not frappe.db.exists("Sales Person", sales_person):
			frappe.throw(_("Sales Person tidak ditemukan."), frappe.DoesNotExistError)
		if cint(frappe.db.get_value("Sales Person", sales_person, "is_group")):
			frappe.throw(_("Sales Person harus berupa leaf."), frappe.ValidationError)
		return [sales_person]
	return None


def _apply_company_filter(filters, companies):
	if companies is not None:
		filters["company"] = ["in", list(companies)]
	return filters


def _filter_sales_person_rows_by_company(sp_rows, companies):
	if companies is None:
		return sp_rows
	allowed = set(companies)
	if not allowed:
		return []
	result = []
	for row in sp_rows:
		profile = sales_person_profile(row)
		if profile.get("company") in allowed:
			result.append(row)
	return result


def sales_person_profile(sp_row):
	employee = None
	user = None
	if sp_row.get("employee"):
		employee = frappe.db.get_value(
			"Employee",
			sp_row.employee,
			["name", "employee_name", "user_id", "company"],
			as_dict=True,
		)
		if employee:
			user = employee.user_id
	return {
		"sales_person": sp_row.name,
		"sales_person_name": sp_row.sales_person_name,
		"employee": employee.name if employee else None,
		"employee_name": employee.employee_name if employee else None,
		"user": user,
		"company": employee.company if employee else None,
	}


def _fiscal_years_for_targets(targets):
	names = {t.fiscal_year for t in targets if t.fiscal_year}
	if not names:
		return {}
	rows = frappe.get_all(
		"Fiscal Year",
		filters={"name": ["in", list(names)]},
		fields=["name", "year_start_date", "year_end_date"],
		limit=100,
	)
	return {row.name: row for row in rows}


def _monthly_distributions(targets):
	ids = {t.distribution_id for t in targets if t.distribution_id}
	result = {}
	for dist_id in ids:
		if not frappe.db.exists("Monthly Distribution", dist_id):
			continue
		doc = frappe.get_doc("Monthly Distribution", dist_id)
		pct = {}
		for row in doc.get("percentages") or []:
			month = (row.month or "").strip().lower()
			if month in MONTH_NUMBERS:
				pct[MONTH_NUMBERS[month]] = flt(row.percentage_allocation)
		result[dist_id] = pct
	return result


def get_target_amount(sales_person, from_date, to_date):
	start = getdate(from_date)
	end = getdate(to_date)
	if start > end:
		return 0.0
	sp_doc = frappe.get_doc("Sales Person", sales_person)
	targets = [t for t in sp_doc.get("targets") or [] if flt(t.target_amount)]
	if not targets:
		return 0.0
	fiscal_years = _fiscal_years_for_targets(targets)
	distributions = _monthly_distributions(targets)
	total = 0.0
	day = start
	while day <= end:
		days_in_month = calendar.monthrange(day.year, day.month)[1]
		for target in targets:
			fy = fiscal_years.get(target.fiscal_year)
			if not fy:
				continue
			if not (getdate(fy.year_start_date) <= day <= getdate(fy.year_end_date)):
				continue
			monthly_pct = distributions.get(target.distribution_id, {}).get(day.month)
			if monthly_pct is None:
				monthly_amount = flt(target.target_amount) / 12.0
			else:
				monthly_amount = flt(target.target_amount) * flt(monthly_pct) / 100.0
			total += monthly_amount / days_in_month
		day += timedelta(days=1)
	return round(total, 2)


def _customer_sales_person_map(customers):
	return get_customer_sales_person_map(customers)


def get_sales_breakdown(from_date, to_date, names, companies=None):
	names_set = set(names)
	breakdown = {
		name: {
			"sales_invoice_amount": 0.0,
			"order_unbilled_amount": 0.0,
			"actual_amount": 0.0,
			"outstanding_amount": 0.0,
			"daily": {},
		}
		for name in names_set
	}
	if not names_set:
		return breakdown
	start, end = period_bounds(from_date, to_date)
	invoices = frappe.get_all(
		"Sales Invoice",
		filters=_apply_company_filter(
			{
				"docstatus": 1,
				"posting_date": ["between", [str(getdate(from_date)), str(getdate(to_date))]],
			},
			companies,
		),
		fields=[
			"name",
			"customer",
			"base_grand_total",
			"grand_total",
			"posting_date",
		],
		limit=20000,
	)
	orders = frappe.get_all(
		"Sales Order",
		filters=_apply_company_filter(
			{
				"docstatus": 1,
				"transaction_date": ["between", [str(getdate(from_date)), str(getdate(to_date))]],
			},
			companies,
		),
		fields=[
			"name",
			"customer",
			"base_grand_total",
			"per_billed",
			"transaction_date",
		],
		limit=20000,
	)
	outstanding_invoices = frappe.get_all(
		"Sales Invoice",
		filters=_apply_company_filter(
			{"docstatus": 1, "outstanding_amount": [">", 0]}, companies
		),
		fields=["name", "customer", "outstanding_amount"],
		limit=20000,
	)
	attach_sales_person("Sales Invoice", invoices, customer_fallback=True)
	attach_sales_person("Sales Order", orders, customer_fallback=True)
	attach_sales_person("Sales Invoice", outstanding_invoices, customer_fallback=True)

	for invoice in invoices:
		sp = invoice.sales_person
		if sp not in names_set:
			continue
		amount = flt(invoice.base_grand_total)
		breakdown[sp]["sales_invoice_amount"] += amount
		day = str(getdate(invoice.posting_date))
		breakdown[sp]["daily"][day] = breakdown[sp]["daily"].get(day, 0.0) + amount

	for order in orders:
		sp = order.sales_person
		if sp not in names_set:
			continue
		unbilled = flt(order.base_grand_total) * max(0.0, 100.0 - flt(order.per_billed)) / 100.0
		breakdown[sp]["order_unbilled_amount"] += unbilled
		day = str(getdate(order.transaction_date))
		breakdown[sp]["daily"][day] = breakdown[sp]["daily"].get(day, 0.0) + unbilled

	for invoice in outstanding_invoices:
		sp = invoice.sales_person
		if sp not in names_set:
			continue
		breakdown[sp]["outstanding_amount"] += flt(invoice.outstanding_amount)

	for sp in names_set:
		breakdown[sp]["actual_amount"] = (
			breakdown[sp]["sales_invoice_amount"] + breakdown[sp]["order_unbilled_amount"]
		)
	return breakdown


def get_call_metrics(from_date, to_date, names, companies=None):
	names_set = set(names)
	start, end = period_bounds(from_date, to_date)
	result = {
		name: {
			"target_calls": 0,
			"total_calls": 0,
			"additional_calls": 0,
			"effective_calls": 0,
			"strike_rate": 0.0,
		}
		for name in names_set
	}
	if not names_set:
		return result
	visits = frappe.get_all(
		"Store Visit",
		filters=_apply_company_filter(
			{"status": "Completed", "checkin_time": ["between", [start, end]]},
			companies,
		),
		fields=[
			"name",
			"customer",
			"checkin_time",
			"sales_person",
			"route_plan_stop",
			"sales_order",
			"sales_invoice",
		],
		limit=20000,
	)
	visits = [row for row in visits if row.sales_person in names_set]
	visit_names = [row.name for row in visits]
	effective_names = set()
	if visit_names:
		for row in frappe.get_all(
			"Sales Order",
			filters=_apply_company_filter(
				{"docstatus": 1, "custom_sfa_store_visit": ["in", visit_names]},
				companies,
			),
			fields=["custom_sfa_store_visit"],
			limit=20000,
		):
			effective_names.add(row.custom_sfa_store_visit)
		for row in frappe.get_all(
			"Sales Invoice",
			filters=_apply_company_filter(
				{"docstatus": 1, "custom_sfa_store_visit": ["in", visit_names]},
				companies,
			),
			fields=["custom_sfa_store_visit"],
			limit=20000,
		):
			effective_names.add(row.custom_sfa_store_visit)
	for visit in visits:
		if visit.sales_order and frappe.db.get_value("Sales Order", visit.sales_order, "docstatus") == 1:
			effective_names.add(visit.name)
		if visit.sales_invoice and frappe.db.get_value("Sales Invoice", visit.sales_invoice, "docstatus") == 1:
			effective_names.add(visit.name)

	plans = frappe.get_all(
		"Route Plan",
		filters=_apply_company_filter(
			{"sales_person": ["in", list(names_set)]}, companies
		),
		fields=["name", "sales_person", "status"],
		limit=5000,
	)
	plan_sp = {plan.name: plan.sales_person for plan in plans}
	planned_keys = {name: set() for name in names_set}
	if plan_sp:
		stops = frappe.get_all(
			"Route Plan Stop",
			filters={
				"parent": ["in", list(plan_sp.keys())],
				"visit_date": ["between", [str(getdate(from_date)), str(getdate(to_date))]],
			},
			fields=["parent", "customer", "visit_date"],
			limit=20000,
		)
		for stop in stops:
			sp = plan_sp.get(stop.parent)
			if sp not in names_set:
				continue
			result[sp]["target_calls"] += 1
			planned_keys[sp].add((stop.customer, str(getdate(stop.visit_date))))

	total_keys = {name: set() for name in names_set}
	effective_keys = {name: set() for name in names_set}
	additional_keys = {name: set() for name in names_set}
	for visit in visits:
		sp = visit.sales_person
		key = (visit.customer, str(getdate(visit.checkin_time)))
		total_keys[sp].add(key)
		if visit.name in effective_names:
			effective_keys[sp].add(key)
		if key not in planned_keys[sp]:
			additional_keys[sp].add(key)
	for sp in names_set:
		total = len(total_keys[sp])
		effective = len(effective_keys[sp])
		result[sp]["total_calls"] = total
		result[sp]["effective_calls"] = effective
		result[sp]["additional_calls"] = len(additional_keys[sp])
		result[sp]["strike_rate"] = round(effective * 100.0 / total, 1) if total else 0.0
	return result


def attendance_status(employee, date=None):
	empty = {
		"clocked_in": False,
		"last_log_type": None,
		"last_log_time": None,
		"today_in": None,
		"today_out": None,
		"today_logs": 0,
		"mock_today": False,
	}
	if not employee:
		return empty
	start, end = period_bounds(date or nowdate(), date or nowdate())
	logs = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee, "time": ["between", [start, end]]},
		fields=["name", "log_type", "time", "device_id", "custom_sfa_is_mock_location"],
		order_by="time asc",
		limit=100,
	)
	latest = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee},
		fields=["name", "log_type", "time"],
		order_by="time desc",
		limit=1,
	)
	clocked_in = bool(latest and latest[0].log_type == "IN")
	in_log = next((log for log in logs if log.log_type == "IN"), None)
	out_logs = [log for log in logs if log.log_type == "OUT"]
	return {
		"clocked_in": clocked_in,
		"last_log_type": latest[0].log_type if latest else None,
		"last_log_time": latest[0].time if latest else None,
		"today_in": in_log.time if in_log else None,
		"today_out": out_logs[-1].time if out_logs else None,
		"today_logs": len(logs),
		"mock_today": any(cint(log.custom_sfa_is_mock_location) for log in logs),
	}


def latest_consent(user):
	if not user:
		return None
	return frappe.db.get_value(
		"Location Consent",
		{"user": user},
		["name", "consent_given", "consent_version", "consented_at", "creation"],
		order_by="creation desc",
		as_dict=True,
	)


def _retention_days():
	value = frappe.db.get_single_value("SFA Settings", "location_retention_days")
	return max(cint(value) or 30, 1)


def latest_location(employee, retention_days=None, attendance=None):
	if not employee:
		return None
	if attendance is not None and not attendance.get("today_in"):
		return None
	retention_days = retention_days or _retention_days()
	cutoff = add_days(nowdate(), -retention_days)
	filters = {"employee": employee, "recorded_at": [">=", f"{cutoff} 00:00:00"]}
	if attendance is not None:
		window_start = attendance.get("today_in")
		window_end = attendance.get("today_out") or now_datetime()
		if window_start:
			filters["recorded_at"] = ["between", [str(window_start), str(window_end)]]
	return frappe.db.get_value(
		"Location Log",
		filters,
		[
			"name",
			"recorded_at",
			"latitude",
			"longitude",
			"accuracy",
			"speed",
			"is_mock_location",
			"device_id",
		],
		order_by="recorded_at desc",
		as_dict=True,
	)


def latest_sync(user):
	if not user:
		return None
	return frappe.db.get_value(
		"Sync Log",
		{"user": user},
		[
			"name",
			"sync_type",
			"status",
			"started_at",
			"finished_at",
			"device_id",
			"app_version",
			"total_records",
			"failed_records",
			"conflicts",
			"error_message",
		],
		order_by="creation desc",
		as_dict=True,
	)


def get_summary(from_date, to_date, sp_rows, companies=None):
	if companies is not None:
		sp_rows = _filter_sales_person_rows_by_company(sp_rows, companies)
	names = [row.name for row in sp_rows]
	sales = get_sales_breakdown(from_date, to_date, names, companies=companies)
	calls = get_call_metrics(from_date, to_date, names, companies=companies)
	retention = _retention_days()
	start, end = period_bounds(from_date, to_date)
	rows = []
	for sp_row in sp_rows:
		sp = sp_row.name
		info = sales_person_profile(sp_row)
		target = get_target_amount(sp, from_date, to_date)
		sale = sales[sp]
		actual = flt(sale["actual_amount"])
		achievement = round(actual * 100.0 / target, 1) if target else 0.0
		attendance = attendance_status(info["employee"])
		consent = latest_consent(info["user"])
		consent_given = bool(consent and consent.consent_given)
		location = latest_location(info["employee"], retention, attendance) if consent_given else None
		sync = latest_sync(info["user"])
		completed_visits = frappe.db.count(
			"Store Visit",
			_apply_company_filter(
				{
					"sales_person": sp,
					"status": "Completed",
					"checkin_time": ["between", [start, end]],
				},
				companies,
			),
		)
		row = {
			"sales_person": sp,
			"sales_person_name": sp_row.sales_person_name,
			"employee": info["employee"],
			"employee_name": info["employee_name"],
			"user": info["user"],
			"company": info["company"],
			"target_amount": target,
			"actual_amount": actual,
			"sales_invoice_amount": flt(sale["sales_invoice_amount"]),
			"order_unbilled_amount": flt(sale["order_unbilled_amount"]),
			"achievement_pct": achievement,
			"outstanding_amount": flt(sale["outstanding_amount"]),
			**calls[sp],
			"completed_visits": completed_visits,
			"attendance": attendance,
			"clocked_in": attendance["clocked_in"],
			"clocked_in_label": _("Hadir") if attendance["clocked_in"] else _("Belum absen"),
			"last_checkin": attendance["last_log_time"],
			"consent_given": consent_given,
			"latest_consent": consent,
			"last_location": location,
			"last_sync": sync,
		}
		rows.append(row)
	totals = {
		"target_amount": round(sum(row["target_amount"] for row in rows), 2),
		"actual_amount": round(sum(row["actual_amount"] for row in rows), 2),
		"sales_invoice_amount": round(sum(row["sales_invoice_amount"] for row in rows), 2),
		"order_unbilled_amount": round(sum(row["order_unbilled_amount"] for row in rows), 2),
		"outstanding_amount": round(sum(row["outstanding_amount"] for row in rows), 2),
		"target_calls": sum(row["target_calls"] for row in rows),
		"total_calls": sum(row["total_calls"] for row in rows),
		"additional_calls": sum(row["additional_calls"] for row in rows),
		"effective_calls": sum(row["effective_calls"] for row in rows),
		"completed_visits": sum(row["completed_visits"] for row in rows),
		"achievement_pct": 0.0,
		"strike_rate": 0.0,
	}
	if totals["target_amount"]:
		totals["achievement_pct"] = round(totals["actual_amount"] * 100.0 / totals["target_amount"], 1)
	if totals["total_calls"]:
		totals["strike_rate"] = round(totals["effective_calls"] * 100.0 / totals["total_calls"], 1)
	return {"rows": rows, "totals": totals}


def get_team_status(sp_rows):
	retention = _retention_days()
	start, end = period_bounds(nowdate(), nowdate())
	members = []
	for sp_row in sp_rows:
		info = sales_person_profile(sp_row)
		attendance = attendance_status(info["employee"])
		consent = latest_consent(info["user"])
		consent_given = bool(consent and consent.consent_given)
		location = latest_location(info["employee"], retention, attendance) if consent_given else None
		sync = latest_sync(info["user"])
		today_visits = frappe.get_all(
			"Store Visit",
			filters={"sales_person": sp_row.name, "checkin_time": ["between", [start, end]]},
			fields=[
				"name",
				"customer",
				"customer_name",
				"status",
				"checkin_time",
				"checkout_time",
				"geo_status",
			],
			order_by="checkin_time desc",
			limit=50,
		)
		members.append(
			{
				**info,
				"attendance": attendance,
				"clocked_in": attendance["clocked_in"],
				"consent_given": consent_given,
				"consent": consent,
				"last_location": location,
				"last_sync": sync,
				"today_visits_count": len(today_visits),
				"last_visit": today_visits[0] if today_visits else None,
				"today_visits": today_visits,
			}
		)
	return members


def get_visits(from_date, to_date, names, sales_person=None, limit=200):
	names = [name for name in names if not sales_person or name == sales_person]
	if not names:
		return []
	start, end = period_bounds(from_date, to_date)
	return frappe.get_all(
		"Store Visit",
		filters={"sales_person": ["in", names], "checkin_time": ["between", [start, end]]},
		fields=VISIT_ALERT_FIELDS,
		order_by="checkin_time desc",
		limit=min(max(cint(limit) or 200, 1), 500),
	)


def _visit_brief(row):
	return {
		"name": row.name,
		"status": row.status,
		"checkin_time": row.checkin_time,
		"checkout_time": row.checkout_time,
		"geo_status": row.geo_status,
		"checkin_distance_m": row.checkin_distance_m,
		"checkin_is_mock": cint(row.checkin_is_mock),
		"gps_status": row.gps_status,
		"duration_minutes": row.duration_minutes,
		"device_duration_minutes": row.device_duration_minutes,
		"has_order": cint(row.has_order),
		"no_order_reason": row.no_order_reason,
		"sales_order": row.sales_order,
		"sales_invoice": row.sales_invoice,
	}


def get_routes(from_date, to_date, names, sales_person=None):
	names_set = {name for name in names if not sales_person or name == sales_person}
	if not names_set:
		return []
	start_date = str(getdate(from_date))
	end_date = str(getdate(to_date))
	start_ts, end_ts = period_bounds(from_date, to_date)
	plans = frappe.get_all(
		"Route Plan",
		filters={
			"sales_person": ["in", list(names_set)],
			"week_start_date": ["<=", end_date],
			"week_end_date": [">=", start_date],
		},
		fields=["name", "sales_person", "week_start_date", "week_end_date", "week_of_month", "status"],
		limit=5000,
	)
	plan_map = {plan.name: plan for plan in plans}
	stops = []
	if plan_map:
		stops = frappe.get_all(
			"Route Plan Stop",
			filters={"parent": ["in", list(plan_map.keys())], "visit_date": ["between", [start_date, end_date]]},
			fields=["name", "parent", "customer", "customer_name", "sequence", "visit_date", "day_of_week", "status"],
			order_by="visit_date asc, sequence asc",
			limit=20000,
		)
	visits = frappe.get_all(
		"Store Visit",
		filters={
			"sales_person": ["in", list(names_set)],
			"checkin_time": ["between", [start_ts, end_ts]],
		},
		fields=VISIT_ALERT_FIELDS,
		order_by="checkin_time desc",
		limit=20000,
	)
	profile_names = {row.name: row.sales_person_name for row in _enabled_leaf_sales_persons(list(names_set))}
	visits_by_key = {}
	for visit in visits:
		key = (visit.sales_person, visit.customer, str(getdate(visit.checkin_time)))
		visits_by_key.setdefault(key, []).append(visit)

	def pick_visit(sp, customer, day):
		candidates = visits_by_key.get((sp, customer, day), [])
		if not candidates:
			return None
		for candidate in candidates:
			if candidate.status == "Completed":
				return candidate
		return candidates[0]

	groups = {}
	planned_keys = set()
	for stop in stops:
		plan = plan_map.get(stop.parent)
		if not plan:
			continue
		sp = plan.sales_person
		day = str(getdate(stop.visit_date))
		key = (sp, day)
		planned_keys.add((sp, stop.customer, day))
		group = groups.setdefault(
			key,
			{
				"route_plan": plan.name,
				"sales_person": sp,
				"sales_person_name": profile_names.get(sp) or sp,
				"visit_date": day,
				"week_of_month": plan.week_of_month,
				"stops": [],
				"additional_visits": [],
			},
		)
		visit = pick_visit(sp, stop.customer, day)
		group["stops"].append(
			{
				"name": stop.name,
				"sequence": stop.sequence,
				"customer": stop.customer,
				"customer_name": stop.customer_name,
				"planned_status": stop.status,
				"actual_status": visit.status if visit else "Missed",
				"visit": _visit_brief(visit) if visit else None,
			}
		)
	for visit in visits:
		sp = visit.sales_person
		day = str(getdate(visit.checkin_time))
		if (sp, visit.customer, day) in planned_keys:
			continue
		key = (sp, day)
		group = groups.setdefault(
			key,
			{
				"route_plan": None,
				"sales_person": sp,
				"sales_person_name": profile_names.get(sp) or sp,
				"visit_date": day,
				"week_of_month": None,
				"stops": [],
				"additional_visits": [],
			},
		)
		group["additional_visits"].append(
			{
				"customer": visit.customer,
				"customer_name": visit.customer_name,
				**_visit_brief(visit),
			}
		)
	result = []
	for group in groups.values():
		planned = len(group["stops"])
		visited = sum(1 for stop in group["stops"] if stop["visit"])
		completed = sum(
			1 for stop in group["stops"] if stop["visit"] and stop["visit"]["status"] == "Completed"
		)
		group["summary"] = {
			"planned": planned,
			"visited": visited,
			"completed": completed,
			"missed": planned - visited,
			"additional": len(group["additional_visits"]),
		}
		result.append(group)
	result.sort(key=lambda row: (row["visit_date"], row["sales_person_name"]), reverse=True)
	return result


def get_alerts(from_date, to_date, names, sales_person=None, companies=None):
	names_set = {name for name in names if not sales_person or name == sales_person}
	if companies is not None:
		allowed_rows = _filter_sales_person_rows_by_company(
			_enabled_leaf_sales_persons(list(names_set)), companies
		)
		names_set &= {row.name for row in allowed_rows}
	alerts = []
	counts = {
		"outside_radius": 0,
		"mock_location": 0,
		"gps_off": 0,
		"mock_attendance": 0,
		"stale_outlet": 0,
	}
	if not names_set:
		return {"alerts": alerts, "counts": counts}
	start_ts, end_ts = period_bounds(from_date, to_date)
	visits = frappe.get_all(
		"Store Visit",
		filters=_apply_company_filter(
			{
				"sales_person": ["in", list(names_set)],
				"checkin_time": ["between", [start_ts, end_ts]],
			},
			companies,
		),
		fields=VISIT_ALERT_FIELDS,
		order_by="checkin_time desc",
		limit=10000,
	)
	profile_names = {row.name: row.sales_person_name for row in _enabled_leaf_sales_persons(list(names_set))}
	for visit in visits:
		base = {
			"sales_person": visit.sales_person,
			"sales_person_name": profile_names.get(visit.sales_person) or visit.sales_person,
			"employee": visit.employee,
			"customer": visit.customer,
			"customer_name": visit.customer_name,
			"visit": visit.name,
			"date": str(getdate(visit.checkin_time)),
			"time": visit.checkin_time,
			"latitude": visit.checkin_latitude,
			"longitude": visit.checkin_longitude,
		}
		if visit.geo_status == "Outside Radius":
			counts["outside_radius"] += 1
			alerts.append(
				{
					**base,
					"type": "visit",
					"code": "outside_radius",
					"severity": "warning",
					"message": _("Check-in di luar radius outlet ({0} m).").format(
						flt(visit.checkin_distance_m)
					),
					"distance_m": visit.checkin_distance_m,
				}
			)
		if cint(visit.checkin_is_mock) or cint(visit.checkout_is_mock):
			counts["mock_location"] += 1
			alerts.append(
				{
					**base,
					"type": "visit",
					"code": "mock_location",
					"severity": "high",
					"message": _("Mock location terdeteksi pada kunjungan."),
				}
			)
		gps_status = (visit.gps_status or "").strip()
		if gps_status and gps_status.lower() not in ("on", "ok"):
			counts["gps_off"] += 1
			alerts.append(
				{
					**base,
					"type": "visit",
					"code": "gps_off",
					"severity": "warning",
					"message": _("GPS tidak aktif saat check-in ({0}).").format(gps_status),
					"gps_status": gps_status,
				}
			)

	employees = []
	for sp_row in _enabled_leaf_sales_persons(list(names_set)):
		if sp_row.employee:
			employees.append(sp_row.employee)
	if employees:
		attendance_filters = {
			"employee": ["in", employees],
			"custom_sfa_is_mock_location": 1,
			"time": ["between", [start_ts, end_ts]],
		}
		if companies is not None and frappe.get_meta("Employee Checkin").has_field("company"):
			attendance_filters = _apply_company_filter(attendance_filters, companies)
		attendance_alerts = frappe.get_all(
			"Employee Checkin",
			filters=attendance_filters,
			fields=["name", "employee", "log_type", "time", "custom_sfa_sales_person"],
			order_by="time desc",
			limit=1000,
		)
		for log in attendance_alerts:
			counts["mock_attendance"] += 1
			sp = log.custom_sfa_sales_person
			alerts.append(
				{
					"type": "attendance",
					"code": "mock_attendance",
					"severity": "high",
					"sales_person": sp,
					"sales_person_name": profile_names.get(sp) or sp,
					"employee": log.employee,
					"checkin": log.name,
					"date": str(getdate(log.time)),
					"time": log.time,
					"message": _("Mock location terdeteksi pada absensi {0}.").format(log.log_type),
				}
			)

	# Outlet yang lama tidak dikunjungi
	customer_names = parents_for_sales_persons("Customer", list(names_set))
	customers = frappe.get_all(
		"Customer",
		filters={"disabled": 0, "name": scoped_name_filter(customer_names)},
		fields=[
			"name",
			"customer_name",
			"territory",
			"custom_sfa_visit_frequency",
			"custom_sfa_latitude",
			"custom_sfa_longitude",
		],
		limit=2000,
	)
	attach_sales_person("Customer", customers)
	if customers:
		last_visits = {}
		for visit in frappe.get_all(
			"Store Visit",
			filters=_apply_company_filter(
				{
					"status": "Completed",
					"sales_person": ["in", list(names_set)],
					"customer": ["in", [customer.name for customer in customers]],
				},
				companies,
			),
			fields=["customer", "sales_person", "checkin_time"],
			order_by="checkin_time desc",
			limit=20000,
		):
			key = (visit.customer, visit.sales_person)
			if key not in last_visits:
				last_visits[key] = getdate(visit.checkin_time)
		today = getdate(nowdate())
		for customer in customers:
			frequency = customer.custom_sfa_visit_frequency
			interval_days = FREQUENCY_DAYS.get(frequency, 7)
			last_date = last_visits.get((customer.name, customer.sales_person))
			days_since = (today - last_date).days if last_date else None
			if last_date and days_since <= interval_days:
				continue
			counts["stale_outlet"] += 1
			sp = customer.sales_person
			alerts.append(
				{
					"type": "outlet",
					"code": "stale_outlet",
					"severity": "info",
					"sales_person": sp,
					"sales_person_name": profile_names.get(sp) or sp,
					"customer": customer.name,
					"customer_name": customer.customer_name,
					"territory": customer.territory,
					"visit_frequency": frequency,
					"interval_days": interval_days,
					"last_visit_date": str(last_date) if last_date else None,
					"days_since_last_visit": days_since,
					"never_visited": last_date is None,
					"latitude": customer.custom_sfa_latitude,
					"longitude": customer.custom_sfa_longitude,
					"date": str(today),
					"message": _("Outlet belum pernah dikunjungi.")
					if not last_date
					else _("Outlet terakhir dikunjungi {0} hari lalu (frekuensi {1}).").format(
						days_since, frequency or "-"
					),
				}
			)
	alerts.sort(key=lambda row: (row.get("severity") != "high", str(row.get("date") or ""), str(row.get("time") or "")), reverse=False)
	return {"alerts": alerts[:300], "counts": counts}


def get_location_tracks(date=None, sp_rows=None, names=None):
	target_date = getdate(date or nowdate())
	retention = _retention_days()
	cutoff = getdate(add_days(nowdate(), -retention))
	sp_rows = sp_rows or _enabled_leaf_sales_persons(names)
	members = []
	for sp_row in sp_rows:
		info = sales_person_profile(sp_row)
		consent = latest_consent(info["user"])
		consent_given = bool(consent and consent.consent_given)
		attendance = attendance_status(info["employee"], target_date)
		points = []
		if (
			consent_given
			and info["employee"]
			and target_date >= cutoff
			and attendance.get("today_in")
		):
			start_dt = get_datetime(attendance["today_in"])
			if attendance.get("today_out"):
				end_dt = get_datetime(attendance["today_out"])
			else:
				end_dt = datetime.combine(target_date, datetime.max.time())
				if target_date == getdate(nowdate()):
					end_dt = min(end_dt, now_datetime())
			points = frappe.get_all(
				"Location Log",
				filters={
					"employee": info["employee"],
					"recorded_at": ["between", [start_dt, end_dt]],
				},
				fields=[
					"name",
					"recorded_at",
					"latitude",
					"longitude",
					"accuracy",
					"speed",
					"is_mock_location",
					"battery_level",
					"device_id",
				],
				order_by="recorded_at asc",
				limit=2000,
			)
		members.append(
			{
				**info,
				"date": str(target_date),
				"consent_given": consent_given,
				"consent": consent,
				"attendance": attendance,
				"points": points,
				"point_count": len(points),
				"last_point": points[-1] if points else None,
				"tracking_window": "absen masuk - absen pulang",
			}
		)
	return {
		"date": str(target_date),
		"retention_days": retention,
		"retention_cutoff": str(cutoff),
		"members": members,
	}


def get_dashboard(ctx, period="today", from_date=None, to_date=None):
	resolved = resolve_period(period, from_date, to_date)
	start = resolved["from_date"]
	end = resolved["to_date"]
	sp = ctx.get("sales_person")
	if sp:
		sp_rows = _enabled_leaf_sales_persons([sp])
		summary = get_summary(start, end, sp_rows)
		row = summary["rows"][0] if summary["rows"] else None
		sales = get_sales_breakdown(start, end, [sp])[sp]
		trend = []
		day = start
		while day <= end and len(trend) < 120:
			day_key = str(day)
			trend.append({"date": day_key, "amount": flt(sales["daily"].get(day_key))})
			day += timedelta(days=1)
		recent_visits = frappe.get_all(
			"Store Visit",
			filters={"sales_person": sp},
			fields=VISIT_ALERT_FIELDS,
			order_by="checkin_time desc",
			limit=5,
		)
		recent_order_names = parents_for_sales_persons("Sales Order", [sp])
		recent_orders = frappe.get_all(
			"Sales Order",
			filters={"name": scoped_name_filter(recent_order_names)},
			fields=existing_fields(
				"Sales Order",
				[
					"name",
					"customer",
					"customer_name",
					"status",
					"workflow_state",
					"docstatus",
					"transaction_date",
					"grand_total",
					"currency",
					"custom_sfa_uuid",
				],
			),
			order_by="modified desc",
			limit=5,
		)
		attach_sales_person("Sales Order", recent_orders)
		return {
			"period": {
				"period": resolved["period"],
				"from_date": str(start),
				"to_date": str(end),
			},
			"sales_person": row,
			"summary": row,
			"trend": trend,
			"recent_visits": recent_visits,
			"recent_orders": recent_orders,
			"attendance": row["attendance"] if row else attendance_status(ctx.get("employee", {}).get("name") if ctx.get("employee") else None),
			"calls": {
				"target_calls": row["target_calls"] if row else 0,
				"total_calls": row["total_calls"] if row else 0,
				"additional_calls": row["additional_calls"] if row else 0,
				"effective_calls": row["effective_calls"] if row else 0,
				"strike_rate": row["strike_rate"] if row else 0.0,
			},
			"outstanding": {
				"amount": row["outstanding_amount"] if row else 0.0,
			},
			"server_time": frappe.utils.now_datetime(),
		}

	# Manajer tanpa Sales Person: tampilkan agregat tim sesuai scope.
	scope = resolve_scope_sales_persons(None)
	if not scope["rows"]:
		frappe.throw(_("Dashboard pribadi memerlukan data Sales Person."), frappe.PermissionError)
	summary = get_summary(start, end, scope["rows"])
	return {
		"period": {
			"period": resolved["period"],
			"from_date": str(start),
			"to_date": str(end),
		},
		"sales_person": None,
		"summary": None,
		"team_summary": summary["rows"],
		"totals": summary["totals"],
		"trend": [],
		"recent_visits": [],
		"recent_orders": [],
		"attendance": None,
		"calls": {
			"target_calls": summary["totals"]["target_calls"],
			"total_calls": summary["totals"]["total_calls"],
			"additional_calls": summary["totals"]["additional_calls"],
			"effective_calls": summary["totals"]["effective_calls"],
			"strike_rate": summary["totals"]["strike_rate"],
		},
		"outstanding": {"amount": summary["totals"]["outstanding_amount"]},
		"server_time": frappe.utils.now_datetime(),
	}


def report_sales_performance(filters=None):
	filters = filters or {}
	require_roles(("Sales Manager", "System Manager"))
	companies = resolve_report_company_filter(filters.get("company"))
	names = resolve_report_sales_person_filter(filters.get("sales_person"))
	sp_rows = _enabled_leaf_sales_persons(names)
	resolved = resolve_period(
		"month", from_date=filters.get("from_date"), to_date=filters.get("to_date")
	)
	summary = get_summary(
		resolved["from_date"], resolved["to_date"], sp_rows, companies=companies
	)
	columns = [
		{"label": _("Sales Person"), "fieldname": "sales_person", "fieldtype": "Link", "options": "Sales Person", "width": 180},
		{"label": _("Nama"), "fieldname": "sales_person_name", "fieldtype": "Data", "width": 170},
		{"label": _("Target Omset"), "fieldname": "target_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Capaian Omset"), "fieldname": "actual_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Capaian %"), "fieldname": "achievement_pct", "fieldtype": "Percent", "width": 100},
		{"label": _("Penjualan Invoice"), "fieldname": "sales_invoice_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("SO Belum Tertagih"), "fieldname": "order_unbilled_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Target Call"), "fieldname": "target_calls", "fieldtype": "Int", "width": 100},
		{"label": _("Total Call"), "fieldname": "total_calls", "fieldtype": "Int", "width": 100},
		{"label": _("Additional Call"), "fieldname": "additional_calls", "fieldtype": "Int", "width": 110},
		{"label": _("Effective Call"), "fieldname": "effective_calls", "fieldtype": "Int", "width": 110},
		{"label": _("Strike Rate %"), "fieldname": "strike_rate", "fieldtype": "Percent", "width": 110},
		{"label": _("Piutang"), "fieldname": "outstanding_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Kunjungan Selesai"), "fieldname": "completed_visits", "fieldtype": "Int", "width": 120},
		{"label": _("Absensi"), "fieldname": "clocked_in_label", "fieldtype": "Data", "width": 110},
	]
	data = []
	for row in summary["rows"]:
		data.append(
			[
				row["sales_person"],
				row["sales_person_name"],
				row["target_amount"],
				row["actual_amount"],
				row["achievement_pct"],
				row["sales_invoice_amount"],
				row["order_unbilled_amount"],
				row["target_calls"],
				row["total_calls"],
				row["additional_calls"],
				row["effective_calls"],
				row["strike_rate"],
				row["outstanding_amount"],
				row["completed_visits"],
				row["clocked_in_label"],
			]
		)
	totals = summary["totals"]
	chart = {
		"data": {
			"labels": [row["sales_person_name"] for row in summary["rows"]],
			"datasets": [
				{"name": _("Target"), "values": [row["target_amount"] for row in summary["rows"]]},
				{"name": _("Capaian"), "values": [row["actual_amount"] for row in summary["rows"]]},
			],
		},
		"type": "bar",
		"fieldtype": "Currency",
	}
	report_summary = [
		{"label": _("Total Target"), "value": totals["target_amount"], "datatype": "Currency"},
		{"label": _("Total Capaian"), "value": totals["actual_amount"], "datatype": "Currency"},
		{"label": _("Capaian %"), "value": totals["achievement_pct"], "datatype": "Percent"},
		{"label": _("Total Call"), "value": totals["total_calls"], "datatype": "Int"},
		{"label": _("Effective Call"), "value": totals["effective_calls"], "datatype": "Int"},
		{"label": _("Strike Rate %"), "value": totals["strike_rate"], "datatype": "Percent"},
	]
	return columns, data, None, chart, report_summary


def report_supervision_alerts(filters=None):
	filters = filters or {}
	require_roles(("Sales Manager", "System Manager"))
	companies = resolve_report_company_filter(filters.get("company"))
	names = resolve_report_sales_person_filter(filters.get("sales_person"))
	resolved = resolve_period(
		"month", from_date=filters.get("from_date"), to_date=filters.get("to_date")
	)
	result = get_alerts(
		resolved["from_date"],
		resolved["to_date"],
		names,
		sales_person=filters.get("sales_person"),
		companies=companies,
	)
	columns = [
		{"label": _("Tanggal"), "fieldname": "date", "fieldtype": "Date", "width": 100},
		{"label": _("Tipe"), "fieldname": "type", "fieldtype": "Data", "width": 90},
		{"label": _("Kode"), "fieldname": "code", "fieldtype": "Data", "width": 150},
		{"label": _("Severity"), "fieldname": "severity", "fieldtype": "Data", "width": 90},
		{"label": _("Sales Person"), "fieldname": "sales_person_name", "fieldtype": "Data", "width": 160},
		{"label": _("Outlet"), "fieldname": "customer_name", "fieldtype": "Data", "width": 180},
		{"label": _("Referensi"), "fieldname": "reference", "fieldtype": "Data", "width": 150},
		{"label": _("Pesan"), "fieldname": "message", "fieldtype": "Data", "width": 320},
	]
	data = []
	for alert in result["alerts"]:
		data.append(
			[
				alert.get("date"),
				alert.get("type"),
				alert.get("code"),
				alert.get("severity"),
				alert.get("sales_person_name"),
				alert.get("customer_name"),
				alert.get("visit") or alert.get("checkin") or alert.get("customer"),
				alert.get("message"),
			]
		)
	counts = result["counts"]
	report_summary = [
		{"label": _("Total Alert"), "value": len(result["alerts"]), "datatype": "Int"},
		{"label": _("Luar Radius"), "value": counts["outside_radius"], "datatype": "Int"},
		{"label": _("Mock Location"), "value": counts["mock_location"] + counts["mock_attendance"], "datatype": "Int"},
		{"label": _("GPS Mati"), "value": counts["gps_off"], "datatype": "Int"},
		{"label": _("Outlet Tidak Dikunjungi"), "value": counts["stale_outlet"], "datatype": "Int"},
	]
	return columns, data, None, None, report_summary
