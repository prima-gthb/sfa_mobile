import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime, nowdate
from erpnext import get_company_currency
from erpnext.selling.doctype.customer.customer import (
	get_credit_limit,
	get_customer_outstanding,
	is_sales_order_credit_check_bypassed,
)
from erpnext.setup.utils import get_exchange_rate
from erpnext.stock.doctype.price_list.price_list import get_price_list_details
from erpnext.stock.get_item_details import get_item_details

from sfa_mobile.utils.context import get_user_context, require_user_permissions
from sfa_mobile.utils.native_fields import shape_warehouse_row

ITEM_SYNC_FIELDS = [
	"name",
	"item_code",
	"item_name",
	"item_group",
	"stock_uom",
	"sales_uom",
	"is_stock_item",
	"disabled",
	"has_batch_no",
	"has_serial_no",
	"brand",
	"image",
]

WAREHOUSE_FIELDS = ["name", "warehouse_name", "company", "warehouse_type"]

PRICING_RULE_FIELDS = [
	"name",
	"title",
	"rule_description",
	"rate_or_discount",
	"rate",
	"discount_percentage",
	"discount_amount",
	"min_qty",
	"max_qty",
	"min_amt",
	"max_amt",
	"valid_from",
	"valid_upto",
	"free_item",
	"free_qty",
	"free_item_uom",
	"price_or_product_discount",
	"promotional_scheme",
	"promotional_scheme_id",
	"apply_on",
	"applicable_for",
]


def default_company(ctx=None):
	ctx = ctx or get_user_context()
	return ctx.get("company") or frappe.db.get_single_value("SFA Settings", "default_company") or frappe.db.get_value("Company", {}, "name")


def _expand_warehouse_names(names):
	expanded = set()
	for name in names:
		if not frappe.db.exists("Warehouse", name):
			continue
		expanded.add(name)
		is_group = frappe.db.get_value("Warehouse", name, "is_group")
		if is_group:
			try:
				expanded.update(frappe.db.get_descendants("Warehouse", name) or [])
			except Exception:
				pass
	return expanded


def get_allowed_warehouses(require=False, company=None, ctx=None):
	"""Warehouses the current user may see (intersection of User Permission Warehouse and company)."""
	ctx = ctx or get_user_context()
	company = company or ctx.get("company")
	allowed = ctx.get("warehouses")
	if allowed is None:
		filters = {"is_group": 0, "disabled": 0}
		if company:
			filters["company"] = company
		return [
			shape_warehouse_row(row)
			for row in frappe.get_all(
				"Warehouse",
				filters=filters,
				fields=WAREHOUSE_FIELDS,
				order_by="name asc",
				limit=500,
			)
		]
	if not allowed:
		if require:
			frappe.throw(
				_("User Permission Warehouse belum diatur untuk akun ini."),
				frappe.PermissionError,
			)
		return []
	names = _expand_warehouse_names(allowed)
	if not names:
		if require:
			frappe.throw(
				_("User Permission Warehouse belum diatur untuk akun ini."),
				frappe.PermissionError,
			)
		return []
	filters = {"name": ["in", list(names)], "disabled": 0, "is_group": 0}
	if company:
		filters["company"] = company
	warehouses = frappe.get_all(
		"Warehouse",
		filters=filters,
		fields=WAREHOUSE_FIELDS,
		order_by="name asc",
		limit=500,
	)
	if require and not warehouses:
		frappe.throw(
			_("Tidak ada gudang yang diizinkan untuk akun ini."),
			frappe.PermissionError,
		)
	return [shape_warehouse_row(row) for row in warehouses]


def default_warehouse_for_user(user=None):
	user = user or frappe.session.user
	if not user or user in ("Administrator", "Guest"):
		return None
	rows = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "Warehouse", "is_default": 1},
		fields=["for_value"],
		order_by="modified desc",
		limit=20,
	)
	return next((row.for_value for row in rows if row.for_value), None)


