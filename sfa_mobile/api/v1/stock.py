import frappe
from frappe.utils import cint, flt, nowdate

from sfa_mobile.api.v1.common import get_user_context, server_time
from sfa_mobile.utils.catalog import (
	ITEM_SYNC_FIELDS,
	default_company,
	get_allowed_warehouses,
	get_item_barcodes,
	get_item_uoms,
	get_pricing_details,
	get_stock_for_items,
	resolve_warehouse,
)
from sfa_mobile.utils.context import check_customer_scope, require_roles
from sfa_mobile.utils.response import success

STOCK_ROLES = ("Sales User", "Canvasser", "Sales Manager")


def _find_items(search=None, barcode=None, limit=30, active_only=True):
	limit = min(max(cint(limit) or 30, 1), 100)
	fields = ITEM_SYNC_FIELDS
	saleable = {"is_sales_item": 1}
	if active_only:
		saleable["disabled"] = 0
	if barcode:
		codes = frappe.get_all(
			"Item Barcode",
			filters={"barcode": str(barcode).strip()},
			fields=["parent"],
			limit=limit,
		)
		if not codes:
			return []
		filters = dict(saleable, name=["in", [row.parent for row in codes]])
		return frappe.get_list(
			"Item", filters=filters, fields=fields, limit_page_length=limit
		)
	if search:
		term = str(search).strip()
		if not term:
			return []
		barcode_codes = [
			row.parent
			for row in frappe.get_all(
				"Item Barcode", filters={"barcode": term}, fields=["parent"], limit=10
			)
		]
		if barcode_codes:
			filters = dict(saleable, name=["in", barcode_codes])
			return frappe.get_list(
				"Item", filters=filters, fields=fields, limit_page_length=limit
			)
		like = f"%{term}%"
		or_filters = {
			"item_name": ["like", like],
			"item_code": ["like", like],
			"item_group": ["like", like],
			"brand": ["like", like],
		}
		return frappe.get_list(
			"Item",
			filters=saleable,
			or_filters=or_filters,
			fields=fields,
			order_by="item_name asc",
			limit_page_length=limit,
		)
	return frappe.get_list(
		"Item",
		filters=saleable,
		fields=fields,
		order_by="item_name asc",
		limit_page_length=limit,
	)


def _shape_item(item, pricing, stock, barcodes, uoms, customer=None, selected_warehouse=None):
	pricing = pricing or {}
	conversion_factor = flt(pricing.get("conversion_factor")) or 1
	stock = stock or {
		"actual_qty": 0.0,
		"reserved_qty": 0.0,
		"available_qty": 0.0,
		"projected_qty": 0.0,
		"by_warehouse": [],
	}
	stock = dict(stock)
	stock["by_warehouse"] = [dict(row) for row in stock.get("by_warehouse", [])]
	stock["uom"] = pricing.get("uom") or item.stock_uom
	stock["conversion_factor"] = conversion_factor
	stock["available_in_uom"] = flt(stock.get("available_qty")) / conversion_factor
	for row in stock["by_warehouse"]:
		row["available_in_uom"] = flt(row.get("available_qty")) / conversion_factor
		row["uom"] = stock["uom"]
	return {
		"name": item.name,
		"item_code": item.item_code,
		"item_name": item.item_name,
		"item_group": item.item_group,
		"brand": item.brand,
		"image": item.image,
		"stock_uom": item.stock_uom,
		"sales_uom": item.sales_uom,
		"is_stock_item": cint(item.is_stock_item),
		"disabled": cint(item.disabled),
		"has_batch_no": cint(item.has_batch_no),
		"has_serial_no": cint(item.has_serial_no),
		"barcodes": barcodes.get(item.name, []),
		"uoms": uoms.get(item.name, []),
		"customer": customer,
		"warehouse": selected_warehouse,
		"price": {
			"price_list": pricing["price_list"],
			"price_list_currency": pricing["price_list_currency"],
			"currency": pricing["currency"],
			"price_list_rate": pricing["price_list_rate"],
			"rate": pricing["rate"],
			"discount_percentage": pricing["discount_percentage"],
			"discount_amount": pricing["discount_amount"],
			"pricing_rule_for": pricing["pricing_rule_for"],
			"has_pricing_rule": pricing["has_pricing_rule"],
			"uom": pricing["uom"],
			"conversion_factor": conversion_factor,
			"stock_qty": flt(pricing["stock_qty"]),
		}
		if pricing
		else None,
		"promo": pricing.get("promo")
		or {"has_promo": False, "rules": [], "free_items": []},
		"stock": stock,
	}


