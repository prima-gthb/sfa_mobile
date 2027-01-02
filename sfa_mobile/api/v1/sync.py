import json
import uuid as uuidlib

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime, strip_html

from sfa_mobile.api.v1 import attendance as attendance_api
from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1 import canvass as canvass_api
from sfa_mobile.api.v1 import expense as expense_api
from sfa_mobile.api.v1 import location as location_api
from sfa_mobile.api.v1 import order as order_api
from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import visit as visit_api
from sfa_mobile.api.v1.common import get_user_context, safe_settings, server_time
from sfa_mobile.utils.catalog import (
	PRICING_RULE_FIELDS,
	get_allowed_warehouses,
	get_inactive_item_codes,
	get_item_list_for_sync,
)
from sfa_mobile.utils.context import require_roles, require_user_permissions
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.queue_actions import (
	FINAL_DECISIONS,
	action_data,
	canonical_transaction_type,
	close_review_log,
	queue_decision_message,
	record_action,
	review_decision_payload,
	review_decisions_for_user,
	review_log_for_transaction,
)
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.sales_team import attach_sales_person

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")
ITEM_SYNC_PAGE_SIZE = 1000

CUSTOMER_SYNC_FIELDS = [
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
	"modified",
]

LOG_FIELDS = [
	"name",
	"sync_uuid",
	"user",
	"device_id",
	"app_version",
	"sync_type",
	"started_at",
	"finished_at",
	"status",
	"total_records",
	"success_records",
	"failed_records",
	"conflicts",
	"error_message",
	"details",
]


def _stock_snapshot(item_names, warehouses):
	if not item_names or not warehouses:
		return []
	wh_names = [row["name"] for row in warehouses]
	rows = frappe.get_all(
		"Bin",
		filters={"item_code": ["in", item_names], "warehouse": ["in", wh_names]},
		fields=["item_code", "warehouse", "actual_qty", "reserved_qty", "projected_qty"],
		limit=20000,
	)
	return [
		{
			"item_code": row.item_code,
			"warehouse": row.warehouse,
			"actual_qty": flt(row.actual_qty),
			"reserved_qty": flt(row.reserved_qty),
			"available_qty": flt(row.actual_qty) - flt(row.reserved_qty),
			"projected_qty": flt(row.projected_qty),
		}
		for row in rows
	]


def _recent_orders(ctx, roles):
	if not (("Sales Manager" in roles) or (ctx.get("employee") and ctx.get("sales_person"))):
		return []
	try:
		return order_api.list_orders(limit=50)["data"]
	except Exception:
		return []


def _decode_cursor(raw, label):
	if not raw:
		return None
	if isinstance(raw, dict):
		data = raw
	else:
		try:
			data = json.loads(raw)
		except (TypeError, ValueError):
			frappe.throw(_("Cursor {0} tidak valid.").format(label), frappe.ValidationError)
	if not isinstance(data, dict):
		frappe.throw(_("Cursor {0} tidak valid.").format(label), frappe.ValidationError)
	modified_raw = data.get("modified")
	name = str(data.get("name") or "").strip()
	if not modified_raw or not name:
		frappe.throw(_("Cursor {0} tidak valid.").format(label), frappe.ValidationError)
	try:
		modified = get_datetime(modified_raw)
	except Exception:
		frappe.throw(_("Cursor {0} tidak valid.").format(label), frappe.ValidationError)
	return {"modified": modified, "name": name}


def _encode_cursor(row):
	if not row:
		return None
	name = row.get("name")
	modified = row.get("modified")
	if not name or not modified:
		return None
	return json.dumps(
		{"modified": get_datetime(modified).isoformat(sep=" "), "name": str(name)}
	)


def _parse_flag(value):
	if value is None:
		return None
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)):
		return bool(int(value))
	raw = str(value).strip().lower()
	if raw in ("1", "true", "yes", "on"):
		return True
	if raw in ("0", "false", "no", "off"):
		return False
	return None


def _cursor_filter(cursor):
	if not cursor:
		return None
	return [
		["modified", ">", cursor["modified"]],
		"or",
		[["modified", "=", cursor["modified"]], "and", ["name", ">", cursor["name"]]],
	]


def _next_cursor(page, raw_cursor):
	if page:
		return _encode_cursor(page[-1])
	return raw_cursor if isinstance(raw_cursor, str) and raw_cursor else None


def _customer_scope_filters(user, is_field, territories):
	if is_field:
		return {"disabled": 0, "territory": ["in", territories]}
	if user != "Administrator":
		require_user_permissions("Sales Person")
	return {"disabled": 0}


