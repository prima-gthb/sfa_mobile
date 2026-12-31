import json

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow as apply_workflow_transition
from frappe.model.workflow import get_transitions
from frappe.utils import cint, flt, getdate, now_datetime, nowdate

from sfa_mobile.api.v1.common import get_user_context
from sfa_mobile.utils.catalog import default_company, get_allowed_warehouses, resolve_warehouse
from sfa_mobile.utils.context import require_roles, sfa_server_action
from sfa_mobile.utils.response import conflict, exists, success

STOCK_COUNT_ROLES = ("Stock User", "Stock Manager", "System Manager")


def _parse_count_items(items):
	if isinstance(items, str):
		try:
			items = json.loads(items)
		except ValueError:
			frappe.throw(_("Format items tidak valid."), frappe.ValidationError)
	if not isinstance(items, list) or not items:
		frappe.throw(_("Minimal satu item hitung diperlukan."), frappe.ValidationError)
	if len(items) > 1000:
		frappe.throw(_("Maksimal 1000 baris item."), frappe.ValidationError)
	parsed = []
	seen = set()
	for idx, row in enumerate(items, start=1):
		if not isinstance(row, dict):
			frappe.throw(_("Baris #{0} tidak valid.").format(idx), frappe.ValidationError)
		item_code = (row.get("item_code") or "").strip()
		if not item_code:
			frappe.throw(_("Baris #{0}: item_code wajib diisi.").format(idx), frappe.ValidationError)
		if item_code in seen:
			frappe.throw(_("Item {0} duplikat.").format(item_code), frappe.ValidationError)
		seen.add(item_code)
		if "qty" not in row and "counted_qty" not in row:
			frappe.throw(_("Baris #{0}: qty hasil hitung wajib diisi.").format(idx), frappe.ValidationError)
		qty_value = row.get("qty") if "qty" in row else row.get("counted_qty")
		try:
			counted_qty = flt(qty_value)
		except Exception:
			frappe.throw(_("Baris #{0}: qty tidak valid.").format(idx), frappe.ValidationError)
		if counted_qty < 0:
			frappe.throw(_("Baris #{0}: qty tidak boleh negatif.").format(idx), frappe.ValidationError)
		item = frappe.db.get_value(
			"Item",
			item_code,
			["name", "item_name", "stock_uom", "is_stock_item", "disabled"],
			as_dict=True,
		)
		if not item:
			frappe.throw(_("Baris #{0}: Item {1} tidak ditemukan.").format(idx, item_code), frappe.DoesNotExistError)
		if not cint(item.is_stock_item) or cint(item.disabled):
			frappe.throw(_("Baris #{0}: Item {1} bukan item stok aktif.").format(idx, item_code), frappe.ValidationError)
		parsed.append(
			{
				"item_code": item_code,
				"item_name": item.item_name,
				"stock_uom": item.stock_uom,
				"qty": counted_qty,
			}
		)
	return parsed


def _signature(warehouse, posting_date, items):
	return {
		"warehouse": warehouse,
		"posting_date": str(getdate(posting_date)),
		"items": sorted((row["item_code"], round(flt(row["qty"]), 6)) for row in items),
	}


def _doc_signature(doc):
	return {
		"warehouse": doc.set_warehouse,
		"posting_date": str(getdate(doc.posting_date)),
		"items": sorted(
			(row.item_code, round(abs(flt(row.qty)), 6)) for row in doc.get("items") or []
		),
	}


def _doc_data(doc):
	# Blind count: jangan pernah mengirim qty sistem/valuation sebelum atau sesudah approval via API.
	return {
		"name": doc.name,
		"company": doc.company,
		"warehouse": doc.set_warehouse,
		"posting_date": str(doc.posting_date) if doc.posting_date else None,
		"posting_time": str(doc.posting_time) if doc.posting_time else None,
		"docstatus": doc.docstatus,
		"workflow_state": doc.get("workflow_state"),
		"blind_count": cint(doc.get("custom_sfa_blind_count")),
		"uuid": doc.get("custom_sfa_blind_count_uuid"),
		"counted_by": doc.owner,
		"approved_by": doc.get("custom_sfa_approved_by"),
		"approved_at": doc.get("custom_sfa_approved_at"),
		"items": [
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"qty": flt(row.qty),
				"stock_uom": row.stock_uom,
				"warehouse": row.warehouse,
			}
			for row in doc.get("items") or []
		],
	}


def _find_by_uuid(uuid_value):
	if not uuid_value:
		return None
	name = frappe.db.get_value(
		"Stock Reconciliation",
		{"custom_sfa_blind_count_uuid": str(uuid_value)},
		"name",
	)
	return frappe.get_doc("Stock Reconciliation", name) if name else None


def _resolve_warehouse(warehouse, company):
	if not warehouse:
		frappe.throw(_("warehouse wajib diisi."), frappe.ValidationError)
	ctx = get_user_context()
	allowed = get_allowed_warehouses(require=True, company=company, ctx=ctx)
	return resolve_warehouse(
		warehouse, ctx=ctx, company=company, allowed_warehouses=allowed
	)


