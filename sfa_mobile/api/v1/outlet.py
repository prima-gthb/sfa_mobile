import frappe
from frappe.utils import cint, flt, now_datetime

from sfa_mobile.api.v1.common import as_bool, get_user_context, server_time
from sfa_mobile.utils.context import (
	assert_sales_person_allowed,
	check_customer_scope,
	existing_fields,
	require_roles,
	require_user_permissions,
	sfa_server_action,
)
from sfa_mobile.utils.geo import has_coordinates, haversine_km, haversine_meters, validate_coordinates
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.supervision import allowed_sales_person_names
from sfa_mobile.utils.sales_team import (
	attach_sales_person,
	get_sales_person,
	parents_for_sales_persons,
	scoped_name_filter,
)
from sfa_mobile.utils.queue_actions import guard_queue_decision

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")

CUSTOMER_FIELDS = [
	"name",
	"customer_name",
	"customer_group",
	"territory",
	"mobile_no",
	"email_id",
	"image",
	"default_price_list",
	"payment_terms",
	"customer_primary_address",
	"customer_primary_contact",
	"custom_sfa_latitude",
	"custom_sfa_longitude",
	"custom_sfa_geo_accuracy",
	"custom_sfa_geo_source",
	"custom_sfa_geo_updated_at",
	"custom_sfa_visit_frequency",
	"custom_sfa_photo_inside",
	"custom_sfa_outlet_request",
]

REQUEST_FIELDS = [
	"name",
	"uuid",
	"status",
	"prospect_name",
	"owner_name",
	"phone",
	"whatsapp",
	"email",
	"territory",
	"customer_group",
	"price_list",
	"company",
	"address_line1",
	"address_line2",
	"city",
	"state",
	"pincode",
	"country",
	"latitude",
	"longitude",
	"accuracy",
	"photo",
	"photo_inside",
	"notes",
	"device_id",
	"app_version",
	"device_time",
	"server_time",
	"device_time_skew_seconds",
	"time_skew_flagged",
	"late_sync",
	"is_mock_location",
	"review_required",
	"review_reasons",
	"sales_person",
	"requested_by",
	"reviewed_by",
	"reviewed_at",
	"review_notes",
	"customer",
	"address",
	"contact",
	"creation",
]

HISTORY_ORDER_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"transaction_date",
	"delivery_date",
	"status",
	"workflow_state",
	"docstatus",
	"currency",
	"grand_total",
	"rounded_total",
	"custom_sfa_store_visit",
	"creation",
]

HISTORY_INVOICE_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"posting_date",
	"due_date",
	"status",
	"docstatus",
	"currency",
	"grand_total",
	"rounded_total",
	"outstanding_amount",
	"paid_amount",
	"is_return",
	"return_against",
	"custom_sfa_store_visit",
	"creation",
]


GEO_TAG_FIELDS = [
	"name",
	"uuid",
	"status",
	"request_type",
	"customer",
	"customer_name",
	"sales_person",
	"requested_by",
	"latitude",
	"longitude",
	"accuracy",
	"distance_from_existing_m",
	"photo",
	"notes",
	"device_id",
	"app_version",
	"device_time",
	"server_time",
	"device_time_skew_seconds",
	"time_skew_flagged",
	"late_sync",
	"is_mock_location",
	"review_required",
	"review_reasons",
	"reviewed_by",
	"reviewed_at",
	"review_notes",
	"creation",
]


def _doc_data(doc, fields):
	return {field: doc.get(field) for field in fields}


def _default_company(ctx):
	return ctx.get("company") or frappe.db.get_single_value("SFA Settings", "default_company")


def _default_customer_group():
	group = frappe.db.get_single_value("Selling Settings", "customer_group")
	if group and frappe.db.exists("Customer Group", group):
		return group
	if frappe.db.exists("Customer Group", "Commercial"):
		return "Commercial"
	return frappe.db.get_value("Customer Group", {"is_group": 0}, "name")


def _default_country(value=None):
	if value and frappe.db.exists("Country", value):
		return value
	if frappe.db.exists("Country", "Indonesia"):
		return "Indonesia"
	return frappe.db.get_value("Country", {}, "name")


