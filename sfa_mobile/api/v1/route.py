import frappe
from frappe.utils import add_days, cint, flt, getdate

from sfa_mobile.api.v1.common import get_user_context, parse_json, server_time
from sfa_mobile.utils.context import (
	assert_sales_person_allowed,
	require_roles,
	require_user_permissions,
)
from sfa_mobile.utils.geo import haversine_km
from sfa_mobile.utils.response import success
from sfa_mobile.utils.sales_team import (
	customers_for_sales_person,
	scoped_name_filter,
)

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")
DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
FREQUENCY_DAYS = {
	"1x/minggu": [0],
	"2x/minggu": [0, 3],
	"3x/minggu": [0, 2, 4],
	"4x/minggu": [0, 1, 3, 4],
	"2x/bulan": [0],
}

PLAN_FIELDS = [
	"name",
	"company",
	"sales_person",
	"user",
	"week_start_date",
	"week_end_date",
	"week_of_month",
	"status",
	"generation_method",
	"total_outlets",
	"total_distance_km",
	"notes",
]

STOP_FIELDS = [
	"name",
	"idx",
	"visit_date",
	"day_of_week",
	"week_of_month",
	"sequence",
	"customer",
	"customer_name",
	"territory",
	"latitude",
	"longitude",
	"visit_frequency",
	"distance_from_prev_km",
	"status",
	"store_visit",
	"notes",
]


