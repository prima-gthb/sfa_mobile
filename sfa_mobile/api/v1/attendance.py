import frappe
from frappe.utils import cint, get_datetime, get_first_day, get_last_day, now_datetime

from sfa_mobile.api.v1.common import as_bool, get_user_context, server_time
from sfa_mobile.utils.attendance import is_clocked_in, latest_attendance
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.geo import validate_coordinates
from sfa_mobile.utils.response import exists, success

FIELD_ROLES = ("Sales User", "Canvasser")


def _checkin_dict(doc):
	return {
		"name": doc.name,
		"employee": doc.employee,
		"log_type": doc.log_type,
		"time": doc.time,
		"device_id": doc.device_id,
		"latitude": doc.latitude,
		"longitude": doc.longitude,
		"custom_sfa_accuracy": doc.get("custom_sfa_accuracy"),
		"custom_sfa_is_mock_location": doc.get("custom_sfa_is_mock_location"),
		"custom_sfa_sales_person": doc.get("custom_sfa_sales_person"),
	}


@frappe.whitelist()
def status():
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	last = latest_attendance(employee)
	today = frappe.utils.getdate()
	logs = frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": employee,
			"time": ["between", [f"{today} 00:00:00", f"{today} 23:59:59"]],
		},
		fields=["name", "log_type", "time", "device_id"],
		order_by="time asc",
	)
	return success(
		{
			"employee": ctx["employee"],
			"clocked_in": bool(last and last.log_type == "IN"),
			"last_log": last,
			"today_logs": logs,
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def checkin(
	latitude=None,
	longitude=None,
	accuracy=None,
	device_id=None,
	device_time=None,
	is_mock_location=0,
	gps_status=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	if is_clocked_in(employee):
		frappe.throw("Anda sudah absen masuk. Silakan absen pulang terlebih dahulu.")
	lat, lng = validate_coordinates(latitude, longitude)
	doc = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": employee,
			"log_type": "IN",
			"time": now_datetime(),
			"device_id": device_id,
			"latitude": lat,
			"longitude": lng,
			"custom_sfa_accuracy": accuracy,
			"custom_sfa_is_mock_location": cint(as_bool(is_mock_location)),
		}
	)
	doc.insert()
	return success(_checkin_dict(doc))


@frappe.whitelist()
def checkout(
	latitude=None,
	longitude=None,
	accuracy=None,
	device_id=None,
	device_time=None,
	is_mock_location=0,
	gps_status=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	if not is_clocked_in(employee):
		frappe.throw("Anda belum absen masuk.")
	lat, lng = validate_coordinates(latitude, longitude)
	doc = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": employee,
			"log_type": "OUT",
			"time": now_datetime(),
			"device_id": device_id,
			"latitude": lat,
			"longitude": lng,
			"custom_sfa_accuracy": accuracy,
			"custom_sfa_is_mock_location": cint(as_bool(is_mock_location)),
		}
	)
	doc.insert()
	return success(_checkin_dict(doc))


@frappe.whitelist()
def history(limit=30):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	limit = min(max(cint(limit) or 30, 1), 200)
	logs = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee},
		fields=[
			"name",
			"log_type",
			"time",
			"device_id",
			"latitude",
			"longitude",
			"custom_sfa_accuracy",
			"custom_sfa_is_mock_location",
		],
		order_by="time desc",
		limit=limit,
	)
	return success(logs)
