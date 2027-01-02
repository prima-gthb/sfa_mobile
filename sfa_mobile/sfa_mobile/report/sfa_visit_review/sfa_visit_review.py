import frappe
from frappe import _
from frappe.utils import cint

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.supervision import (
	period_bounds,
	resolve_period,
	resolve_report_company_filter,
	resolve_scope_sales_persons,
)


def execute(filters=None):
	filters = filters or {}
	require_roles(("Sales Manager", "System Manager"))
	scope = resolve_scope_sales_persons(filters.get("sales_person"))
	companies = resolve_report_company_filter(filters.get("company"))
	resolved = resolve_period(
		"month", from_date=filters.get("from_date"), to_date=filters.get("to_date")
	)
	names = scope["names"]
	if not names:
		return _empty_result()
	start_ts, end_ts = period_bounds(resolved["from_date"], resolved["to_date"])
	query_filters = {
		"sales_person": ["in", names],
		"review_required": 1,
		"checkin_time": ["between", [start_ts, end_ts]],
	}
	if companies is not None:
		query_filters["company"] = ["in", companies]
	rows = frappe.get_all(
		"Store Visit",
		filters=query_filters,
		fields=[
			"name",
			"sales_person",
			"customer",
			"customer_name",
			"status",
			"geo_status",
			"checkin_time",
			"checkout_time",
			"checkin_distance_m",
			"checkout_distance_m",
			"checkin_is_mock",
			"checkout_is_mock",
			"checkin_time_skew_seconds",
			"checkin_late_sync",
			"checkout_time_skew_seconds",
			"checkout_late_sync",
			"duration_minutes",
			"device_duration_minutes",
			"review_reasons",
		],
		order_by="checkin_time desc",
		limit=5000,
	)
	columns = [
		{"label": _("Tanggal"), "fieldname": "date", "fieldtype": "Date", "width": 100},
		{"label": _("Kunjungan"), "fieldname": "visit", "fieldtype": "Link", "options": "Store Visit", "width": 150},
		{"label": _("Sales Person"), "fieldname": "sales_person", "fieldtype": "Link", "options": "Sales Person", "width": 170},
		{"label": _("Outlet"), "fieldname": "customer_name", "fieldtype": "Data", "width": 190},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{"label": _("Status GPS"), "fieldname": "geo_status", "fieldtype": "Data", "width": 120},
		{"label": _("Jarak Check-in (m)"), "fieldname": "checkin_distance_m", "fieldtype": "Float", "width": 130},
		{"label": _("Jarak Check-out (m)"), "fieldname": "checkout_distance_m", "fieldtype": "Float", "width": 130},
		{"label": _("Selisih Waktu (s)"), "fieldname": "time_skew", "fieldtype": "Int", "width": 130},
		{"label": _("Durasi Server (menit)"), "fieldname": "duration_minutes", "fieldtype": "Int", "width": 140},
		{"label": _("Durasi Perangkat (menit)"), "fieldname": "device_duration_minutes", "fieldtype": "Int", "width": 150},
		{"label": _("Alasan Review"), "fieldname": "review_reasons", "fieldtype": "Data", "width": 320},
	]
	data = []
	counts = {
		"outside_radius": 0,
		"no_coordinates": 0,
		"mock_location": 0,
		"time_skew": 0,
		"late_sync": 0,
		"duration_mismatch": 0,
	}
	for row in rows:
		reasons = [part.strip() for part in (row.review_reasons or "").split(",") if part.strip()]
		if "outside_radius" in reasons:
			counts["outside_radius"] += 1
		if "no_coordinates" in reasons:
			counts["no_coordinates"] += 1
		if "mock_location" in reasons or cint(row.checkin_is_mock) or cint(row.checkout_is_mock):
			counts["mock_location"] += 1
		if any(reason.endswith("time_skew") for reason in reasons):
			counts["time_skew"] += 1
		if any(reason.endswith("late_sync") for reason in reasons):
			counts["late_sync"] += 1
		if "duration_mismatch" in reasons:
			counts["duration_mismatch"] += 1
		time_skew = row.checkin_time_skew_seconds
		if time_skew is None or (
			row.checkout_time_skew_seconds is not None
			and abs(row.checkout_time_skew_seconds) > abs(time_skew)
		):
			time_skew = row.checkout_time_skew_seconds
		data.append(
			[
				row.checkin_time,
				row.name,
				row.sales_person,
				row.customer_name or row.customer,
				row.status,
				row.geo_status,
				row.checkin_distance_m,
				row.checkout_distance_m,
				time_skew,
				row.duration_minutes,
				row.device_duration_minutes,
				row.review_reasons,
			]
		)
	report_summary = [
		{"label": _("Total Review"), "value": len(data), "datatype": "Int"},
		{"label": _("Luar Radius"), "value": counts["outside_radius"], "datatype": "Int"},
		{"label": _("Tanpa Koordinat"), "value": counts["no_coordinates"], "datatype": "Int"},
		{"label": _("Mock Location"), "value": counts["mock_location"], "datatype": "Int"},
		{"label": _("Selisih Waktu"), "value": counts["time_skew"], "datatype": "Int"},
		{"label": _("Sinkron Terlambat"), "value": counts["late_sync"], "datatype": "Int"},
		{"label": _("Selisih Durasi"), "value": counts["duration_mismatch"], "datatype": "Int"},
	]
	return columns, data, None, None, report_summary


def _empty_result():
	columns = [
		{"label": _("Tanggal"), "fieldname": "date", "fieldtype": "Date", "width": 100},
		{"label": _("Kunjungan"), "fieldname": "visit", "fieldtype": "Link", "options": "Store Visit", "width": 150},
		{"label": _("Alasan Review"), "fieldname": "review_reasons", "fieldtype": "Data", "width": 320},
	]
	return columns, [], None, None, [{"label": _("Total Review"), "value": 0, "datatype": "Int"}]
