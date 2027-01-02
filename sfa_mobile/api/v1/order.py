import json

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow as apply_workflow_transition
from frappe.model.workflow import get_transitions, get_workflow_name
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime, nowdate
from frappe.utils.file_manager import save_file

from sfa_mobile.api.v1.common import get_user_context
from sfa_mobile.utils.catalog import (
	WAREHOUSE_FIELDS,
	default_company,
	get_allowed_warehouses,
	get_credit_status,
	get_item_uoms,
	get_pricing_details,
	get_stock_warning_rows,
	resolve_warehouse,
)
from sfa_mobile.utils.context import (
	assert_sales_person_allowed,
	check_customer_scope,
	existing_fields,
	require_roles,
	require_user_permissions,
)
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.order_guard import refresh_order_risk
from sfa_mobile.utils.response import conflict, exists, success
from sfa_mobile.utils.sales_team import (
	attach_sales_person,
	get_sales_person,
	parents_for_sales_persons,
	scoped_name_filter,
)
from sfa_mobile.utils.security import is_mobile_request
from sfa_mobile.utils.taxes import apply_sales_taxes_to_document
from sfa_mobile.utils.queue_actions import guard_queue_decision

FIELD_ROLES = ("Sales User", "Canvasser")
LIST_ROLES = ("Sales User", "Canvasser", "Sales Manager")

ORDER_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"company",
	"territory",
	"transaction_date",
	"delivery_date",
	"status",
	"workflow_state",
	"docstatus",
	"currency",
	"conversion_rate",
	"selling_price_list",
	"price_list_currency",
	"plc_conversion_rate",
	"set_warehouse",
	"payment_terms_template",
	"total_qty",
	"net_total",
	"total_taxes_and_charges",
	"grand_total",
	"rounded_total",
	"custom_sfa_uuid",
	"custom_sfa_store_visit",
	"custom_sfa_client_created_at",
	"custom_sfa_credit_flag",
	"custom_sfa_split_invoice_flag",
	"custom_sfa_split_invoice_total",
	"custom_sfa_split_invoice_count",
	"custom_sfa_requires_escalation",
	"custom_sfa_escalation_reason",
	"creation",
	"modified",
	"owner",
]

ITEM_FIELDS = [
	"name",
	"item_code",
	"item_name",
	"description",
	"qty",
	"uom",
	"stock_uom",
	"conversion_factor",
	"stock_qty",
	"rate",
	"price_list_rate",
	"discount_percentage",
	"discount_amount",
	"amount",
	"net_rate",
	"net_amount",
	"warehouse",
	"delivery_date",
	"pricing_rules",
	"is_free_item",
]

LIST_ORDER_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"status",
	"workflow_state",
	"docstatus",
	"transaction_date",
	"delivery_date",
	"grand_total",
	"rounded_total",
	"currency",
	"custom_sfa_uuid",
	"custom_sfa_store_visit",
	"custom_sfa_requires_escalation",
	"modified",
]


def _order_data(doc):
	data = {field: doc.get(field) for field in existing_fields("Sales Order", ORDER_FIELDS)}
	data["sales_person"] = get_sales_person(doc)
	data["items"] = [{field: row.get(field) for field in ITEM_FIELDS} for row in doc.get("items") or []]
	data["is_draft"] = doc.docstatus == 0
	data["is_submitted"] = doc.docstatus == 1
	data["is_closed"] = doc.status == "Closed"
	return data


def _order_editable(doc):
	if doc.docstatus != 0:
		return False
	state = doc.get("workflow_state") if doc.meta.has_field("workflow_state") else None
	return state in (None, "", "Draf", "Ditolak")