def resolve_warehouse(warehouse=None, ctx=None, company=None, allowed_warehouses=None):
	allowed = allowed_warehouses if allowed_warehouses is not None else get_allowed_warehouses(require=True, company=company, ctx=ctx)
	names = [row["name"] for row in allowed]
	if warehouse:
		if warehouse not in names:
			frappe.throw(
				_("Gudang {0} berada di luar izin Anda.").format(warehouse),
				frappe.PermissionError,
			)
		return warehouse
	if not names:
		frappe.throw(_("Gudang belum diatur untuk akun ini."), frappe.ValidationError)
	ctx = ctx or get_user_context()
	default = default_warehouse_for_user(ctx.get("user") or frappe.session.user)
	if default and default in names:
		return default
	non_vehicle = [row["name"] for row in allowed if not row.get("is_vehicle")]
	return (non_vehicle or names)[0]


def get_item_barcodes(item_codes):
	result = {}
	if not item_codes:
		return result
	rows = frappe.get_all(
		"Item Barcode",
		filters={"parent": ["in", list(item_codes)]},
		fields=["parent", "barcode", "barcode_type", "uom"],
		limit=10000,
	)
	for row in rows:
		result.setdefault(row.parent, []).append(
			{"barcode": row.barcode, "barcode_type": row.barcode_type, "uom": row.uom}
		)
	return result


def get_item_uoms(item_codes, stock_uoms=None):
	result = {}
	if not item_codes:
		return result
	stock_uoms = stock_uoms or {}
	rows = frappe.get_all(
		"UOM Conversion Detail",
		filters={"parent": ["in", list(item_codes)]},
		fields=["parent", "uom", "conversion_factor"],
		limit=10000,
	)
	for row in rows:
		result.setdefault(row.parent, []).append(
			{"uom": row.uom, "conversion_factor": flt(row.conversion_factor) or 1}
		)
	for code in item_codes:
		uoms = result.setdefault(code, [])
		stock_uom = stock_uoms.get(code)
		if stock_uom and not any(row["uom"] == stock_uom for row in uoms):
			uoms.insert(0, {"uom": stock_uom, "conversion_factor": 1})
	return result


def get_stock_for_items(item_codes, warehouses, extra_warehouses=None):
	"""
	Stock summary per allowed warehouse.
	available_qty = actual_qty - reserved_qty (per requirement); projected_qty returned as standard.
	"""
	item_codes = list(dict.fromkeys(item_codes))
	warehouse_rows = []
	seen = set()
	for row in list(warehouses or []) + list(extra_warehouses or []):
		if row["name"] not in seen:
			seen.add(row["name"])
			warehouse_rows.append(row)
	if not item_codes or not warehouse_rows:
		return {}
	wh_names = [row["name"] for row in warehouse_rows]
	bins = frappe.get_all(
		"Bin",
		filters={"item_code": ["in", item_codes], "warehouse": ["in", wh_names]},
		fields=["item_code", "warehouse", "actual_qty", "reserved_qty", "projected_qty"],
		limit=100000,
	)
	bin_map = {(row.item_code, row.warehouse): row for row in bins}
	wh_meta = {row["name"]: row for row in warehouse_rows}
	result = {}
	for item_code in item_codes:
		by_warehouse = []
		total_actual = total_reserved = total_available = total_projected = 0.0
		for wh in wh_names:
			row = bin_map.get((item_code, wh))
			actual = flt(row.actual_qty) if row else 0.0
			reserved = flt(row.reserved_qty) if row else 0.0
			projected = flt(row.projected_qty) if row else 0.0
			available = actual - reserved
			total_actual += actual
			total_reserved += reserved
			total_available += available
			total_projected += projected
			by_warehouse.append(
				{
					"warehouse": wh,
					"warehouse_name": wh_meta[wh].get("warehouse_name") or wh,
					"company": wh_meta[wh].get("company"),
					"actual_qty": actual,
					"reserved_qty": reserved,
					"available_qty": available,
					"projected_qty": projected,
					"warehouse_type": wh_meta[wh].get("warehouse_type"),
					"is_vehicle": bool(wh_meta[wh].get("is_vehicle")),
				}
			)
		result[item_code] = {
			"actual_qty": total_actual,
			"reserved_qty": total_reserved,
			"available_qty": total_available,
			"projected_qty": total_projected,
			"by_warehouse": by_warehouse,
		}
	return result