def _pull_customers(user, is_field, territories, since, page_size, position):
	customer_filters = _customer_scope_filters(user, is_field, territories)
	if since:
		customer_filters["modified"] = [">", parse_client_datetime(since)]
	rows = frappe.get_list(
		"Customer",
		filters=customer_filters,
		or_filters=[_cursor_filter(position)] if position else None,
		fields=CUSTOMER_SYNC_FIELDS,
		order_by="modified asc, name asc",
		limit_page_length=page_size + 1,
	)
	has_more = len(rows) > page_size
	page = rows[:page_size]
	attach_sales_person("Customer", page)
	return page, has_more


def _inactive_customers(user, is_field, territories, limit=5000):
	or_filters = [["disabled", "=", 1]]
	if is_field and territories:
		or_filters.append(["territory", "not in", territories])
	if user == "Administrator":
		rows = frappe.get_all(
			"Customer", or_filters=or_filters, pluck="name", limit=limit
		)
		return [name for name in rows if name]
	if not is_field:
		require_user_permissions("Sales Person")
		rows = frappe.get_list(
			"Customer",
			or_filters=or_filters,
			pluck="name",
			limit=limit,
		)
		return [name for name in rows if name]
	from sfa_mobile.utils.sales_team import (
		_applicable_sales_person_docs,
		parents_for_sales_persons,
	)

	allowed = _applicable_sales_person_docs(user, "Customer")
	if not allowed:
		# Tanpa User Permission Sales Person, outlet nonaktif tetap harus dikirim
		# agar cache lama ikut terhapus.
		rows = frappe.get_list(
			"Customer",
			or_filters=[["disabled", "=", 1]],
			pluck="name",
			limit=limit,
		)
		return [name for name in rows if name]
	inactive = set()
	in_territory_names = set()
	if territories:
		for row in frappe.get_all(
			"Customer",
			filters={"territory": ["in", territories]},
			fields=["name", "disabled"],
			limit=limit,
		):
			in_territory_names.add(row.name)
			if cint(row.disabled):
				inactive.add(row.name)
	in_scope_by_sales = set(
		parents_for_sales_persons("Customer", allowed, limit=limit * 4)
	)
	# Outlet dalam territory yang sales person-nya sudah tidak diizinkan lagi
	# (mis. pindah sales) ikut ditandai nonaktif.
	inactive.update(in_territory_names - in_scope_by_sales)
	# Outlet di luar territory yang masih terkait sales person diizinkan
	# (mis. territory dipindah) tetap ditandai agar terhapus dari cache.
	inactive.update(in_scope_by_sales - in_territory_names)
	return sorted(name for name in inactive if name)[:limit]


def _pull_items(position):
	rows = get_item_list_for_sync(limit=ITEM_SYNC_PAGE_SIZE + 1, cursor=position)
	has_more = len(rows) > ITEM_SYNC_PAGE_SIZE
	return rows[:ITEM_SYNC_PAGE_SIZE], has_more


