import frappe
from frappe.utils import cint, get_datetime, get_first_day, get_last_day, getdate, now_datetime

from sfa_mobile.api.v1.common import as_bool, get_user_context, server_time
from sfa_mobile.utils.attendance import is_clocked_in, latest_attendance
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.geo import validate_coordinates
from sfa_mobile.utils.hrms import ensure_shift_assignment
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.queue_actions import guard_queue_decision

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
		"custom_sfa_uuid": doc.get("custom_sfa_uuid"),
		"custom_sfa_photo": doc.get("custom_sfa_photo"),
		"custom_sfa_outside_radius": cint(doc.get("custom_sfa_outside_radius")),
		"outside_radius": cint(doc.get("custom_sfa_outside_radius")),
		"custom_sfa_device_time": doc.get("custom_sfa_device_time"),
		"custom_sfa_server_time": doc.get("custom_sfa_server_time"),
		"custom_sfa_time_skew_seconds": doc.get("custom_sfa_time_skew_seconds"),
		"custom_sfa_time_skew_flagged": cint(doc.get("custom_sfa_time_skew_flagged")),
		"custom_sfa_late_sync": cint(doc.get("custom_sfa_late_sync")),
		"custom_sfa_review_required": cint(doc.get("custom_sfa_review_required")),
		"custom_sfa_review_reasons": doc.get("custom_sfa_review_reasons"),
		"shift": doc.get("shift"),
		"offshift": cint(doc.get("offshift")),
	}


def _existing_by_uuid(uuid_value, employee):
	if not uuid_value:
		return None
	name = frappe.db.get_value(
		"Employee Checkin", {"custom_sfa_uuid": str(uuid_value)}, "name"
	)
	if not name:
		return None
	doc = frappe.get_doc("Employee Checkin", name)
	if doc.employee != employee:
		frappe.throw("Absensi ini milik pengguna lain.", frappe.PermissionError)
	doc.check_permission("read")
	return exists(_checkin_dict(doc))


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
		fields=["name", "log_type", "time", "device_id", "custom_sfa_uuid"],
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
@guard_queue_decision("attendance_checkin")
def checkin(
	latitude=None,
	longitude=None,
	accuracy=None,
	device_id=None,
	device_time=None,
	is_mock_location=0,
	gps_status=None,
	uuid=None,
	photo=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	existing = _existing_by_uuid(uuid, employee)
	if existing:
		return existing
	if is_clocked_in(employee):
		frappe.throw("Anda sudah absen masuk. Silakan absen pulang terlebih dahulu.")
	lat, lng = validate_coordinates(latitude, longitude)
	log_time = parse_client_datetime(device_time) or now_datetime()
	ensure_shift_assignment(
		employee, company=ctx.get("company"), start_date=getdate(log_time)
	)
	doc = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": employee,
			"log_type": "IN",
			"time": log_time,
			"device_id": device_id,
			"latitude": lat,
			"longitude": lng,
			"custom_sfa_accuracy": accuracy,
			"custom_sfa_is_mock_location": cint(as_bool(is_mock_location)),
			"custom_sfa_uuid": str(uuid) if uuid else None,
			"custom_sfa_photo": photo,
		}
	)
	doc.flags.ignore_permlevel_for_fields = ["time"]
	doc.insert()
	return success(_checkin_dict(doc))


@frappe.whitelist()
@guard_queue_decision("attendance_checkout")
def checkout(
	latitude=None,
	longitude=None,
	accuracy=None,
	device_id=None,
	device_time=None,
	is_mock_location=0,
	gps_status=None,
	uuid=None,
	photo=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	employee = ctx["employee"].name
	existing = _existing_by_uuid(uuid, employee)
	if existing:
		return existing
	if not is_clocked_in(employee):
		frappe.throw("Anda belum absen masuk.")
	lat, lng = validate_coordinates(latitude, longitude)
	log_time = parse_client_datetime(device_time) or now_datetime()
	ensure_shift_assignment(
		employee, company=ctx.get("company"), start_date=getdate(log_time)
	)
	doc = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": employee,
			"log_type": "OUT",
			"time": log_time,
			"device_id": device_id,
			"latitude": lat,
			"longitude": lng,
			"custom_sfa_accuracy": accuracy,
			"custom_sfa_is_mock_location": cint(as_bool(is_mock_location)),
			"custom_sfa_uuid": str(uuid) if uuid else None,
			"custom_sfa_photo": photo,
		}
	)
	doc.flags.ignore_permlevel_for_fields = ["time"]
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
			"custom_sfa_uuid",
			"custom_sfa_photo",
			"custom_sfa_outside_radius",
			"custom_sfa_device_time",
			"custom_sfa_server_time",
			"custom_sfa_time_skew_seconds",
			"custom_sfa_time_skew_flagged",
			"custom_sfa_late_sync",
			"custom_sfa_review_required",
			"custom_sfa_review_reasons",
		],
		order_by="time desc",
		limit=limit,
	)
	return success(logs)