def _price_list_for_customer(customer_doc):
	if customer_doc and customer_doc.get("default_price_list"):
		return customer_doc.default_price_list
	price_list = frappe.db.get_single_value("Selling Settings", "selling_price_list")
	if price_list:
		return price_list
	if frappe.db.exists("Price List", "Standard Selling"):
		return "Standard Selling"
	frappe.throw(_("Price List default belum diatur."), frappe.ValidationError)


def get_pricing_details(
	item_code,
	customer=None,
	customer_doc=None,
	company=None,
	qty=1,
	uom=None,
	warehouse=None,
	transaction_date=None,
	tax_category=None,
):
	"""Server-side price, discount and promo via ERPNext pricing engine."""
	if customer and not customer_doc:
		customer_doc = frappe.get_doc("Customer", customer)
	company = company or default_company()
	price_list = _price_list_for_customer(customer_doc)
	price_list_details = get_price_list_details(price_list)
	company_currency = get_company_currency(company)
	price_list_currency = price_list_details.get("currency") or company_currency
	transaction_date = getdate(transaction_date or nowdate())
	conversion_rate = get_exchange_rate(price_list_currency, company_currency, transaction_date)
	if not conversion_rate:
		conversion_rate = 1
	args = frappe._dict(
		{
			"doctype": "Sales Order",
			"item_code": item_code,
			"qty": flt(qty) or 1,
			"uom": uom,
			"warehouse": warehouse,
			"customer": customer,
			"company": company,
			"currency": price_list_currency,
			"conversion_rate": conversion_rate,
			"selling_price_list": price_list,
			"price_list": price_list,
			"price_list_currency": price_list_currency,
			"plc_conversion_rate": 1,
			"transaction_date": transaction_date,
			"ignore_pricing_rule": 0,
			"update_stock": 0,
			"is_pos": 0,
			"tax_category": tax_category,
		}
	)
	out = get_item_details(args)
	rule_names = []
	raw_rules = out.get("pricing_rules")
	if raw_rules:
		try:
			parsed = json.loads(raw_rules) if isinstance(raw_rules, str) else raw_rules
			if isinstance(parsed, list):
				rule_names = [str(name) for name in parsed if name]
		except (TypeError, ValueError):
			rule_names = []
	rules = []
	if rule_names:
		rows = frappe.get_all(
			"Pricing Rule",
			filters={"name": ["in", rule_names]},
			fields=PRICING_RULE_FIELDS,
			limit=100,
		)
		by_name = {row.name: row for row in rows}
		for name in rule_names:
			row = by_name.get(name)
			if not row:
				continue
			rules.append(
				{
					"name": row.name,
					"title": row.title,
					"description": row.rule_description,
					"rate_or_discount": row.rate_or_discount,
					"rate": flt(row.rate),
					"discount_percentage": flt(row.discount_percentage),
					"discount_amount": flt(row.discount_amount),
					"min_qty": flt(row.min_qty) if row.min_qty else None,
					"valid_from": str(row.valid_from) if row.valid_from else None,
					"valid_upto": str(row.valid_upto) if row.valid_upto else None,
					"free_item": row.free_item,
					"free_qty": flt(row.free_qty) if row.free_qty else None,
					"free_item_uom": row.free_item_uom,
					"promotional_scheme": row.promotional_scheme,
					"promotional_scheme_id": row.promotional_scheme_id,
					"price_or_product_discount": row.price_or_product_discount,
					"apply_on": row.apply_on,
					"applicable_for": row.applicable_for,
				}
			)
	price_list_rate = flt(out.get("price_list_rate"))
	margin_type = out.get("margin_type")
	margin_value = flt(out.get("margin_rate_or_amount"))
	rate_with_margin = price_list_rate
	if margin_type == "Percentage":
		rate_with_margin = price_list_rate * (1 + margin_value / 100.0)
	elif margin_type == "Amount":
		rate_with_margin = price_list_rate + margin_value
	discount_amount = flt(out.get("discount_amount"))
	computed_rate = flt(out.get("rate"))
	if not computed_rate:
		computed_rate = rate_with_margin - discount_amount
	if not computed_rate and price_list_rate and not discount_amount:
		computed_rate = price_list_rate
	free_items = []
	for row in out.get("free_item_data") or []:
		free_items.append(
			{
				"item_code": row.get("item_code"),
				"item_name": row.get("item_name"),
				"qty": flt(row.get("qty")),
				"uom": row.get("uom"),
				"conversion_factor": flt(row.get("conversion_factor")) or 1,
				"rate": flt(row.get("rate")),
				"price_list_rate": flt(row.get("price_list_rate")),
				"pricing_rules": row.get("pricing_rules"),
				"is_free_item": 1,
			}
		)
	return {
		"item_code": out.get("item_code") or item_code,
		"item_name": out.get("item_name"),
		"description": out.get("description"),
		"image": out.get("image"),
		"item_group": frappe.db.get_value("Item", item_code, "item_group"),
		"brand": frappe.db.get_value("Item", item_code, "brand"),
		"stock_uom": out.get("stock_uom"),
		"uom": out.get("uom"),
		"conversion_factor": flt(out.get("conversion_factor")) or 1,
		"stock_qty": flt(out.get("stock_qty")),
		"price_list": price_list,
		"price_list_currency": price_list_currency,
		"currency": out.get("currency") or price_list_currency,
		"conversion_rate": flt(out.get("conversion_rate")) or conversion_rate,
		"price_list_rate": price_list_rate,
		"rate": computed_rate,
		"discount_percentage": flt(out.get("discount_percentage")),
		"discount_amount": discount_amount,
		"pricing_rule_for": out.get("pricing_rule_for"),
		"has_pricing_rule": cint(out.get("has_pricing_rule")),
		"pricing_rules_raw": raw_rules if isinstance(raw_rules, str) else "",
		"pricing_rules": rules,
		"item_tax_template": out.get("item_tax_template"),
		"item_tax_rate": out.get("item_tax_rate"),
		"promo": {
			"has_promo": bool(rules or free_items),
			"rules": rules,
			"free_items": free_items,
		},
		"margin_type": margin_type,
		"margin_rate_or_amount": margin_value,
	}