def _workflow_actions(doc):
	if not doc.meta.has_field("workflow_state"):
		return []
	try:
		if not get_workflow_name(doc.doctype):
			return []
		rows = get_transitions(doc)
	except Exception:
		return []
	mobile = is_mobile_request()
	actions = []
	seen = set()
	for row in rows:
		action = row.get("action")
		if not action or action in seen:
			continue
		if mobile and action in ("Setujui", "Tolak"):
			continue
		seen.add(action)
		actions.append(
			{
				"action": action,
				"next_state": row.get("next_state"),
				"allowed": row.get("allowed"),
			}
		)
	return actions


def _order_comments(name):
	return frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Sales Order",
			"reference_name": name,
			"comment_type": "Comment",
		},
		fields=["name", "content", "comment_email", "comment_by", "creation", "owner"],
		order_by="creation asc",
		limit=50,
	)


def _add_order_comment(doc, comment):
	if comment is None:
		return
	text = str(comment).strip()
	if not text:
		return
	if len(text) > 2000:
		frappe.throw(_("Catatan maksimal 2000 karakter."), frappe.ValidationError)
	doc.add_comment("Comment", text)


def _order_payload(doc):
	warnings, credit = _order_warnings(doc)
	return {
		"order": _order_data(doc),
		"warnings": warnings,
		"credit": credit,
		"comments": _order_comments(doc.name),
		"actions": _workflow_actions(doc),
		"editable": _order_editable(doc),
	}


def _check_order_scope(doc):
	sales_person = get_sales_person(doc)
	roles = set(frappe.get_roles())
	if roles & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if sales_person != ctx["sales_person"]:
			frappe.throw(_("Order ini milik Sales Person lain."), frappe.PermissionError)
	else:
		if frappe.session.user != "Administrator":
			assert_sales_person_allowed(sales_person)


def _parse_items(items):
	if items is None:
		frappe.throw(_("items wajib diisi."), frappe.ValidationError)
	if isinstance(items, str):
		try:
			items = json.loads(items)
		except ValueError:
			frappe.throw(_("Format items tidak valid."), frappe.ValidationError)
	if not isinstance(items, list) or not items:
		frappe.throw(_("Minimal satu item diperlukan."), frappe.ValidationError)
	if len(items) > 100:
		frappe.throw(_("Maksimal 100 baris item."), frappe.ValidationError)
	parsed = []
	for idx, row in enumerate(items, start=1):
		if not isinstance(row, dict):
			frappe.throw(_("Baris item #{0} tidak valid.").format(idx), frappe.ValidationError)
		item_code = (row.get("item_code") or "").strip()
		if not item_code:
			frappe.throw(_("Baris item #{0}: item_code wajib diisi.").format(idx), frappe.ValidationError)
		qty = flt(row.get("qty"))
		if qty <= 0:
			frappe.throw(_("Baris item #{0}: qty harus lebih dari 0.").format(idx), frappe.ValidationError)
		parsed.append(
			{
				"item_code": item_code,
				"qty": qty,
				"uom": (row.get("uom") or "").strip() or None,
				"warehouse": (row.get("warehouse") or "").strip() or None,
				"delivery_date": row.get("delivery_date"),
			}
		)
	return parsed


def _default_uom(item_code, uom):
	if uom:
		return uom
	row = frappe.db.get_value("Item", item_code, ["sales_uom", "stock_uom"], as_dict=True)
	if not row:
		return None
	return row.sales_uom or row.stock_uom


def _payload_signature(customer, parsed_items, default_warehouse):
	rows = []
	for row in parsed_items:
		uom = _default_uom(row["item_code"], row["uom"])
		warehouse = row["warehouse"] or default_warehouse
		rows.append(
			(
				row["item_code"],
				round(flt(row["qty"]), 6),
				uom or "",
				warehouse or "",
			)
		)
	rows.sort()
	return {"customer": customer, "items": rows}


def _doc_signature(doc):
	rows = []
	for row in doc.get("items") or []:
		if cint(row.get("is_free_item")):
			continue
		rows.append(
			(
				row.item_code,
				round(flt(row.qty), 6),
				row.uom or "",
				row.warehouse or "",
			)
		)
	rows.sort()
	return {"customer": doc.customer, "items": rows}