@frappe.whitelist()
def pull(since=None, customer_cursor=None, item_cursor=None, include_extras=None):
	require_roles(LIST_ROLES)
	user = frappe.session.user
	ctx = get_user_context()
	roles = set(ctx["roles"])
	is_field = bool(roles & set(FIELD_ROLES))
	settings = safe_settings()
	page_size = min(max(cint(settings.get("sync_page_size")) or 200, 1), 1000)
	customer_position = _decode_cursor(customer_cursor, "outlet")
	item_position = _decode_cursor(item_cursor, "item")
	first_page = not customer_cursor and not item_cursor
	include_extras_flag = _parse_flag(include_extras)
	send_extras = first_page if include_extras_flag is None else include_extras_flag

	territories = ctx["territories"]
	if territories is None:
		territories = frappe.get_all("Territory", pluck="name", limit=500)
	elif is_field and not territories:
		territories = require_user_permissions("Territory")

	customers, customers_has_more = _pull_customers(
		user, is_field, territories, since, page_size, customer_position
	)
	items, items_has_more = _pull_items(item_position)
	inactive_customers = _inactive_customers(user, is_field, territories)

	inactive_item_codes = []
	allowed_warehouses = get_allowed_warehouses(require=False, ctx=ctx)
	stock_snapshot = _stock_snapshot([row.name for row in items], allowed_warehouses)
	warehouses = []
	pricing_rules = []
	territory_rows = []
	customer_groups = []
	price_lists = []
	sales_orders = []
	queue_decisions = []
	if send_extras:
		inactive_item_codes = get_inactive_item_codes(limit=5000)
		warehouses = allowed_warehouses
		pricing_rules = frappe.get_all(
			"Pricing Rule",
			filters={"disable": 0, "selling": 1},
			fields=PRICING_RULE_FIELDS,
			limit=200,
		)
		if territories:
			territory_rows = frappe.get_all(
				"Territory",
				filters={"name": ["in", territories]},
				fields=["name", "parent_territory", "is_group"],
				limit=500,
			)
		customer_groups = frappe.get_all(
			"Customer Group",
			fields=["name", "parent_customer_group", "is_group"],
			limit=200,
		)
		price_lists = frappe.get_all(
			"Price List",
			filters={"selling": 1, "enabled": 1},
			fields=["name", "currency"],
			limit=100,
		)
		sales_orders = _recent_orders(ctx, roles)
		queue_decisions = review_decisions_for_user(user, limit=200)

	return success(
		{
			"server_time": server_time(),
			"stock_synced_at": server_time(),
			"settings": settings,
			"sales_person": ctx["sales_person"],
			"employee": ctx["employee"],
			"customers": customers,
			"items": items,
			"inactive_item_codes": inactive_item_codes,
			"inactive_customers": inactive_customers,
			"territories": territory_rows,
			"customer_groups": customer_groups,
			"price_lists": price_lists,
			"warehouses": warehouses,
			"stock_snapshot": stock_snapshot,
			"pricing_rules": pricing_rules,
			"sales_orders": sales_orders,
			"queue_decisions": queue_decisions,
			"has_more": customers_has_more or items_has_more,
			"customers_has_more": customers_has_more,
			"items_has_more": items_has_more,
			"next_customer_cursor": _next_cursor(customers, customer_cursor),
			"next_item_cursor": _next_cursor(items, item_cursor),
			"counts": {
				"customers": len(customers),
				"items": len(items),
				"warehouses": len(warehouses),
				"stock_rows": len(stock_snapshot),
				"pricing_rules": len(pricing_rules),
			},
		}
	)


def _parse_operations(operations):
	if operations is None:
		frappe.throw(_("operations wajib diisi."), frappe.ValidationError)
	if isinstance(operations, str):
		try:
			operations = json.loads(operations)
		except ValueError:
			frappe.throw(_("Format operations tidak valid."), frappe.ValidationError)
	if not isinstance(operations, list) or not operations:
		frappe.throw(_("Minimal satu operasi diperlukan."), frappe.ValidationError)
	if len(operations) > 100:
		frappe.throw(_("Maksimal 100 operasi per push."), frappe.ValidationError)
	parsed = []
	for idx, operation in enumerate(operations, start=1):
		if isinstance(operation, str):
			try:
				operation = json.loads(operation)
			except ValueError:
				frappe.throw(_("Operasi #{0} tidak valid.").format(idx), frappe.ValidationError)
		if not isinstance(operation, dict):
			frappe.throw(_("Operasi #{0} tidak valid.").format(idx), frappe.ValidationError)
		payload = operation.get("payload")
		if isinstance(payload, str):
			try:
				payload = json.loads(payload)
			except ValueError:
				frappe.throw(
					_("Payload operasi #{0} tidak valid.").format(idx), frappe.ValidationError
				)
		parsed.append(
			{
				"op_uuid": str(operation.get("op_uuid") or operation.get("uuid") or ""),
				"type": str(operation.get("type") or "").strip(),
				"owner_user": str(operation.get("owner_user") or "").strip(),
				"owner_server": str(operation.get("owner_server") or "").strip(),
				"payload": payload if isinstance(payload, dict) else {},
			}
		)
	return parsed


def _record_queue_action(payload):
	doc, created = record_action(payload)
	data = {"queue_action": action_data(doc)}
	return success(data) if created else exists(data)