def get_overdue_invoices(customer, company=None, limit=100):
	company = company or default_company()
	today = getdate(nowdate())
	rows = frappe.get_all(
		"Sales Invoice",
		filters={
			"customer": customer,
			"company": company,
			"docstatus": 1,
			"outstanding_amount": [">", 0],
			"due_date": ["<", today],
			"is_return": 0,
		},
		fields=["name", "posting_date", "due_date", "outstanding_amount", "grand_total", "currency"],
		order_by="due_date asc, name asc",
		limit=min(max(cint(limit) or 100, 1), 500),
	)
	result = []
	for row in rows:
		result.append(
			{
				"name": row.name,
				"posting_date": str(row.posting_date) if row.posting_date else None,
				"due_date": str(row.due_date) if row.due_date else None,
				"outstanding_amount": flt(row.outstanding_amount),
				"grand_total": flt(row.grand_total),
				"currency": row.currency,
			}
		)
	return result


def get_credit_status(customer, company=None, extra_amount=0):
	company = company or default_company()
	credit_limit = flt(get_credit_limit(customer, company))
	bypass = bool(is_sales_order_credit_check_bypassed(customer, company))
	outstanding = flt(
		get_customer_outstanding(customer, company, ignore_outstanding_sales_order=bypass)
	)
	extra_amount = flt(extra_amount)
	projected = outstanding + extra_amount
	exceeded = bool(credit_limit > 0 and not bypass and projected > credit_limit)
	overdue_invoices = get_overdue_invoices(customer, company)
	overdue_amount = round(sum(flt(row["outstanding_amount"]) for row in overdue_invoices), 2)
	return {
		"customer": customer,
		"company": company,
		"credit_limit": credit_limit,
		"outstanding": outstanding,
		"extra_amount": extra_amount,
		"projected_outstanding": projected,
		"remaining": (credit_limit - outstanding) if credit_limit > 0 else None,
		"bypass": bypass,
		"exceeded": exceeded,
		"exceed_amount": max(0.0, projected - credit_limit) if exceeded else 0.0,
		"overdue": bool(overdue_invoices),
		"overdue_count": len(overdue_invoices),
		"overdue_amount": overdue_amount,
		"overdue_invoices": overdue_invoices,
	}