def _build_response(items, customer, customer_doc, company, ctx, allowed, selected_warehouse, warehouses_for_stock, qty, uom):
	item_codes = [row.name for row in items]
	stock_map = get_stock_for_items(item_codes, warehouses_for_stock)
	barcodes = get_item_barcodes(item_codes)
	uoms = get_item_uoms(item_codes, {row.name: row.stock_uom for row in items})
	price_warehouse = selected_warehouse or (warehouses_for_stock[0]["name"] if warehouses_for_stock else None)
	data_items = []
	price_list = None
	for item in items:
		pricing = None
		if not cint(item.disabled):
			pricing = get_pricing_details(
				item.name,
				customer=customer,
				customer_doc=customer_doc,
				company=company,
				qty=qty,
				uom=uom,
				warehouse=price_warehouse,
				transaction_date=nowdate(),
			)
			price_list = pricing["price_list"]
		data_items.append(
			_shape_item(
				item,
				pricing,
				stock_map.get(item.name),
				barcodes,
				uoms,
				customer=customer,
				selected_warehouse=selected_warehouse,
			)
		)
	settings = frappe.get_single("SFA Settings")
	return success(
		{
			"server_time": server_time(),
			"synced_at": server_time(),
			"customer": customer,
			"price_list": price_list,
			"company": company,
			"warehouse": selected_warehouse,
			"warehouses": allowed,
			"stock_warehouses": warehouses_for_stock,
			"items": data_items,
			"count": len(data_items),
			"settings": {
				"stock_warning": cint(settings.stock_warning),
				"credit_limit_action": settings.credit_limit_action,
				"offline_stock_max_age_hours": cint(settings.offline_stock_max_age_hours),
				"currency": settings.currency,
			},
		}
	)


def _prepare_scope(customer=None, warehouse=None):
	ctx = get_user_context()
	company = default_company(ctx)
	allowed = get_allowed_warehouses(
		require=True, company=ctx.get("company") or company, ctx=ctx
	)
	selected_warehouse = None
	if warehouse:
		selected_warehouse = resolve_warehouse(
			warehouse, ctx=ctx, company=ctx.get("company") or company, allowed_warehouses=allowed
		)
	warehouses_for_stock = (
		[row for row in allowed if row["name"] == selected_warehouse]
		if selected_warehouse
		else allowed
	)
	customer_doc = check_customer_scope(customer) if customer else None
	return ctx, company, allowed, selected_warehouse, warehouses_for_stock, customer_doc


@frappe.whitelist()
def search_items(
	search=None,
	barcode=None,
	customer=None,
	warehouse=None,
	qty=1,
	uom=None,
	limit=30,
	active_only=1,
):
	require_roles(STOCK_ROLES)
	ctx, company, allowed, selected_warehouse, warehouses_for_stock, customer_doc = _prepare_scope(
		customer=customer, warehouse=warehouse
	)
	items = _find_items(
		search=search,
		barcode=barcode,
		limit=limit,
		active_only=bool(cint(active_only)),
	)
	return _build_response(
		items,
		customer,
		customer_doc,
		company,
		ctx,
		allowed,
		selected_warehouse,
		warehouses_for_stock,
		flt(qty) or 1,
		uom,
	)


@frappe.whitelist()
def item_detail(item_code, customer=None, warehouse=None, qty=1, uom=None, active_only=1):
	require_roles(STOCK_ROLES)
	if not item_code:
		frappe.throw("item_code wajib diisi.", frappe.ValidationError)
	ctx, company, allowed, selected_warehouse, warehouses_for_stock, customer_doc = _prepare_scope(
		customer=customer, warehouse=warehouse
	)
	item_filters = {"name": item_code, "is_sales_item": 1}
	if cint(active_only):
		item_filters["disabled"] = 0
	items = frappe.get_list(
		"Item",
		filters=item_filters,
		fields=ITEM_SYNC_FIELDS,
		limit_page_length=1,
	)
	if not items:
		frappe.throw("Item tidak ditemukan.", frappe.DoesNotExistError)
	result = _build_response(
		items,
		customer,
		customer_doc,
		company,
		ctx,
		allowed,
		selected_warehouse,
		warehouses_for_stock,
		flt(qty) or 1,
		uom,
	)
	payload = result["data"]
	payload["item"] = payload["items"][0] if payload["items"] else None
	return result


@frappe.whitelist()
def availability(item_code, customer=None, warehouse=None, qty=1, uom=None, active_only=1):
	return item_detail(
		item_code=item_code,
		customer=customer,
		warehouse=warehouse,
		qty=qty,
		uom=uom,
		active_only=active_only,
	)