def _warehouses_for_doc(doc):
	names = []
	for row in doc.get("items") or []:
		if row.get("warehouse") and row.warehouse not in names:
			names.append(row.warehouse)
	if doc.get("set_warehouse") and doc.set_warehouse not in names:
		names.append(doc.set_warehouse)
	if not names:
		return []
	return frappe.get_all(
		"Warehouse",
		filters={"name": ["in", names]},
		fields=WAREHOUSE_FIELDS,
		limit=100,
	)


def _order_warnings(doc, warehouses=None):
	rows = []
	for row in doc.get("items") or []:
		if cint(row.get("is_free_item")):
			continue
		rows.append(
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"warehouse": row.warehouse,
				"qty": row.qty,
				"stock_qty": flt(row.get("stock_qty")) or flt(row.get("qty")),
			}
		)
	warehouses = warehouses if warehouses is not None else _warehouses_for_doc(doc)
	warnings, credit = get_stock_warning_rows(
		rows, warehouses, doc.customer, doc.company, total_amount=doc.grand_total
	)
	if cint(doc.get("custom_sfa_split_invoice_flag")):
		combined = flt(doc.get("custom_sfa_split_invoice_total"))
		count = cint(doc.get("custom_sfa_split_invoice_count"))
		warnings.append(
			{
				"type": "credit",
				"code": "split_invoice_detected",
				"order_count": count,
				"combined_total": combined,
				"message": _(
					"Terdeteksi {0} order customer yang sama dalam periode pendek "
					"dengan nilai gabungan {1}; perlu persetujuan eskalasi."
				).format(count, combined),
			}
		)
	return warnings, credit


def _build_so_rows(parsed_items, customer_doc, customer, company, allowed_warehouses, default_warehouse, transaction_date, delivery_date):
	rows = []
	free_rows = []
	first_pricing = None
	for idx, row in enumerate(parsed_items, start=1):
		item_code = row["item_code"]
		item_meta = frappe.db.get_value(
			"Item", item_code, ["item_name", "is_sales_item", "disabled", "stock_uom"], as_dict=True
		)
		if not item_meta:
			frappe.throw(_("Baris #{0}: Item {1} tidak ditemukan.").format(idx, item_code), frappe.DoesNotExistError)
		if item_meta.disabled or not cint(item_meta.is_sales_item):
			frappe.throw(_("Baris #{0}: Item {1} tidak dapat dijual.").format(idx, item_code), frappe.ValidationError)
		warehouse = row["warehouse"] or default_warehouse
		allowed_names = [wh["name"] for wh in allowed_warehouses]
		if warehouse not in allowed_names:
			frappe.throw(
				_("Baris #{0}: Gudang {1} berada di luar izin Anda.").format(idx, warehouse),
				frappe.PermissionError,
			)
		pricing = get_pricing_details(
			item_code,
			customer=customer,
			customer_doc=customer_doc,
			company=company,
			qty=row["qty"],
			uom=row["uom"],
			warehouse=warehouse,
			transaction_date=transaction_date,
		)
		if not first_pricing:
			first_pricing = pricing
		conversion_factor = flt(pricing["conversion_factor"]) or 1
		row_delivery = row.get("delivery_date") or delivery_date
		so_row = {
			"item_code": item_code,
			"item_name": pricing.get("item_name") or item_meta.item_name,
			"description": pricing.get("description"),
			"qty": flt(row["qty"]),
			"uom": pricing["uom"] or item_meta.stock_uom,
			"conversion_factor": conversion_factor,
			"stock_qty": flt(row["qty"]) * conversion_factor,
			"rate": flt(pricing["rate"]),
			"price_list_rate": flt(pricing["price_list_rate"]),
			"discount_percentage": flt(pricing["discount_percentage"]),
			"discount_amount": flt(pricing["discount_amount"]),
			"warehouse": warehouse,
			"delivery_date": row_delivery,
		}
		if pricing.get("pricing_rules_raw"):
			so_row["pricing_rules"] = pricing["pricing_rules_raw"]
		if pricing.get("margin_type"):
			so_row["margin_type"] = pricing["margin_type"]
			so_row["margin_rate_or_amount"] = flt(pricing.get("margin_rate_or_amount"))
		rows.append(so_row)
		for free in pricing["promo"].get("free_items") or []:
			free_cf = flt(free.get("conversion_factor")) or 1
			free_rows.append(
				{
					"item_code": free["item_code"],
					"item_name": free.get("item_name"),
					"qty": flt(free.get("qty")) or 1,
					"uom": free.get("uom") or frappe.db.get_value("Item", free["item_code"], "stock_uom"),
					"conversion_factor": free_cf,
					"stock_qty": (flt(free.get("qty")) or 1) * free_cf,
					"rate": flt(free.get("rate")),
					"price_list_rate": flt(free.get("price_list_rate")),
					"warehouse": warehouse,
					"delivery_date": row_delivery,
					"pricing_rules": free.get("pricing_rules"),
					"is_free_item": 1,
				}
			)
	if not first_pricing:
		frappe.throw(_("Item tidak valid."), frappe.ValidationError)
	seen_free = set()
	for free_row in free_rows:
		key = (free_row["item_code"], free_row.get("pricing_rules") or "")
		if key in seen_free:
			continue
		seen_free.add(key)
		rows.append(free_row)
	return rows, first_pricing