def _run_operation(operation):
	op_type = operation["type"]
	payload = operation["payload"]
	if op_type in ("queue_action", "queue.action", "queue_action_log"):
		return _record_queue_action(payload)
	if op_type in ("sales_order", "sales_order_draft", "order_draft"):
		return order_api.create_draft(**payload)
	if op_type in ("sales_order_update", "order_update"):
		return order_api.update_draft(**payload)
	if op_type in ("visit_checkin", "visit.checkin"):
		return visit_api.checkin(**payload)
	if op_type in ("visit_checkout", "visit.checkout"):
		return visit_api.checkout(**payload)
	if op_type in ("attendance_checkin", "attendance.checkin"):
		return attendance_api.checkin(**payload)
	if op_type in ("attendance_checkout", "attendance.checkout"):
		return attendance_api.checkout(**payload)
	if op_type in ("location_point", "location.point"):
		envelope = location_api.push(points=[payload])
		data = envelope.get("data") or {}
		rejected = data.get("rejected") or []
		if rejected:
			frappe.throw(
				rejected[0].get("error") or _("Titik lokasi ditolak."),
				frappe.ValidationError,
			)
		results = data.get("results") or []
		result_row = results[0] if results else {}
		if data.get("exists"):
			return exists(
				{
					"name": result_row.get("name"),
					"point_uuid": payload.get("point_uuid"),
					"status": "exists",
				}
			)
		return success(
			{
				"name": result_row.get("name"),
				"point_uuid": payload.get("point_uuid"),
				"status": "created",
			}
		)
	if op_type in ("geo_tag", "outlet_geo_tag"):
		return outlet_api.create_geo_tag(**payload)
	if op_type in ("outlet_request", "noo"):
		return outlet_api.create_request(**payload)
	if op_type in ("payment_entry_draft", "payment_draft", "billing_payment_draft"):
		return billing_api.payment_draft(**payload)
	if op_type in ("canvass_invoice", "canvass.invoice"):
		return canvass_api.invoice(**payload)
	if op_type in ("canvass_return", "canvass.return", "canvass.create_return"):
		return canvass_api.create_return(**payload)
	if op_type in ("canvass_payment", "canvass.payment"):
		return canvass_api.payment(**payload)
	if op_type in ("expense_claim", "expense.claim"):
		return expense_api.create_claim(**payload)
	frappe.throw(_("Tipe operasi {0} tidak didukung.").format(op_type), frappe.ValidationError)


def _error_message(exc):
	message = strip_html(str(exc)) if exc else _("Terjadi kesalahan.")
	return message.split("\n")[0].strip()[:500]


REVIEW_REJECTION_OP_TYPES = {
	"canvass_invoice": "canvass_invoice",
	"canvass.invoice": "canvass_invoice",
	"canvass_return": "canvass_return",
	"canvass.return": "canvass_return",
	"canvass.create_return": "canvass_return",
	"canvass_payment": "canvass_payment",
	"canvass.payment": "canvass_payment",
	"payment_entry_draft": "payment_entry_draft",
	"payment_draft": "payment_entry_draft",
	"billing_payment_draft": "payment_entry_draft",
	"visit_checkin": "visit_checkin",
	"visit.checkin": "visit_checkin",
	"visit_checkout": "visit_checkout",
	"visit.checkout": "visit_checkout",
	"attendance_checkin": "attendance_checkin",
	"attendance.checkin": "attendance_checkin",
	"attendance_checkout": "attendance_checkout",
	"attendance.checkout": "attendance_checkout",
}
TRANSIENT_REJECTION_FRAGMENTS = (
	"masih ada kunjungan berstatus",
	"masih ada kunjungan checked in",
)


def _review_rejection_type(operation):
	return REVIEW_REJECTION_OP_TYPES.get(str(operation.get("type") or "").strip())


def _record_rejected_transaction_review(operation, message, exc=None, error_code=None):
	op_type = _review_rejection_type(operation)
	if not op_type:
		return
	if error_code == "active_visit_exists":
		return
	lower = (message or "").lower()
	if any(fragment in lower for fragment in TRANSIENT_REJECTION_FRAGMENTS):
		return
	if error_code not in ("canvass_credit_blocked", "payment_exceeds_available"):
		permanent_types = (
			frappe.ValidationError,
			frappe.PermissionError,
			frappe.DoesNotExistError,
		)
		if exc is None or not isinstance(exc, permanent_types):
			return
	op_uuid = str(operation.get("op_uuid") or "").strip()
	if not op_uuid:
		return
	try:
		action_uuid = str(
			uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"sfa-review:{op_type}:{op_uuid}")
		)
		record_action(
			{
				"action_uuid": action_uuid,
				"action": "review",
				"op_type": op_type,
				"op_uuid": op_uuid,
				"reason": message
				or _("Transaksi offline ditolak server; perlu keputusan supervisor."),
				"local_value": operation.get("payload") or {},
				"acted_at": now_datetime(),
			}
		)
	except Exception:
		frappe.clear_messages()


def _validate_operation_owner(operation, current_user):
	if not operation.get("owner_user") or not operation.get("owner_server"):
		return _("Antrean harus memiliki owner_user dan owner_server.")
	if operation["owner_user"] != current_user:
		return _("Antrean ini milik pengguna lain dan tidak dapat dikirim oleh akun Anda.")
	return None