def get_stock_warning_rows(rows, warehouses, customer, company, total_amount=0):
	warnings = []
	settings = frappe.get_single("SFA Settings")
	if cint(settings.stock_warning):
		item_codes = [row["item_code"] for row in rows if row.get("item_code")]
		stock_map = get_stock_for_items(item_codes, warehouses)
		required = {}
		for row in rows:
			key = (row["item_code"], row.get("warehouse"))
			required[key] = required.get(key, 0.0) + flt(row.get("stock_qty") or row.get("qty"))
		for row in rows:
			item_code = row["item_code"]
			warehouse = row.get("warehouse")
			if not warehouse:
				continue
			stock = stock_map.get(item_code, {})
			wh_row = next(
				(w for w in stock.get("by_warehouse", []) if w["warehouse"] == warehouse),
				None,
			)
			available = flt(wh_row.get("available_qty")) if wh_row else 0.0
			needed = flt(required.get((item_code, warehouse)))
			if needed > available:
				warnings.append(
					{
						"type": "stock",
						"code": "insufficient_stock",
						"item_code": item_code,
						"item_name": row.get("item_name") or item_code,
						"warehouse": warehouse,
						"required_qty": needed,
						"available_qty": available,
						"shortage_qty": needed - available,
						"uom": frappe.db.get_value("Item", item_code, "stock_uom"),
						"message": _(
							"Stok {0} di {1} kurang: butuh {2}, tersedia {3}."
						).format(item_code, warehouse, needed, available),
					}
				)
	credit = get_credit_status(customer, company, extra_amount=total_amount)
	if credit["exceeded"]:
		warnings.append(
			{
				"type": "credit",
				"code": "credit_limit_exceeded",
				"credit_limit": credit["credit_limit"],
				"outstanding": credit["outstanding"],
				"order_total": flt(total_amount),
				"projected_outstanding": credit["projected_outstanding"],
				"exceed_amount": credit["exceed_amount"],
				"message": _(
					"Limit piutang terlampaui: limit {0}, proyeksi piutang {1}."
				).format(credit["credit_limit"], credit["projected_outstanding"]),
			}
		)
	if credit["overdue"]:
		warnings.append(
			{
				"type": "credit",
				"code": "overdue_invoice",
				"overdue_count": credit["overdue_count"],
				"overdue_amount": credit["overdue_amount"],
				"invoices": [row["name"] for row in credit["overdue_invoices"]],
				"message": _(
					"Customer memiliki {0} invoice overdue dengan total {1}."
				).format(credit["overdue_count"], credit["overdue_amount"]),
			}
		)
	return warnings, credit


def get_inactive_item_codes(limit=5000):
	"""Item codes that must be removed from mobile caches (disabled or not saleable)."""
	rows = frappe.get_all(
		"Item",
		or_filters=[["disabled", "=", 1], ["is_sales_item", "=", 0]],
		pluck="name",
		limit=limit,
	)
	return list(rows)


def item_cursor_filter(cursor):
	if not cursor:
		return None
	return [
		["modified", ">", cursor["modified"]],
		"or",
		[["modified", "=", cursor["modified"]], "and", ["name", ">", cursor["name"]]],
	]


def get_item_list_for_sync(limit=1000, cursor=None):
	# Include disabled items so mobile caches receive deactivations, including incremental pulls.
	items = frappe.get_all(
		"Item",
		filters={"is_sales_item": 1},
		or_filters=[item_cursor_filter(cursor)] if cursor else None,
		fields=[*ITEM_SYNC_FIELDS, "modified"],
		limit=limit,
		order_by="modified asc, name asc",
	)
	item_names = [row.name for row in items]
	barcodes = get_item_barcodes(item_names)
	uoms = get_item_uoms(item_names, {row.name: row.stock_uom for row in items})
	for row in items:
		row["barcodes"] = barcodes.get(row.name, [])
		row["uoms"] = uoms.get(row.name, [])
	return items
