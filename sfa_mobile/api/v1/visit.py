import frappe
from frappe.utils import cint, get_date_str, get_datetime, now_datetime

from sfa_mobile.api.v1.common import as_bool, get_user_context, server_time
from sfa_mobile.utils.context import (
	assert_sales_person_allowed,
	check_customer_scope,
	require_roles,
	require_user_permissions,
	sfa_server_action,
)
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.geo import validate_coordinates
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.sales_team import get_sales_person_for_name
from sfa_mobile.utils.queue_actions import guard_queue_decision

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")

VISIT_FIELDS = [
	"name",
	"uuid",
	"sales_person",
	"employee",
	"user",
	"company",
	"customer",
	"customer_name",
	"territory",
	"route_plan",
	"route_plan_stop",
	"status",
	"geo_status",
	"device_id",
	"app_version",
	"checkin_time",
	"checkin_device_time",
	"checkin_time_skew_seconds",
	"checkin_time_skew_flagged",
	"checkin_late_sync",
	"checkin_latitude",
	"checkin_longitude",
	"checkin_accuracy",
	"checkin_distance_m",
	"checkin_photo",
	"checkin_is_mock",
	"checkin_mock_detail",
	"gps_status",
	"checkout_time",
	"checkout_device_time",
	"checkout_time_skew_seconds",
	"checkout_time_skew_flagged",
	"checkout_late_sync",
	"checkout_latitude",
	"checkout_longitude",
	"checkout_accuracy",
	"checkout_distance_m",
	"checkout_photo",
	"checkout_is_mock",
	"duration_minutes",
	"device_duration_minutes",
	"review_required",
	"review_reasons",
	"has_order",
	"no_order_reason",
	"no_order_notes",
	"sales_order",
	"sales_invoice",
	"notes",
	"force_closed",
	"force_close_reason",
	"force_closed_by",
	"force_closed_at",
]

LIST_FIELDS = [
	"name",
	"uuid",
	"customer",
	"customer_name",
	"sales_person",
	"status",
	"geo_status",
	"checkin_time",
	"checkout_time",
	"duration_minutes",
	"device_duration_minutes",
	"review_required",
	"review_reasons",
	"has_order",
	"no_order_reason",
	"sales_order",
	"sales_invoice",
	"route_plan",
	"route_plan_stop",
	"force_closed",
	"force_close_reason",
	"force_closed_at",
]


def _visit_data(doc):
	return {field: doc.get(field) for field in VISIT_FIELDS}