def _week_of_month(dt):
	return min(4, ((getdate(dt).day - 1) // 7) + 1)


def _plan_payload(plan):
	data = {field: plan.get(field) for field in PLAN_FIELDS}
	data["stops"] = [
		{field: stop.get(field) for field in STOP_FIELDS} for stop in plan.stops
	]
	return data


def _nearest_neighbor(customers, start_lat=None, start_lng=None):
	located = [
		c for c in customers if c.custom_sfa_latitude is not None and c.custom_sfa_longitude is not None
	]
	unlocated = [
		c for c in customers if c.custom_sfa_latitude is None or c.custom_sfa_longitude is None
	]
	located.sort(key=lambda c: c.name)
	unlocated.sort(key=lambda c: c.name)
	ordered = []
	remaining = located[:]
	if located:
		if start_lat is not None and start_lng is not None:
			current = (float(start_lat), float(start_lng))
			first_from_start = True
		else:
			first = remaining.pop(0)
			ordered.append((first, 0.0))
			current = (first.custom_sfa_latitude, first.custom_sfa_longitude)
			first_from_start = False
		while remaining:
			best_idx = None
			best_dist = None
			for idx, candidate in enumerate(remaining):
				dist = haversine_km(
					current[0], current[1], candidate.custom_sfa_latitude, candidate.custom_sfa_longitude
				)
				if best_dist is None or dist < best_dist:
					best_dist = dist
					best_idx = idx
			nxt = remaining.pop(best_idx)
			ordered.append((nxt, round(best_dist, 3)))
			current = (nxt.custom_sfa_latitude, nxt.custom_sfa_longitude)
	for customer in unlocated:
		ordered.append((customer, None))
	return ordered


@frappe.whitelist()
def generate(
	sales_person,
	week_start_date,
	week_of_month=None,
	company=None,
	start_latitude=None,
	start_longitude=None,
):
	require_roles(("Sales Manager",))
	assert_sales_person_allowed(sales_person)
	sp = frappe.db.get_value(
		"Sales Person", sales_person, ["name", "employee", "enabled", "is_group"], as_dict=True
	)
	if not sp:
		frappe.throw("Sales Person tidak ditemukan.", frappe.DoesNotExistError)
	if not sp.enabled or sp.is_group:
		frappe.throw("Sales Person harus aktif dan bukan grup.", frappe.ValidationError)

	start = getdate(week_start_date)
	if start.weekday() != 0:
		frappe.throw("week_start_date harus hari Senin.", frappe.ValidationError)
	wom = cint(week_of_month) or _week_of_month(start)
	if not (1 <= wom <= 4):
		frappe.throw("week_of_month harus 1–4.", frappe.ValidationError)

	if not company:
		company = frappe.db.get_single_value("SFA Settings", "default_company") or (
			frappe.db.get_value("Employee", sp.employee, "company") if sp.employee else None
		)
	if not company or not frappe.db.exists("Company", company):
		frappe.throw("company tidak valid.", frappe.ValidationError)

	existing = frappe.db.get_value(
		"Route Plan",
		{
			"sales_person": sales_person,
			"week_start_date": start,
			"status": ["!=", "Cancelled"],
		},
		"name",
	)
	if existing:
		frappe.throw(f"Route Plan untuk minggu tersebut sudah ada: {existing}", frappe.ValidationError)

	customers = frappe.get_all(
		"Customer",
		filters={
			"name": scoped_name_filter(customers_for_sales_person(sales_person)),
			"disabled": 0,
		},
		fields=[
			"name",
			"customer_name",
			"territory",
			"custom_sfa_latitude",
			"custom_sfa_longitude",
			"custom_sfa_visit_frequency",
		],
		order_by="customer_name asc",
	)
	if not customers:
		frappe.throw(
			f"Tidak ada outlet dengan SFA Sales Person {sales_person}.", frappe.ValidationError
		)

	buckets = {index: [] for index in range(7)}
	for customer in customers:
		frequency = customer.custom_sfa_visit_frequency or "1x/minggu"
		if frequency == "2x/bulan":
			if wom not in (1, 3):
				continue
			days = FREQUENCY_DAYS["2x/bulan"]
		else:
			days = FREQUENCY_DAYS.get(frequency, FREQUENCY_DAYS["1x/minggu"])
		for day_index in days:
			buckets[day_index].append(customer)

	stops = []
	for day_index in range(7):
		day_customers = buckets.get(day_index) or []
		if not day_customers:
			continue
		visit_date = add_days(start, day_index)
		ordered = _nearest_neighbor(day_customers, start_latitude, start_longitude)
		for sequence, (customer, distance_km) in enumerate(ordered, start=1):
			stops.append(
				{
					"visit_date": visit_date,
					"day_of_week": DAYS[day_index],
					"week_of_month": wom,
					"sequence": sequence,
					"customer": customer.name,
					"customer_name": customer.customer_name,
					"territory": customer.territory,
					"latitude": customer.custom_sfa_latitude,
					"longitude": customer.custom_sfa_longitude,
					"visit_frequency": customer.custom_sfa_visit_frequency,
					"distance_from_prev_km": distance_km,
					"status": "Planned",
				}
			)

	if not stops:
		frappe.throw(
			"Tidak ada outlet yang perlu dikunjungi pada minggu tersebut.", frappe.ValidationError
		)

	plan = frappe.get_doc(
		{
			"doctype": "Route Plan",
			"company": company,
			"sales_person": sales_person,
			"user": frappe.db.get_value("Employee", sp.employee, "user_id") if sp.employee else None,
			"week_start_date": start,
			"week_end_date": add_days(start, 6),
			"week_of_month": wom,
			"status": "Draft",
			"generation_method": "Nearest Neighbor",
			"stops": stops,
		}
	)
	plan.insert()
	return success(_plan_payload(plan))


@frappe.whitelist()
def reorder(route_plan, stops):
	require_roles(("Sales Manager",))
	plan = frappe.get_doc("Route Plan", route_plan)
	plan.check_permission("write")
	assert_sales_person_allowed(plan.sales_person)
	if plan.status not in ("Draft", "Published"):
		frappe.throw("Hanya Route Plan Draft/Published yang dapat diubah urutannya.", frappe.ValidationError)

	stops = parse_json(stops, [])
	if not isinstance(stops, list):
		frappe.throw("stops harus berupa list.", frappe.ValidationError)

	by_name = {row.name: row for row in plan.stops}
	updated = set()
	for item in stops:
		if not isinstance(item, dict) or not item.get("name"):
			frappe.throw("Setiap item stops harus memiliki name.", frappe.ValidationError)
		row = by_name.get(item["name"])
		if not row:
			frappe.throw(f"Stop {item['name']} tidak ditemukan pada Route Plan.", frappe.ValidationError)
		if item.get("sequence") is not None:
			row.sequence = cint(item["sequence"])
		if item.get("visit_date"):
			row.visit_date = getdate(item["visit_date"])
		if item.get("notes") is not None:
			row.notes = item["notes"]
		updated.add(row.name)

	if not updated:
		frappe.throw("Tidak ada stop yang diperbarui.", frappe.ValidationError)

	by_date = {}
	for row in plan.stops:
		by_date.setdefault(str(row.visit_date), []).append(row)
	for rows in by_date.values():
		rows.sort(key=lambda r: (cint(r.sequence), r.idx))
		prev = None
		for row in rows:
			if prev is None:
				row.distance_from_prev_km = 0.0 if row.latitude is not None else None
			elif (
				prev.latitude is not None
				and prev.longitude is not None
				and row.latitude is not None
				and row.longitude is not None
			):
				row.distance_from_prev_km = round(
					haversine_km(prev.latitude, prev.longitude, row.latitude, row.longitude), 3
				)
			else:
				row.distance_from_prev_km = None
			prev = row

	plan.save()
	return success(_plan_payload(plan))


@frappe.whitelist()
def publish(route_plan):
	require_roles(("Sales Manager",))
	plan = frappe.get_doc("Route Plan", route_plan)
	plan.check_permission("write")
	assert_sales_person_allowed(plan.sales_person)
	if plan.status != "Draft":
		frappe.throw("Hanya Route Plan berstatus Draft yang dapat dipublikasikan.", frappe.ValidationError)
	plan.status = "Published"
	plan.save()
	return success(_plan_payload(plan))


@frappe.whitelist()
def plan_list(week_start_date=None, sales_person=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	ctx = get_user_context()
	filters = {}
	if week_start_date:
		filters["week_start_date"] = getdate(week_start_date)
	if set(roles) & set(FIELD_ROLES):
		if sales_person and sales_person != ctx["sales_person"]:
			frappe.throw("Anda hanya dapat melihat rute sendiri.", frappe.PermissionError)
		filters["sales_person"] = ctx["sales_person"]
	elif sales_person:
		assert_sales_person_allowed(sales_person)
		filters["sales_person"] = sales_person
	elif frappe.session.user != "Administrator":
		require_user_permissions("Sales Person")

	rows = frappe.get_list(
		"Route Plan",
		filters=filters,
		fields=PLAN_FIELDS,
		order_by="week_start_date desc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	return success(rows)


@frappe.whitelist()
def plan_detail(route_plan):
	require_roles(LIST_ROLES)
	plan = frappe.get_doc("Route Plan", route_plan)
	plan.check_permission("read")
	roles = set(frappe.get_roles())
	if set(roles) & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if plan.sales_person != ctx["sales_person"]:
			frappe.throw("Anda hanya dapat melihat rute sendiri.", frappe.PermissionError)
	else:
		assert_sales_person_allowed(plan.sales_person)
	return success(_plan_payload(plan))


@frappe.whitelist()
def today():
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	today_date = getdate()
	plans = frappe.get_list(
		"Route Plan",
		filters={
			"sales_person": ctx["sales_person"],
			"week_start_date": ["<=", today_date],
			"week_end_date": [">=", today_date],
			"status": ["in", ["Published", "In Progress"]],
		},
		fields=["name"],
		order_by="week_start_date desc",
		limit_page_length=1,
	)
	if not plans:
		return success({"route_plan": None, "stops": [], "date": today_date, "server_time": server_time()})
	plan = frappe.get_doc("Route Plan", plans[0].name)
	payload = _plan_payload(plan)
	day_stops = []
	for stop in payload["stops"]:
		if getdate(stop["visit_date"]) != today_date:
			continue
		visits = frappe.get_all(
			"Store Visit",
			filters={"route_plan_stop": stop["name"], "status": ["!=", "Cancelled"]},
			fields=["name", "status", "checkin_time", "checkout_time", "has_order"],
			order_by="creation desc",
			limit_page_length=1,
		)
		stop["visit"] = visits[0] if visits else None
		day_stops.append(stop)
	plan_data = {field: payload[field] for field in PLAN_FIELDS}
	return success(
		{
			"route_plan": plan_data,
			"stops": day_stops,
			"date": today_date,
			"server_time": server_time(),
		}
	)
