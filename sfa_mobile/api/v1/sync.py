import json
import uuid as uuidlib

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime, strip_html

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
from sfa_mobile.utils.queue_actions import action_data, record_action
from sfa_mobile.utils.response import exists, success
from sfa_mobile.utils.sales_team import attach_sales_person

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")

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


@frappe.whitelist()
def pull(since=None):
	require_roles(LIST_ROLES)
	user = frappe.session.user
	ctx = get_user_context()
	roles = set(ctx["roles"])
	is_field = bool(roles & set(FIELD_ROLES))
	settings = safe_settings()
	page_size = min(max(cint(settings.get("sync_page_size")) or 200, 1), 1000)

	territories = ctx["territories"]
	if territories is None:
		territories = frappe.get_all("Territory", pluck="name", limit=500)
	elif is_field and not territories:
		territories = require_user_permissions("Territory")

	customer_filters = {"disabled": 0}
	if since:
		customer_filters["modified"] = [">", parse_client_datetime(since)]
	if is_field:
		customer_filters["territory"] = ["in", territories]
	elif user != "Administrator":
		require_user_permissions("Sales Person")

	customers = frappe.get_list(
		"Customer",
		filters=customer_filters,
		fields=CUSTOMER_SYNC_FIELDS,
		order_by="modified asc",
		limit_page_length=page_size,
	)
	attach_sales_person("Customer", customers)

	items = get_item_list_for_sync(limit=1000)
	inactive_item_codes = get_inactive_item_codes(limit=5000)
	warehouses = get_allowed_warehouses(require=False, ctx=ctx)
	stock_snapshot = _stock_snapshot([row.name for row in items], warehouses)
	pricing_rules = frappe.get_all(
		"Pricing Rule",
		filters={"disable": 0, "selling": 1},
		fields=PRICING_RULE_FIELDS,
		limit=200,
	)
	territory_rows = []
	if territories:
		territory_rows = frappe.get_all(
			"Territory",
			filters={"name": ["in", territories]},
			fields=["name", "parent_territory", "is_group"],
			limit=500,
		)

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
			"territories": territory_rows,
			"customer_groups": frappe.get_all(
				"Customer Group",
				fields=["name", "parent_customer_group", "is_group"],
				limit=200,
			),
			"price_lists": frappe.get_all(
				"Price List",
				filters={"selling": 1, "enabled": 1},
				fields=["name", "currency"],
				limit=100,
			),
			"warehouses": warehouses,
			"stock_snapshot": stock_snapshot,
			"pricing_rules": pricing_rules,
			"sales_orders": _recent_orders(ctx, roles),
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


def _record_rejected_canvass_review(operation, message):
	if operation.get("type") not in (
		"canvass_invoice",
		"canvass.invoice",
		"canvass_return",
		"canvass.return",
		"canvass.create_return",
	):
		return
	op_uuid = str(operation.get("op_uuid") or "").strip()
	if not op_uuid:
		return
	try:
		action_uuid = str(
			uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"sfa-review:{operation.get('type')}:{op_uuid}")
		)
		record_action(
			{
				"action_uuid": action_uuid,
				"action": "review",
				"op_type": operation.get("type"),
				"op_uuid": op_uuid,
				"reason": message
				or _("Nota canvass offline ditolak server; perlu review supervisor."),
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
		savepoint = f"sfa_sync_op_{idx}"
		frappe.db.savepoint(savepoint)
		error_code = None
		try:
			envelope = _run_operation(operation)
			status = envelope.get("status") or "success"
			data = envelope.get("data")
			message = envelope.get("message")
		except Exception as exc:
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
		if status == "failed":
			_record_rejected_canvass_review(operation, message)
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