@frappe.whitelist()
def push(operations=None, sync_uuid=None):
	require_roles(FIELD_ROLES)
	parsed = _parse_operations(operations)
	results = []
	summary = {"total": len(parsed), "success": 0, "exists": 0, "conflict": 0, "failed": 0}
	current_user = frappe.session.user
	for idx, operation in enumerate(parsed):
		owner_error = _validate_operation_owner(operation, current_user)
		if owner_error:
			summary["failed"] += 1
			results.append(
				{
					"op_uuid": operation["op_uuid"],
					"type": operation["type"],
					"status": "failed",
					"data": None,
					"message": owner_error,
				}
			)
			continue
		op_type = canonical_transaction_type(operation.get("type"))
		op_uuid = str(operation.get("op_uuid") or "").strip()
		review_log = (
			review_log_for_transaction(op_type, op_uuid, lock=True)
			if op_type and op_uuid
			else None
		)
		if review_log and (review_log.get("decision") or "").strip() in FINAL_DECISIONS:
			summary["failed"] += 1
			results.append(
				{
					"op_uuid": operation["op_uuid"],
					"type": operation["type"],
					"status": "failed",
					"data": {"queue_decision": review_decision_payload(review_log)},
					"message": queue_decision_message(review_log),
					"error_code": "queue_decision_final",
				}
			)
			continue
		savepoint = f"sfa_sync_op_{idx}"
		frappe.db.savepoint(savepoint)
		error_code = None
		caught = None
		try:
			envelope = _run_operation(operation)
			status = envelope.get("status") or "success"
			data = envelope.get("data")
			message = envelope.get("message")
		except Exception as exc:
			caught = exc
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_messages()
			status = "failed"
			data = None
			message = _error_message(exc)
			error_code = getattr(exc, "error_code", None)
		else:
			frappe.db.release_savepoint(savepoint)
		if status not in ("success", "exists", "conflict"):
			status = "failed"
		if status in ("success", "exists"):
			if review_log is not None:
				close_review_log(review_log)
		elif status == "failed":
			_record_rejected_transaction_review(
				operation, message, exc=caught, error_code=error_code
			)
		summary[status] = summary.get(status, 0) + 1
		result_row = {
			"op_uuid": operation["op_uuid"],
			"type": operation["type"],
			"status": status,
			"data": data,
			"message": message,
		}
		if error_code:
			result_row["error_code"] = error_code
		results.append(result_row)
	return success(
		{
			"results": results,
			"summary": summary,
			"sync_uuid": sync_uuid,
			"server_time": server_time(),
		}
	)


def _log_data(doc):
	return {field: doc.get(field) for field in LOG_FIELDS}


@frappe.whitelist()
def log(
	sync_uuid,
	device_id=None,
	app_version=None,
	sync_type="Push",
	started_at=None,
	finished_at=None,
	status="Success",
	total_records=0,
	success_records=0,
	failed_records=0,
	conflicts=0,
	error_message=None,
	details=None,
):
	require_roles(FIELD_ROLES)
	if not sync_uuid:
		frappe.throw("sync_uuid wajib diisi.", frappe.ValidationError)
	existing = frappe.db.get_value("Sync Log", {"sync_uuid": str(sync_uuid)}, "name")
	if existing:
		doc = frappe.get_doc("Sync Log", existing)
		doc.check_permission("read")
		return exists(_log_data(doc))
	doc = frappe.get_doc(
		{
			"doctype": "Sync Log",
			"sync_uuid": str(sync_uuid),
			"user": frappe.session.user,
			"device_id": device_id,
			"app_version": app_version,
			"sync_type": sync_type or "Push",
			"started_at": parse_client_datetime(started_at),
			"finished_at": parse_client_datetime(finished_at) or now_datetime(),
			"status": status or "Success",
			"total_records": cint(total_records),
			"success_records": cint(success_records),
			"failed_records": cint(failed_records),
			"conflicts": cint(conflicts),
			"error_message": error_message,
			"details": details,
		}
	)
	doc.insert()
	return success(_log_data(doc))


@frappe.whitelist()
def logs(limit=20):
	require_roles(LIST_ROLES)
	rows = frappe.get_list(
		"Sync Log",
		filters={"user": frappe.session.user},
		fields=LOG_FIELDS,
		order_by="creation desc",
		limit_page_length=min(max(cint(limit) or 20, 1), 100),
	)
	return success(rows)