@frappe.whitelist()
@guard_queue_decision("visit_checkin")
def checkin(
	uuid,
	customer,
	latitude,
	longitude,
	accuracy=None,
	checkin_device_time=None,
	photo=None,
	is_mock_location=0,
	gps_status="On",
	device_id=None,
	app_version=None,
	route_plan=None,
	route_plan_stop=None,
	notes=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not uuid:
		frappe.throw("uuid wajib diisi.", frappe.ValidationError)

	existing = frappe.db.get_value("Store Visit", {"uuid": str(uuid)}, "name")
	if existing:
		doc = frappe.get_doc("Store Visit", existing)
		if doc.sales_person != ctx["sales_person"]:
			frappe.throw("Kunjungan ini milik sales lain.", frappe.PermissionError)
		doc.check_permission("read")
		return exists(_visit_data(doc))

	customer_doc = check_customer_scope(customer)
	lat, lng = validate_coordinates(latitude, longitude)

	if route_plan_stop:
		stop = frappe.db.get_value(
			"Route Plan Stop", route_plan_stop, ["parent", "customer", "visit_date"], as_dict=True
		)
		if not stop:
			frappe.throw("route_plan_stop tidak ditemukan.", frappe.DoesNotExistError)
		if stop.customer != customer:
			frappe.throw("route_plan_stop tidak sesuai dengan customer.", frappe.ValidationError)
		if route_plan and stop.parent != route_plan:
			frappe.throw("route_plan_stop bukan bagian dari route_plan.", frappe.ValidationError)
		route_plan = stop.parent
	if route_plan:
		plan_sp = frappe.db.get_value("Route Plan", route_plan, "sales_person")
		if plan_sp != ctx["sales_person"]:
			frappe.throw("Route Plan bukan milik Anda.", frappe.PermissionError)

	company = ctx["company"] or frappe.db.get_single_value("SFA Settings", "default_company")
	if not company:
		frappe.throw("Company belum diatur untuk akun ini.", frappe.ValidationError)

	doc = frappe.get_doc(
		{
			"doctype": "Store Visit",
			"uuid": str(uuid),
			"sales_person": ctx["sales_person"],
			"employee": ctx["employee"].name,
			"user": frappe.session.user,
			"company": company,
			"customer": customer,
			"customer_name": customer_doc.customer_name,
			"territory": customer_doc.territory,
			"route_plan": route_plan,
			"route_plan_stop": route_plan_stop,
			"status": "Checked In",
			"checkin_latitude": lat,
			"checkin_longitude": lng,
			"checkin_accuracy": accuracy,
			"checkin_device_time": parse_client_datetime(checkin_device_time),
			"checkin_photo": photo,
			"checkin_is_mock": cint(as_bool(is_mock_location)),
			"gps_status": gps_status or "On",
			"device_id": device_id,
			"app_version": app_version,
			"notes": notes,
		}
	)
	with sfa_server_action("store_visit", "checkin"):
		doc.insert()
	return success(_visit_data(doc))


@frappe.whitelist()
@guard_queue_decision("visit_checkout")
def checkout(
	uuid=None,
	name=None,
	latitude=None,
	longitude=None,
	accuracy=None,
	checkout_device_time=None,
	photo=None,
	is_mock_location=0,
	has_order=0,
	no_order_reason=None,
	no_order_notes=None,
	sales_order=None,
	sales_invoice=None,
	notes=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not name:
		if not uuid:
			frappe.throw("uuid atau name wajib diisi.", frappe.ValidationError)
		name = frappe.db.get_value("Store Visit", {"uuid": str(uuid)}, "name")
	if not name or not frappe.db.exists("Store Visit", name):
		frappe.throw("Kunjungan tidak ditemukan.", frappe.DoesNotExistError)
	doc = frappe.get_doc("Store Visit", name)
	if doc.sales_person != ctx["sales_person"] or doc.user != frappe.session.user:
		frappe.throw("Kunjungan ini milik sales lain.", frappe.PermissionError)
	doc.check_permission("write")
	if doc.status == "Completed":
		return exists(_visit_data(doc))
	if doc.status != "Checked In":
		frappe.throw("Kunjungan tidak dalam status Checked In.", frappe.ValidationError)

	lat, lng = validate_coordinates(latitude, longitude)
	linked_order = sales_order or doc.sales_order
	if not linked_order:
		rows = frappe.get_all(
			"Sales Order",
			filters={"custom_sfa_store_visit": doc.name, "docstatus": ["!=", 2]},
			fields=["name"],
			order_by="creation desc",
			limit=1,
		)
		if rows:
			linked_order = rows[0].name
	if linked_order:
		if not frappe.db.exists("Sales Order", linked_order):
			frappe.throw("Sales Order tidak ditemukan.", frappe.DoesNotExistError)
		order_meta = frappe.db.get_value(
			"Sales Order",
			linked_order,
			["customer", "custom_sfa_store_visit", "docstatus"],
			as_dict=True,
		)
		if cint(order_meta.docstatus) == 2:
			frappe.throw("Sales Order sudah dibatalkan.", frappe.ValidationError)
		order_sales_person = get_sales_person_for_name("Sales Order", linked_order)
		if order_sales_person and order_sales_person != ctx["sales_person"]:
			frappe.throw("Sales Order ini milik sales lain.", frappe.PermissionError)
		if order_meta.customer != doc.customer:
			frappe.throw(
				"Sales Order tidak sesuai dengan customer kunjungan.", frappe.ValidationError
			)
		if order_meta.custom_sfa_store_visit != doc.name:
			frappe.throw("Sales Order bukan milik kunjungan ini.", frappe.ValidationError)
		sales_order = linked_order
		has_order = 1
	elif cint(as_bool(has_order)):
		frappe.throw(
			"Status order diisi server berdasarkan Sales Order yang tertaut pada kunjungan.",
			frappe.ValidationError,
		)
	doc.checkout_latitude = lat
	doc.checkout_longitude = lng
	doc.checkout_accuracy = accuracy
	doc.checkout_device_time = parse_client_datetime(checkout_device_time)
	doc.checkout_photo = photo
	doc.checkout_is_mock = cint(as_bool(is_mock_location))
	doc.has_order = 1 if linked_order else 0
	doc.no_order_reason = None if linked_order else no_order_reason
	doc.no_order_notes = None if linked_order else no_order_notes
	doc.sales_order = linked_order or None
	if sales_invoice:
		doc.sales_invoice = sales_invoice
	if notes is not None:
		doc.notes = notes
	doc.status = "Completed"
	with sfa_server_action("store_visit", "checkout"):
		doc.save()
	return success(_visit_data(doc))


@frappe.whitelist()
def force_close(name=None, reason=None):
	require_roles(("Sales Manager", "System Manager"))
	if not name or not frappe.db.exists("Store Visit", name):
		frappe.throw("Kunjungan tidak ditemukan.", frappe.DoesNotExistError)
	reason = str(reason or "").strip()
	if not reason:
		frappe.throw("Alasan penutupan kunjungan wajib diisi.", frappe.ValidationError)
	if len(reason) > 500:
		frappe.throw("Alasan penutupan maksimal 500 karakter.", frappe.ValidationError)
	doc = frappe.get_doc("Store Visit", name)
	doc.check_permission("read")
	assert_sales_person_allowed(doc.sales_person)
	if doc.status == "Completed":
		if cint(doc.get("force_closed")):
			return exists(_visit_data(doc))
		frappe.throw("Kunjungan sudah selesai.", frappe.ValidationError)
	if doc.status != "Checked In":
		frappe.throw("Kunjungan tidak dalam status Checked In.", frappe.ValidationError)
	from sfa_mobile.utils.visit_guard import lock_user_visits

	lock_user_visits(doc.user)
	doc = frappe.get_doc("Store Visit", name, for_update=True)
	if doc.status == "Completed":
		if cint(doc.get("force_closed")):
			return exists(_visit_data(doc))
		frappe.throw("Kunjungan sudah selesai.", frappe.ValidationError)
	if doc.status != "Checked In":
		frappe.throw("Kunjungan tidak dalam status Checked In.", frappe.ValidationError)
	doc.status = "Completed"
	doc.force_closed = 1
	doc.force_close_reason = reason
	doc.force_closed_by = frappe.session.user
	with sfa_server_action("store_visit", "force_close"):
		doc.save()
	doc.add_comment(
		"Info",
		"Kunjungan ditutup oleh {0} karena lupa check-out. Alasan: {1}".format(
			frappe.session.user, reason
		),
	)
	return success(_visit_data(doc))


@frappe.whitelist()
def list_visits(date_from=None, date_to=None, customer=None, status=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	user = frappe.session.user
	filters = []
	if set(roles) & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		filters.append(["sales_person", "=", ctx["sales_person"]])
	elif user != "Administrator":
		require_user_permissions("Sales Person")
	if customer:
		filters.append(["customer", "=", customer])
	if status:
		filters.append(["status", "=", status])
	if date_from and date_to:
		filters.append(
			[
				"checkin_time",
				"between",
				[get_datetime(f"{get_date_str(date_from)} 00:00:00"), get_datetime(f"{get_date_str(date_to)} 23:59:59")],
			]
		)
	elif date_from:
		filters.append(["checkin_time", ">=", get_datetime(f"{get_date_str(date_from)} 00:00:00")])
	elif date_to:
		filters.append(["checkin_time", "<=", get_datetime(f"{get_date_str(date_to)} 23:59:59")])
	rows = frappe.get_list(
		"Store Visit",
		filters=filters,
		fields=LIST_FIELDS,
		order_by="checkin_time desc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	return success(rows)


@frappe.whitelist()
def detail(name):
	require_roles(LIST_ROLES)
	doc = frappe.get_doc("Store Visit", name)
	doc.check_permission("read")
	roles = set(frappe.get_roles())
	if set(roles) & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if doc.sales_person != ctx["sales_person"]:
			frappe.throw("Kunjungan ini milik sales lain.", frappe.PermissionError)
	else:
		assert_sales_person_allowed(doc.sales_person)
	return success(_visit_data(doc))