def _is_field_role(roles):
	return bool(set(roles) & set(FIELD_ROLES))


def _is_manager(roles):
	return bool(set(roles) & {"Sales Manager"})


def _ensure_list_scope(roles):
	user = frappe.session.user
	if _is_field_role(roles):
		require_user_permissions("Territory")
	if _is_manager(roles) and not _is_field_role(roles) and user != "Administrator":
		require_user_permissions("Sales Person")


# ------------------------------------------------------------------ Outlet


@frappe.whitelist()
def list_outlets(search=None, territory=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	_ensure_list_scope(roles)
	filters = {"disabled": 0}
	if territory:
		filters["territory"] = territory
	or_filters = None
	if search:
		like = f"%{search}%"
		or_filters = {
			"customer_name": ["like", like],
			"name": ["like", like],
			"mobile_no": ["like", like],
		}
	rows = frappe.get_list(
		"Customer",
		filters=filters,
		or_filters=or_filters,
		fields=CUSTOMER_FIELDS,
		order_by="customer_name asc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	attach_sales_person("Customer", rows)
	return success(rows)


@frappe.whitelist()
def outlet_detail(customer):
	require_roles(LIST_ROLES)
	customer_doc = check_customer_scope(customer)
	data = {"outlet": _doc_data(customer_doc, CUSTOMER_FIELDS)}
	data["outlet"]["sales_person"] = get_sales_person(customer_doc)
	if customer_doc.customer_primary_address and frappe.db.exists("Address", customer_doc.customer_primary_address):
		address = frappe.get_doc("Address", customer_doc.customer_primary_address)
		data["address"] = {
			"name": address.name,
			"address_line1": address.address_line1,
			"address_line2": address.address_line2,
			"city": address.city,
			"state": address.state,
			"pincode": address.pincode,
			"country": address.country,
			"phone": address.phone,
			"email_id": address.email_id,
		}
	if customer_doc.customer_primary_contact and frappe.db.exists("Contact", customer_doc.customer_primary_contact):
		contact = frappe.get_doc("Contact", customer_doc.customer_primary_contact)
		data["contact"] = {
			"name": contact.name,
			"first_name": contact.first_name,
			"last_name": contact.last_name,
			"mobile_no": contact.mobile_no,
			"phone": contact.phone,
			"email_id": contact.email_id,
		}
	return success(data)


@frappe.whitelist()
def history(customer, limit=25):
	require_roles(LIST_ROLES)
	limit = min(max(cint(limit) or 25, 1), 100)
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw("Customer tidak ditemukan.", frappe.DoesNotExistError)
	roles = set(frappe.get_roles())
	if frappe.session.user == "Administrator":
		customer_doc = frappe.get_doc("Customer", customer)
		scope = None
	elif roles & set(FIELD_ROLES):
		customer_doc = check_customer_scope(customer)
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		scope = [ctx["sales_person"]]
	elif roles & {"Sales Manager"}:
		customer_doc = frappe.get_doc("Customer", customer)
		customer_doc.check_permission("read")
		scope = require_user_permissions("Sales Person")
	else:
		frappe.throw("Anda tidak memiliki izin melihat riwayat outlet.", frappe.PermissionError)

	order_filters = {"customer": customer, "docstatus": ["<", 2]}
	if scope:
		order_filters["name"] = scoped_name_filter(
			parents_for_sales_persons("Sales Order", scope)
		)

	orders = frappe.get_list(
		"Sales Order",
		filters=order_filters,
		fields=existing_fields("Sales Order", HISTORY_ORDER_FIELDS),
		order_by="transaction_date desc, creation desc",
		limit_page_length=limit,
	)
	attach_sales_person("Sales Order", orders)

	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": ["<", 2]},
		fields=existing_fields("Sales Invoice", HISTORY_INVOICE_FIELDS),
		order_by="posting_date desc, creation desc",
		limit=500,
	)
	attach_sales_person("Sales Invoice", invoices)
	if scope:
		customer_owner = get_sales_person(customer_doc)
		invoices = [
			row
			for row in invoices
			if row.get("sales_person") in scope
			or (not row.get("sales_person") and customer_owner in scope)
		]
	invoices.sort(
		key=lambda row: (str(row.get("posting_date") or ""), str(row.get("creation") or "")),
		reverse=True,
	)
	invoices = invoices[:limit]

	return success(
		{
			"customer": customer,
			"orders": orders,
			"invoices": invoices,
			"counts": {"orders": len(orders), "invoices": len(invoices)},
		}
	)


@frappe.whitelist()
def nearby(latitude, longitude, radius_km=10, limit=20):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	_ensure_list_scope(roles)
	lat, lng = validate_coordinates(latitude, longitude)
	radius = max(flt(radius_km), 0.1)
	limit = min(max(cint(limit) or 20, 1), 100)
	rows = frappe.get_list(
		"Customer",
		filters={"disabled": 0},
		fields=["name", "customer_name", "territory", "mobile_no", "customer_primary_address",
			"custom_sfa_latitude", "custom_sfa_longitude", "custom_sfa_visit_frequency"],
		limit_page_length=500,
	)
	result = []
	for row in rows:
		if not has_coordinates(row.custom_sfa_latitude, row.custom_sfa_longitude):
			continue
		distance = haversine_km(lat, lng, row.custom_sfa_latitude, row.custom_sfa_longitude)
		if distance is not None and distance <= radius:
			item = dict(row)
			item["distance_km"] = round(distance, 3)
			result.append(item)
	result.sort(key=lambda r: r["distance_km"])
	return success(result[:limit])


# ------------------------------------------------------------------ Outlet Request (NOO)


@frappe.whitelist()
@guard_queue_decision("outlet_request")
def create_request(
	uuid,
	prospect_name,
	address_line1,
	latitude,
	longitude,
	territory=None,
	company=None,
	owner_name=None,
	phone=None,
	whatsapp=None,
	email=None,
	customer_group=None,
	price_list=None,
	address_line2=None,
	city=None,
	state=None,
	pincode=None,
	country=None,
	accuracy=None,
	photo=None,
	photo_inside=None,
	notes=None,
	device_time=None,
	is_mock_location=0,
	device_id=None,
	app_version=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not uuid:
		frappe.throw("uuid wajib diisi.", frappe.ValidationError)

	existing = frappe.db.get_value("Outlet Request", {"uuid": uuid}, "name")
	if existing:
		doc = frappe.get_doc("Outlet Request", existing)
		if doc.sales_person != ctx["sales_person"] and doc.requested_by != frappe.session.user:
			frappe.throw("Permintaan ini milik sales lain.", frappe.PermissionError)
		doc.check_permission("read")
		return exists(_doc_data(doc, REQUEST_FIELDS))

	territories = require_user_permissions("Territory")
	if not territory:
		territory = territories[0] if territories and len(territories) == 1 else None
	if not territory:
		frappe.throw("territory wajib diisi.", frappe.ValidationError)
	if territories is not None and territory not in territories:
		frappe.throw("Wilayah berada di luar wilayah Anda.", frappe.PermissionError)

	company = company or _default_company(ctx)
	if not company or not frappe.db.exists("Company", company):
		frappe.throw("company tidak valid.", frappe.ValidationError)

	lat, lng = validate_coordinates(latitude, longitude)
	doc = frappe.get_doc(
		{
			"doctype": "Outlet Request",
			"uuid": str(uuid),
			"status": "Pending",
			"prospect_name": prospect_name,
			"owner_name": owner_name,
			"phone": phone,
			"whatsapp": whatsapp,
			"email": email,
			"territory": territory,
			"company": company,
			"customer_group": customer_group,
			"price_list": price_list,
			"address_line1": address_line1,
			"address_line2": address_line2,
			"city": city,
			"state": state,
			"pincode": pincode,
			"country": _default_country(country),
			"latitude": lat,
			"longitude": lng,
			"accuracy": accuracy,
			"photo": photo,
			"photo_inside": photo_inside,
			"notes": notes,
			"device_id": device_id,
			"app_version": app_version,
			"device_time": device_time,
			"is_mock_location": 1 if as_bool(is_mock_location) else 0,
			"sales_person": ctx["sales_person"],
			"requested_by": frappe.session.user,
		}
	)
	doc.insert()
	return success(_doc_data(doc, REQUEST_FIELDS))


@frappe.whitelist()
def request_list(status=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	_ensure_list_scope(roles)
	filters = {}
	if status:
		filters["status"] = status
	if _is_field_role(roles):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		filters["sales_person"] = ctx["sales_person"]
	rows = frappe.get_list(
		"Outlet Request",
		filters=filters,
		fields=REQUEST_FIELDS,
		order_by="creation desc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	return success(rows)


@frappe.whitelist()
def request_detail(name):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	doc = frappe.get_doc("Outlet Request", name)
	doc.check_permission("read")
	if _is_field_role(roles):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if doc.sales_person != ctx["sales_person"]:
			frappe.throw("Permintaan ini milik sales lain.", frappe.PermissionError)
	return success(_doc_data(doc, REQUEST_FIELDS))


def _create_customer_from_request(req):
	customer = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": req.prospect_name,
			"customer_type": "Company",
			"territory": req.territory,
			"customer_group": req.customer_group or _default_customer_group(),
			"default_price_list": req.price_list,
			"mobile_no": req.phone,
			"image": req.photo,
			"custom_sfa_photo_inside": req.photo_inside,
			"custom_sfa_latitude": req.latitude,
			"custom_sfa_longitude": req.longitude,
			"custom_sfa_geo_accuracy": req.accuracy,
			"custom_sfa_geo_source": "NOO",
			"custom_sfa_geo_updated_at": now_datetime(),
			"custom_sfa_outlet_request": req.name,
			"sales_team": [{"sales_person": req.sales_person, "allocated_percentage": 100}],
		}
	)
	customer.insert()
	country = _default_country(req.country)
	address = frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": req.prospect_name,
			"address_type": "Billing",
			"address_line1": req.address_line1,
			"address_line2": req.address_line2,
			"city": req.city or req.state or "-",
			"state": req.state,
			"pincode": req.pincode,
			"country": country,
			"phone": req.phone,
			"email_id": req.email,
			"is_primary_address": 1,
			"is_shipping_address": 1,
			"links": [{"link_doctype": "Customer", "link_name": customer.name}],
		}
	)
	address.insert()
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": req.owner_name or req.prospect_name,
			"is_primary_contact": 1,
			"links": [{"link_doctype": "Customer", "link_name": customer.name}],
		}
	)
	if req.email:
		contact.add_email(req.email, is_primary=True)
	if req.phone:
		contact.add_phone(req.phone, is_primary_mobile_no=True)
	contact.insert()
	customer.customer_primary_address = address.name
	customer.customer_primary_contact = contact.name
	customer.save()
	return customer, address, contact