def _warnings_from_rows(rows, warehouses, customer, company, total_amount):
	warnings, credit = get_stock_warning_rows(rows, warehouses, customer, company, total_amount=total_amount)
	settings = frappe.get_single("SFA Settings")
	if credit["exceeded"] and (settings.credit_limit_action or "Warn").lower() == "block":
		frappe.throw(
			_("Limit piutang terlampaui untuk {0}. Limit {1}, proyeksi piutang {2}.").format(
				customer, credit["credit_limit"], credit["projected_outstanding"]
			),
			frappe.ValidationError,
		)
	if credit["overdue"] and (settings.overdue_invoice_action or "Warn").lower() == "block":
		frappe.throw(
			_("Customer {0} memiliki {1} invoice overdue dengan total {2}.").format(
				customer, credit["overdue_count"], credit["overdue_amount"]
			),
			frappe.ValidationError,
		)
	return warnings, credit


def _validate_store_visit(store_visit, customer, ctx):
	if not store_visit:
		return None
	if not frappe.db.exists("Store Visit", store_visit):
		resolved = frappe.db.get_value("Store Visit", {"uuid": str(store_visit)}, "name")
		if resolved:
			store_visit = resolved
	if not frappe.db.exists("Store Visit", store_visit):
		frappe.throw(_("Store Visit tidak ditemukan."), frappe.DoesNotExistError)
	visit = frappe.get_doc("Store Visit", store_visit)
	if visit.sales_person != ctx["sales_person"]:
		frappe.throw(_("Kunjungan ini milik sales lain."), frappe.PermissionError)
	if visit.customer != customer:
		frappe.throw(_("Kunjungan tidak sesuai dengan customer order."), frappe.ValidationError)
	visit.check_permission("read")
	return visit.name


def _find_by_uuid(uuid_value):
	name = frappe.db.get_value("Sales Order", {"custom_sfa_uuid": str(uuid_value)}, "name")
	if not name:
		return None
	return frappe.get_doc("Sales Order", name)


def _assert_existing_scope(doc, ctx):
	sales_person = get_sales_person(doc)
	if sales_person and sales_person != ctx["sales_person"]:
		frappe.throw(_("Order ini milik Sales Person lain."), frappe.PermissionError)
	doc.check_permission("read")


