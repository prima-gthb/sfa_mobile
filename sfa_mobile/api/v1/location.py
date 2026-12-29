import frappe
from frappe.utils import cint, now_datetime

from sfa_mobile.api.v1.common import as_bool, get_user_context, parse_json, server_time
from sfa_mobile.utils.attendance import has_location_consent
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.geo import validate_coordinates
from sfa_mobile.utils.response import success

FIELD_ROLES = ("Sales User", "Canvasser")


@frappe.whitelist()
def consent_status():
	require_roles(FIELD_ROLES)
	latest = frappe.get_list(
		"Location Consent",
		filters={"user": frappe.session.user},
		fields=["name", "consent_given", "consent_version", "consented_at", "creation"],
		order_by="creation desc",
		limit_page_length=1,
	)
	return success(
		{
			"consent_given": bool(latest and latest[0].consent_given),
			"latest": latest[0] if latest else None,
			"required": cint(frappe.db.get_single_value("SFA Settings", "require_location_consent") or 0),
		}
	)


@frappe.whitelist()
def give_consent(consent_given=1, consent_version="v1", notes=None):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	doc = frappe.get_doc(
		{
			"doctype": "Location Consent",
			"consent_given": cint(as_bool(consent_given)),
			"consent_version": consent_version,
			"notes": notes,
		}
	)
	doc.insert()
	return success(
		{
			"name": doc.name,
			"consent_given": doc.consent_given,
			"consent_version": doc.consent_version,
			"consented_at": doc.consented_at,
			"employee": ctx["employee"].name,
		}
	)


@frappe.whitelist()
def push(points):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True)
	settings = frappe.get_cached_doc("SFA Settings")

	if settings.require_location_consent and not has_location_consent():
		frappe.throw("Persetujuan pelacakan lokasi belum diberikan.", frappe.PermissionError)

	points = parse_json(points, [])
	if not isinstance(points, list):
		frappe.throw("points harus berupa list.", frappe.ValidationError)
	batch_size = int(settings.location_batch_size or 50)
	if len(points) > batch_size:
		frappe.throw(f"Maksimal {batch_size} titik per batch.", frappe.ValidationError)

	created = 0
	exists_count = 0
	rejected = []
	results = []

	for index, point in enumerate(points):
		if not isinstance(point, dict):
			rejected.append({"index": index, "error": "Point harus berupa object."})
			continue
		point_uuid = point.get("point_uuid")
		if not point_uuid:
			rejected.append({"index": index, "error": "point_uuid wajib diisi."})
			continue
		existing = frappe.db.get_value("Location Log", {"point_uuid": point_uuid}, "name")
		if existing:
			exists_count += 1
			results.append({"point_uuid": point_uuid, "status": "exists", "name": existing})
			continue
		try:
			lat, lng = validate_coordinates(point.get("latitude"), point.get("longitude"))
			recorded_at = parse_client_datetime(point.get("recorded_at")) or now_datetime()
		except Exception as e:
			rejected.append({"index": index, "point_uuid": point_uuid, "error": str(e)})
			continue

		save_point = f"sfa_ll_{index}"
		frappe.db.savepoint(save_point)
		try:
			doc = frappe.get_doc(
				{
					"doctype": "Location Log",
					"point_uuid": str(point_uuid),
					"user": frappe.session.user,
					"employee": ctx["employee"].name,
					"sales_person": ctx["sales_person"],
					"recorded_at": recorded_at,
					"server_time": now_datetime(),
					"latitude": lat,
					"longitude": lng,
					"accuracy": point.get("accuracy"),
					"speed": point.get("speed"),
					"is_mock_location": cint(as_bool(point.get("is_mock_location", 0))),
					"battery_level": point.get("battery_level"),
					"device_id": point.get("device_id"),
				}
			)
			doc.insert()
			created += 1
			results.append({"point_uuid": point_uuid, "status": "created", "name": doc.name})
		except Exception as e:
			frappe.db.rollback(save_point=save_point)
			rejected.append({"index": index, "point_uuid": point_uuid, "error": str(e)})

	return success(
		{
			"created": created,
			"exists": exists_count,
			"rejected": rejected,
			"results": results,
			"server_time": server_time(),
		}
	)