@frappe.whitelist()
def review_request(name, action, review_notes=None):
	require_roles(("Sales Manager",))
	action = (action or "").lower()
	if action not in ("approve", "reject"):
		frappe.throw("action harus approve atau reject.", frappe.ValidationError)
	req = frappe.get_doc("Outlet Request", name)
	req.check_permission("write")
	assert_sales_person_allowed(req.sales_person)
	if req.status != "Pending":
		frappe.throw("Permintaan sudah direview.", frappe.ValidationError)
	if req.requested_by == frappe.session.user:
		frappe.throw(
			"Pengaju tidak dapat menyetujui atau menolak permintaannya sendiri.",
			frappe.PermissionError,
		)

	req.review_notes = review_notes
	req.reviewed_by = frappe.session.user
	req.reviewed_at = now_datetime()

	if action == "reject":
		req.status = "Rejected"
		with sfa_server_action("outlet_request", "review"):
			req.save()
		return success({"request": _doc_data(req, REQUEST_FIELDS)})

	from sfa_mobile.utils.field_guard import ensure_no_outlet_duplicate

	ensure_no_outlet_duplicate(
		req.prospect_name, req.phone, req.latitude, req.longitude, exclude_request=req.name
	)
	customer, address, contact = _create_customer_from_request(req)
	req.status = "Approved"
	req.customer = customer.name
	req.address = address.name
	req.contact = contact.name
	with sfa_server_action("outlet_request", "review"):
		req.save()
	return success(
		{
			"request": _doc_data(req, REQUEST_FIELDS),
			"customer": customer.name,
			"address": address.name,
			"contact": contact.name,
		}
	)