@frappe.whitelist()
def blind_count_template(company=None, warehouse=None, item_group=None, search=None, limit=500):
	require_roles(STOCK_COUNT_ROLES)
	ctx = get_user_context()
	company = company or default_company(ctx)
	warehouse = _resolve_warehouse(warehouse, company)
	limit = min(max(cint(limit) or 500, 1), 1000)
	filters = {"is_stock_item": 1, "disabled": 0}
	if item_group:
		filters["item_group"] = item_group
	or_filters = None
	if search and str(search).strip():
		like = f"%{str(search).strip()}%"
		or_filters = {"item_name": ["like", like], "item_code": ["like", like]}
	rows = frappe.get_all(
		"Item",
		filters=filters,
		or_filters=or_filters,
		fields=["name", "item_code", "item_name", "stock_uom", "item_group"],
		order_by="item_name asc",
		limit=limit,
	)
	return success(
		{
			"company": company,
			"warehouse": warehouse,
			"system_qty_hidden": True,
			"count": len(rows),
			"items": [
				{
					"item_code": row.name,
					"item_name": row.item_name,
					"stock_uom": row.stock_uom,
					"item_group": row.item_group,
				}
				for row in rows
			],
		}
	)


@frappe.whitelist()
def create_blind_count(
	uuid=None,
	company=None,
	warehouse=None,
	items=None,
	posting_date=None,
	remarks=None,
):
	require_roles(STOCK_COUNT_ROLES)
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	ctx = get_user_context()
	company = company or default_company(ctx)
	warehouse = _resolve_warehouse(warehouse, company)
	parsed_items = _parse_count_items(items)
	posting_date = getdate(posting_date) if posting_date else getdate(nowdate())
	signature = _signature(warehouse, posting_date, parsed_items)
	existing = _find_by_uuid(uuid)
	if existing:
		if _doc_signature(existing) != signature:
			return conflict(
				{
					"stock_reconciliation": _doc_data(existing),
					"conflict": True,
					"reason": "Payload hitung berbeda dengan dokumen server untuk uuid yang sama.",
				}
			)
		return exists({"stock_reconciliation": _doc_data(existing), "conflict": False})
	expense_account = frappe.get_cached_value(
		"Company", company, "stock_adjustment_account"
	) or frappe.get_cached_value("Company", company, "default_expense_account")
	cost_center = frappe.get_cached_value("Company", company, "cost_center")
	payload = {
		"doctype": "Stock Reconciliation",
		"company": company,
		"purpose": "Stock Reconciliation",
		"posting_date": posting_date,
		"posting_time": now_datetime().strftime("%H:%M:%S"),
		"set_posting_time": 1,
		"set_warehouse": warehouse,
		"expense_account": expense_account,
		"cost_center": cost_center,
		"custom_sfa_blind_count": 1,
		"custom_sfa_blind_count_uuid": str(uuid),
		"remarks": remarks,
		"items": [
			{
				"item_code": row["item_code"],
				"item_name": row["item_name"],
				"qty": flt(row["qty"]),
				"warehouse": warehouse,
				"stock_uom": row["stock_uom"],
			}
			for row in parsed_items
		],
	}
	try:
		doc = frappe.get_doc(payload)
		with sfa_server_action("stock_reconciliation", "create_blind_count"):
			doc.insert()
	except frappe.DuplicateEntryError:
		existing = _find_by_uuid(uuid)
		if existing:
			return exists({"stock_reconciliation": _doc_data(existing), "conflict": False})
		raise
	return success({"stock_reconciliation": _doc_data(doc), "conflict": False})


@frappe.whitelist()
def submit_blind_count(name=None):
	require_roles(STOCK_COUNT_ROLES)
	if not name or not frappe.db.exists("Stock Reconciliation", name):
		frappe.throw(_("Stock Reconciliation tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Stock Reconciliation", name)
	doc.check_permission("read")
	if not cint(doc.get("custom_sfa_blind_count")):
		frappe.throw(_("Dokumen ini bukan Stock Reconciliation blind count SFA."), frappe.ValidationError)
	if doc.docstatus == 1:
		return exists({"stock_reconciliation": _doc_data(doc)})
	transitions = get_transitions(doc)
	if not any(row.get("action") == "Ajukan Hitung" for row in transitions):
		frappe.throw(
			_("Hitung stok tidak dapat diajukan pada status {0}.").format(
				doc.get("workflow_state") or "-"
			),
			frappe.ValidationError,
		)
	updated = apply_workflow_transition(doc, "Ajukan Hitung")
	updated.reload()
	return success({"stock_reconciliation": _doc_data(updated)})


@frappe.whitelist()
def review_blind_count(name=None, action=None):
	require_roles(("Stock Manager", "System Manager"))
	if not name or not frappe.db.exists("Stock Reconciliation", name):
		frappe.throw(_("Stock Reconciliation tidak ditemukan."), frappe.DoesNotExistError)
	if action not in ("Setujui Hitung", "Tolak Hitung"):
		frappe.throw(_("Aksi review tidak valid."), frappe.ValidationError)
	doc = frappe.get_doc("Stock Reconciliation", name)
	doc.check_permission("read")
	transitions = get_transitions(doc)
	if not any(row.get("action") == action for row in transitions):
		frappe.throw(
			_("Aksi {0} tidak diizinkan pada status {1}.").format(
				action, doc.get("workflow_state") or "-"
			),
			frappe.ValidationError,
		)
	updated = apply_workflow_transition(doc, action)
	updated.reload()
	return success({"stock_reconciliation": _doc_data(updated)})