def _resolve_default_warehouse(customer, parsed_items, warehouse, ctx, allowed, company):
	if warehouse or any(row["warehouse"] for row in parsed_items):
		return resolve_warehouse(
			warehouse, ctx=ctx, company=company, allowed_warehouses=allowed
		)
	return resolve_warehouse(
		None, ctx=ctx, company=company, allowed_warehouses=allowed
	)


def _existing_order_response(doc, ctx, parsed_items, default_warehouse, conflict_payload=None):
	warnings, credit = _order_warnings(doc)
	if conflict_payload is not None:
		return conflict(
			{
				"order": _order_data(doc),
				"warnings": warnings,
				"credit": credit,
				"conflict": True,
				"reason": "Payload berbeda dengan dokumen server untuk uuid yang sama.",
			}
		)
	return exists(
		{
			"order": _order_data(doc),
			"warnings": warnings,
			"credit": credit,
			"conflict": False,
		}
	)


@frappe.whitelist()
@guard_queue_decision("sales_order")
def create_draft(
	uuid=None,
	customer=None,
	items=None,
	store_visit=None,
	warehouse=None,
	transaction_date=None,
	delivery_date=None,
	client_created_at=None,
	comment=None,
	tax_category=None,
	taxes_and_charges=None,
	taxes=None,
	**kwargs,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	if not customer:
		frappe.throw(_("customer wajib diisi."), frappe.ValidationError)
	company = ctx.get("company") or default_company(ctx)
	allowed = get_allowed_warehouses(
		require=True, company=ctx.get("company") or company, ctx=ctx
	)
	parsed_items = _parse_items(items)
	default_warehouse = _resolve_default_warehouse(
		customer, parsed_items, warehouse, ctx, allowed, company
	)

	existing = _find_by_uuid(uuid)
	if existing:
		_assert_existing_scope(existing, ctx)
		is_conflict = _payload_signature(customer, parsed_items, default_warehouse) != _doc_signature(existing)
		return _existing_order_response(
			existing, ctx, parsed_items, default_warehouse, conflict_payload=True if is_conflict else None
		)

	customer_doc = check_customer_scope(customer)
	customer_sales_person = get_sales_person(customer_doc)
	if customer_sales_person and customer_sales_person != ctx["sales_person"]:
		frappe.throw(_("Outlet ini bukan milik Sales Person Anda."), frappe.PermissionError)
	visit_name = _validate_store_visit(store_visit, customer, ctx)

	tx_date = getdate(transaction_date) if transaction_date else getdate(nowdate())
	delivery = getdate(delivery_date) if delivery_date else add_days(tx_date, 1)
	if delivery < tx_date:
		frappe.throw(_("Tanggal kirim tidak boleh sebelum tanggal transaksi."), frappe.ValidationError)

	try:
		rows, first_pricing = _build_so_rows(
			parsed_items,
			customer_doc,
			customer,
			company,
			allowed,
			default_warehouse,
			tx_date,
			delivery,
		)
		so_rows_for_check = [
			row for row in rows if not cint(row.get("is_free_item"))
		]
		warehouses_for_check = [
			wh for wh in allowed if wh["name"] in {row["warehouse"] for row in so_rows_for_check}
		]

		payload = {
			"doctype": "Sales Order",
			"customer": customer,
			"company": company,
			"territory": customer_doc.territory,
			"transaction_date": tx_date,
			"delivery_date": delivery,
			"currency": first_pricing["currency"],
			"conversion_rate": first_pricing["conversion_rate"] or 1,
			"selling_price_list": first_pricing["price_list"],
			"price_list_currency": first_pricing["price_list_currency"],
			"plc_conversion_rate": 1,
			"set_warehouse": default_warehouse,
			"custom_sfa_uuid": str(uuid),
			"custom_sfa_store_visit": visit_name,
			"custom_sfa_client_created_at": parse_client_datetime(client_created_at) or now_datetime(),
			"ignore_pricing_rule": 0,
			"items": rows,
			"sales_team": [
				{
					"sales_person": ctx["sales_person"],
					"allocated_percentage": 100,
				}
			],
		}
		payment_terms = customer_doc.get("payment_terms") if customer_doc.meta.has_field("payment_terms") else None
		if payment_terms and frappe.db.exists("Payment Terms Template", payment_terms):
			payload["payment_terms_template"] = payment_terms
		doc = frappe.get_doc(payload)
		apply_sales_taxes_to_document(
			doc, customer_doc=customer_doc, company=company, posting_date=tx_date
		)
		doc.calculate_taxes_and_totals()
		_warnings_from_rows(
			so_rows_for_check,
			warehouses_for_check,
			customer,
			company,
			doc.grand_total,
		)
		doc.insert()
		_add_order_comment(doc, comment)
	except frappe.DuplicateEntryError:
		existing = _find_by_uuid(uuid)
		if existing:
			_assert_existing_scope(existing, ctx)
			is_conflict = _payload_signature(customer, parsed_items, default_warehouse) != _doc_signature(existing)
			return _existing_order_response(
				existing, ctx, parsed_items, default_warehouse, conflict_payload=True if is_conflict else None
			)
		raise

	response = _order_payload(doc)
	response["conflict"] = False
	return success(response)


@frappe.whitelist()
@guard_queue_decision("sales_order_update")
def update_draft(
	name=None,
	uuid=None,
	items=None,
	warehouse=None,
	delivery_date=None,
	modified=None,
	comment=None,
	tax_category=None,
	taxes_and_charges=None,
	taxes=None,
	**kwargs,
):
	require_roles(FIELD_ROLES)
	ctx = get_user_context(require_employee=True, require_sales_person=True)
	if not name and uuid:
		name = frappe.db.get_value("Sales Order", {"custom_sfa_uuid": str(uuid)}, "name")
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Order", name)
	if get_sales_person(doc) != ctx["sales_person"]:
		frappe.throw(_("Order ini milik Sales Person lain."), frappe.PermissionError)
	doc.check_permission("write")
	if doc.docstatus != 0:
		frappe.throw(
			_("Hanya Sales Order berstatus Draft yang dapat diubah."), frappe.ValidationError
		)
	workflow_state = doc.get("workflow_state") if doc.meta.has_field("workflow_state") else None
	if workflow_state and workflow_state not in ("Draf", "Ditolak"):
		frappe.throw(
			_("Sales Order sedang menunggu verifikasi dan tidak dapat diubah."),
			frappe.ValidationError,
		)
	if modified and get_datetime(modified) != get_datetime(doc.modified):
		warnings, credit = _order_warnings(doc)
		return conflict(
			{
				"order": _order_data(doc),
				"warnings": warnings,
				"credit": credit,
				"conflict": True,
				"reason": "Dokumen telah berubah di server. Muat ulang data terbaru.",
			}
		)

	company = doc.company or ctx.get("company") or default_company(ctx)
	allowed = get_allowed_warehouses(
		require=True, company=ctx.get("company") or company, ctx=ctx
	)
	customer_doc = check_customer_scope(doc.customer)
	customer_sales_person = get_sales_person(customer_doc)
	if customer_sales_person and customer_sales_person != ctx["sales_person"]:
		frappe.throw(_("Outlet ini bukan milik Sales Person Anda."), frappe.PermissionError)
	parsed_items = _parse_items(items) if items is not None else None
	default_warehouse = doc.set_warehouse or resolve_warehouse(
		warehouse, ctx=ctx, company=company, allowed_warehouses=allowed
	)
	if warehouse:
		resolve_warehouse(warehouse, ctx=ctx, company=company, allowed_warehouses=allowed)
		default_warehouse = warehouse
	tx_date = getdate(doc.transaction_date or nowdate())
	new_delivery = getdate(delivery_date) if delivery_date else getdate(doc.delivery_date or add_days(tx_date, 1))

	if parsed_items is not None:
		rows, first_pricing = _build_so_rows(
			parsed_items,
			customer_doc,
			doc.customer,
			company,
			allowed,
			default_warehouse,
			tx_date,
			new_delivery,
		)
		so_rows_for_check = [row for row in rows if not cint(row.get("is_free_item"))]
		warehouses_for_check = [
			wh for wh in allowed if wh["name"] in {row["warehouse"] for row in so_rows_for_check}
		]
		doc.set("items", [])
		for row in rows:
			doc.append("items", row)
		doc.set_warehouse = default_warehouse
		doc.delivery_date = new_delivery
		doc.currency = first_pricing["currency"]
		doc.conversion_rate = first_pricing["conversion_rate"] or 1
		doc.selling_price_list = first_pricing["price_list"]
		doc.price_list_currency = first_pricing["price_list_currency"]
		doc.plc_conversion_rate = 1
		apply_sales_taxes_to_document(
			doc, customer_doc=customer_doc, company=company, posting_date=tx_date
		)
		doc.calculate_taxes_and_totals()
		_warnings_from_rows(
			so_rows_for_check,
			warehouses_for_check,
			doc.customer,
			company,
			doc.grand_total,
		)
		doc.save()
	else:
		changed = False
		if warehouse or delivery_date:
			doc.set_warehouse = default_warehouse
			doc.delivery_date = new_delivery
			for row in doc.get("items") or []:
				row.warehouse = default_warehouse
				row.delivery_date = new_delivery
			changed = True
		if apply_sales_taxes_to_document(
			doc, customer_doc=customer_doc, company=company, posting_date=tx_date
		):
			changed = True
		if changed:
			doc.calculate_taxes_and_totals()
			doc.save()

	_add_order_comment(doc, comment)
	response = _order_payload(doc)
	response["conflict"] = False
	return success(response)


@frappe.whitelist()
def list_orders(status=None, customer=None, limit=50):
	require_roles(LIST_ROLES)
	roles = set(frappe.get_roles())
	filters = {}
	scope = None
	if roles & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		scope = [ctx["sales_person"]]
	elif frappe.session.user != "Administrator":
		scope = require_user_permissions("Sales Person")
	if scope is not None:
		filters["name"] = scoped_name_filter(
			parents_for_sales_persons("Sales Order", scope)
		)
	if status:
		filters["status"] = status
	if customer:
		filters["customer"] = customer
	rows = frappe.get_list(
		"Sales Order",
		filters=filters,
		fields=existing_fields("Sales Order", LIST_ORDER_FIELDS),
		order_by="modified desc",
		limit_page_length=min(max(cint(limit) or 50, 1), 200),
	)
	attach_sales_person("Sales Order", rows)
	return success(rows)


@frappe.whitelist()
def detail(name):
	require_roles(LIST_ROLES)
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Order", name)
	doc.check_permission("read")
	sales_person = get_sales_person(doc)
	roles = set(frappe.get_roles())
	if roles & set(FIELD_ROLES):
		ctx = get_user_context(require_employee=True, require_sales_person=True)
		if sales_person != ctx["sales_person"]:
			frappe.throw(_("Order ini milik Sales Person lain."), frappe.PermissionError)
	else:
		if frappe.session.user != "Administrator":
			assert_sales_person_allowed(sales_person)
	return success(_order_payload(doc))


@frappe.whitelist()
def workflow_action(name, action):
	require_roles(("Sales User", "Canvasser", "Sales Manager"))
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	if not action:
		frappe.throw(_("Aksi workflow wajib diisi."), frappe.ValidationError)
	if is_mobile_request() and action in ("Setujui", "Tolak"):
		frappe.throw(
			_("Persetujuan Sales Order hanya dapat dilakukan di Desk Frappe."),
			frappe.PermissionError,
		)
	doc = frappe.get_doc("Sales Order", name)
	doc.check_permission("read")
	_check_order_scope(doc)
	if action in ("Ajukan", "Setujui"):
		refresh_order_risk(doc)
	transitions = get_transitions(doc)
	if not any(row.get("action") == action for row in transitions):
		frappe.throw(
			_("Aksi workflow {0} tidak diizinkan untuk Anda pada status {1}.").format(
				action, doc.get("workflow_state") or "-"
			),
			frappe.ValidationError,
		)
	updated = apply_workflow_transition(doc, action)
	updated.reload()
	return success(_order_payload(updated))


@frappe.whitelist()
def submit(name):
	require_roles(("Sales Manager",))
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Order", name)
	doc.check_permission("submit")
	if frappe.session.user != "Administrator":
		assert_sales_person_allowed(get_sales_person(doc))
	if doc.docstatus == 1:
		return exists(_order_payload(doc))
	if doc.docstatus == 2:
		frappe.throw(_("Sales Order yang dibatalkan tidak dapat di-submit."), frappe.ValidationError)
	if get_workflow_name(doc.doctype):
		refresh_order_risk(doc)
		transitions = get_transitions(doc)
		approve = next(
			(row for row in transitions if row.get("action") == "Setujui"), None
		)
		if not approve:
			frappe.throw(
				_("Sales Order harus diajukan terlebih dahulu sebelum dapat disetujui."),
				frappe.ValidationError,
			)
		updated = apply_workflow_transition(doc, "Setujui")
		updated.reload()
		return success(_order_payload(updated))
	doc.submit()
	return success(_order_payload(doc))


@frappe.whitelist()
def close(name):
	require_roles(("Sales Manager",))
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Order", name)
	doc.check_permission("submit")
	if frappe.session.user != "Administrator":
		assert_sales_person_allowed(get_sales_person(doc))
	if doc.docstatus != 1:
		frappe.throw(_("Hanya Sales Order tersubmit yang dapat ditutup."), frappe.ValidationError)
	if doc.status == "Closed":
		return exists(_order_payload(doc))
	doc.update_status("Closed")
	doc.reload()
	response = _order_payload(doc)
	response["closed"] = True
	return success(response)


@frappe.whitelist()
def print_pdf(name, print_format=None):
	require_roles(LIST_ROLES)
	if not name or not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Sales Order tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Order", name)
	doc.check_permission("read")
	_check_order_scope(doc)
	if not frappe.has_permission("Sales Order", "print", doc=doc):
		frappe.throw(_("Anda tidak memiliki izin mencetak Sales Order."), frappe.PermissionError)
	from frappe.utils.print_utils import get_print

	try:
		pdf = get_print(
			doctype="Sales Order",
			name=doc.name,
			print_format=print_format or None,
			doc=doc,
			as_pdf=True,
		)
	except Exception as exc:
		frappe.log_error(title="SFA Order PDF failed", message=str(exc))
		frappe.throw(
			_("Gagal membuat PDF Sales Order. Coba lagi atau hubungi administrator."),
			frappe.ValidationError,
		)
	if not pdf:
		frappe.throw(_("PDF Sales Order kosong."), frappe.ValidationError)
	file_name = f"{frappe.scrub(doc.name)}-{now_datetime().strftime('%Y%m%d%H%M%S')}.pdf"
	file_doc = save_file(file_name, pdf, "Sales Order", doc.name, is_private=1)
	return success(
		{
			"name": doc.name,
			"file_name": file_doc.file_name,
			"file_url": file_doc.file_url,
			"print_format": print_format
			or frappe.get_meta("Sales Order").default_print_format
			or "Standard",
		}
	)


@frappe.whitelist()
def credit_status(customer):
	require_roles(LIST_ROLES)
	doc = check_customer_scope(customer)
	ctx = get_user_context()
	company = ctx.get("company") or default_company(ctx)
	status = get_credit_status(doc.name, company=company)
	settings = frappe.get_single("SFA Settings")
	status["credit_limit_action"] = settings.credit_limit_action or "Warn"
	status["overdue_invoice_action"] = settings.overdue_invoice_action or "Warn"
	return success(status)