# ------------------------------------------------------------------ Geo Tag Request


@frappe.whitelist()
@guard_queue_decision("geo_tag")
def create_geo_tag(
	uuid,
	customer,
	latitude,
	longitude,
	request_type="Update",
	accuracy=None,
	photo=None,
	notes=None,
	device_time=None,
	is_mock_location=0,
	device_id=None,
	app_version=None,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not uuid:
		frappe.throw("uuid wajib diisi.", frappe.ValidationError)
	existing = frappe.db.get_value("Geo Tag Request", {"uuid": uuid}, "name")
	if existing:
		doc = frappe.get_doc("Geo Tag Request", existing)
		if doc.sales_person != ctx["sales_person"] and doc.requested_by != frappe.session.user:
			frappe.throw("Usulan ini milik sales lain.", frappe.PermissionError)
		doc.check_permission("read")
		return exists(_doc_data(doc, GEO_TAG_FIELDS))

	customer_doc = check_customer_scope(customer)
	customer_sales_person = get_sales_person(customer_doc)
	if customer_sales_person and customer_sales_person != ctx["sales_person"]:
		frappe.throw("Outlet ini bukan milik Sales Person Anda.", frappe.PermissionError)
	lat, lng = validate_coordinates(latitude, longitude)
	doc = frappe.get_doc(
		{
			"doctype": "Geo Tag Request",
			"uuid": str(uuid),
			"status": "Pending",
			"request_type": request_type or "Update",
			"customer": customer,
			"sales_person": ctx["sales_person"],
			"requested_by": frappe.session.user,
			"latitude": lat,
			"longitude": lng,
			"accuracy": accuracy,
			"photo": photo,
			"notes": notes,
			"device_id": device_id,
			"app_version": app_version,
			"device_time": device_time,
			"is_mock_location": 1 if as_bool(is_mock_location) else 0,
		}
	)
	doc.insert()
	return success(_doc_data(doc, GEO_TAG_FIELDS))


@frappe.whitelist()
def geo_tag_list(status=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	_ensure_list_scope(roles)
	filters = {}
	if status:
		filters["status"] = status
	if _is_field_role(roles):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		filters["sales_person"] = ctx["sales_person"]
	rows = frappe.get_list(
		"Geo Tag Request",
		filters=filters,
		fields=GEO_TAG_FIELDS,
		order_by="creation desc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	return success(rows)


@frappe.whitelist()
def geo_tag_detail(name):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	doc = frappe.get_doc("Geo Tag Request", name)
	doc.check_permission("read")
	if _is_field_role(roles):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if doc.sales_person != ctx["sales_person"]:
			frappe.throw("Usulan ini milik sales lain.", frappe.PermissionError)
	return success(_doc_data(doc, GEO_TAG_FIELDS))


@frappe.whitelist()
def review_geo_tag(name, action, review_notes=None):
	require_roles(("Sales Manager",))
	action = (action or "").lower()
	if action not in ("approve", "reject"):
		frappe.throw("action harus approve atau reject.", frappe.ValidationError)
	req = frappe.get_doc("Geo Tag Request", name)
	req.check_permission("write")
	assert_sales_person_allowed(req.sales_person)
	if req.status != "Pending":
		frappe.throw("Usulan sudah direview.", frappe.ValidationError)
	if req.requested_by == frappe.session.user:
		frappe.throw(
			"Pengaju tidak dapat menyetujui atau menolak usulannya sendiri.",
			frappe.PermissionError,
		)

	req.review_notes = review_notes
	req.reviewed_by = frappe.session.user
	req.reviewed_at = now_datetime()

	if action == "reject":
		req.status = "Rejected"
		with sfa_server_action("geo_tag_request", "review"):
			req.save()
		return success({"request": _doc_data(req, GEO_TAG_FIELDS)})

	customer = frappe.get_doc("Customer", req.customer)
	customer.custom_sfa_latitude = req.latitude
	customer.custom_sfa_longitude = req.longitude
	customer.custom_sfa_geo_accuracy = req.accuracy
	customer.custom_sfa_geo_source = "Geotag"
	customer.custom_sfa_geo_updated_at = now_datetime()
	customer.save()

	req.status = "Approved"
	with sfa_server_action("geo_tag_request", "review"):
		req.save()
	return success(
		{
			"request": _doc_data(req, GEO_TAG_FIELDS),
			"customer": customer.name,
		}
	)


@frappe.whitelist()
def geo_tag_coordinate_mismatches():
	require_roles(("Sales Manager", "System Manager"))
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	request_filters = {"status": "Approved"}
	if user != "Administrator" and "System Manager" not in roles:
		allowed = allowed_sales_person_names(user)
		if not allowed:
			frappe.throw(
				"User Permission Sales Person belum diatur untuk akun ini.",
				frappe.PermissionError,
			)
		request_filters["sales_person"] = ["in", list(allowed)]

	requests = frappe.get_all(
		"Geo Tag Request",
		filters=request_filters,
		fields=[
			"name",
			"customer",
			"customer_name",
			"sales_person",
			"latitude",
			"longitude",
			"reviewed_at",
			"creation",
		],
		order_by="creation desc, name desc",
		limit=10000,
	)
	latest_by_customer = {}
	for row in requests:
		latest_by_customer.setdefault(row.customer, row)

	customers = {}
	if latest_by_customer:
		for row in frappe.get_all(
			"Customer",
			filters={"name": ["in", list(latest_by_customer)]},
			fields=[
				"name",
				"customer_name",
				"custom_sfa_latitude",
				"custom_sfa_longitude",
				"custom_sfa_geo_source",
				"custom_sfa_geo_updated_at",
			],
			limit=10000,
		):
			customers[row.name] = row

	mismatches = []
	for customer_name, latest in latest_by_customer.items():
		customer = customers.get(customer_name)
		if not customer:
			continue
		request_has_coords = has_coordinates(latest.latitude, latest.longitude)
		customer_has_coords = has_coordinates(
			customer.custom_sfa_latitude, customer.custom_sfa_longitude
		)
		if not request_has_coords:
			continue
		mismatch = not customer_has_coords
		distance_m = None
		if customer_has_coords:
			distance_m = haversine_meters(
				latest.latitude,
				latest.longitude,
				customer.custom_sfa_latitude,
				customer.custom_sfa_longitude,
			)
			mismatch = distance_m is not None and distance_m > 0.01
		if not mismatch:
			continue
		mismatches.append(
			{
				"customer": customer.name,
				"customer_name": customer.customer_name,
				"request": latest.name,
				"sales_person": latest.sales_person,
				"request_latitude": latest.latitude,
				"request_longitude": latest.longitude,
				"customer_latitude": customer.custom_sfa_latitude,
				"customer_longitude": customer.custom_sfa_longitude,
				"distance_m": round(distance_m, 1) if distance_m is not None else None,
				"customer_geo_source": customer.custom_sfa_geo_source,
				"customer_geo_updated_at": customer.custom_sfa_geo_updated_at,
				"request_reviewed_at": latest.reviewed_at,
				"request_created_at": latest.creation,
			}
		)
	mismatches.sort(key=lambda row: row["customer_name"] or row["customer"])
	return success({"count": len(mismatches), "mismatches": mismatches})


@frappe.whitelist()
def credit_status(customer):
	require_roles(LIST_ROLES)
	doc = check_customer_scope(customer)
	ctx = get_user_context()
	from sfa_mobile.utils.catalog import default_company, get_credit_status

	company = ctx.get("company") or default_company(ctx)
	status = get_credit_status(doc.name, company=company)
	settings = frappe.get_cached_doc("SFA Settings")
	status["credit_limit_action"] = settings.credit_limit_action or "Warn"
	return success(status)
