import frappe
from frappe.utils import flt, get_datetime

from sfa_mobile.utils.geo import has_coordinates, haversine_meters


def latest_attendance(employee, upto=None):
	if not employee:
		return None
	filters = {"employee": employee}
	if upto:
		filters["time"] = ["<=", get_datetime(upto)]
	return frappe.db.get_value(
		"Employee Checkin",
		filters,
		["name", "log_type", "time"],
		order_by="time desc",
		as_dict=True,
	)


def is_clocked_in(employee):
	last = latest_attendance(employee)
	return bool(last and last.log_type == "IN")


def is_within_attendance_window(employee, dt):
	"""True when the latest Employee Checkin at or before dt is an IN."""
	if not employee or not dt:
		return False
	last = latest_attendance(employee, upto=dt)
	return bool(last and last.log_type == "IN")


def has_location_consent(user=None):
	user = user or frappe.session.user
	latest = frappe.db.get_value(
		"Location Consent",
		{"user": user},
		["consent_given"],
		order_by="creation desc",
		as_dict=True,
	)
	return bool(latest and latest.consent_given)


def evaluate_attendance_radius(employee, log_time, latitude, longitude, settings=None):
	"""Evaluasi radius absensi berdasarkan Shift Location/Assignment HRMS."""
	from sfa_mobile.utils.hrms import resolve_attendance_shift_location

	settings = settings or frappe.get_cached_doc("SFA Settings")
	action = (settings.get("attendance_radius_action") or "Block").strip().lower()
	location = resolve_attendance_shift_location(employee, log_time)
	if not location:
		return {"configured": False, "exempt": False, "outside": False, "action": action}
	if location.get("exempt"):
		return {"configured": False, "exempt": True, "outside": False, "action": action}
	radius = flt(location.get("checkin_radius"))
	if radius <= 0 or not has_coordinates(location.get("latitude"), location.get("longitude")):
		return {
			"configured": False,
			"exempt": False,
			"outside": False,
			"action": action,
			"shift_location": location.get("name"),
			"radius_m": radius,
		}
	distance = haversine_meters(
		location.get("latitude"), location.get("longitude"), latitude, longitude
	)
	if distance is None:
		return {"configured": False, "exempt": False, "outside": False, "action": action}
	return {
		"configured": True,
		"exempt": False,
		"outside": distance > radius,
		"action": action,
		"shift_location": location.get("name"),
		"radius_m": radius,
		"distance_m": round(distance, 1),
	}
