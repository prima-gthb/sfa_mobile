import json

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate, now_datetime, nowdate

from sfa_mobile.utils.catalog import (
	get_allowed_warehouses,
	get_pricing_details,
	get_stock_for_items,
)
from sfa_mobile.utils.context import get_user_context, require_roles
from sfa_mobile.utils.native_fields import (
	VEHICLE_WAREHOUSE_TYPE,
	canvass_purpose_for_stock_entry,
	is_vehicle_warehouse_name,
	stock_entry_type_for_purpose,
)
from sfa_mobile.utils.sales_team import attach_sales_person, get_sales_person

SESSION_FIELDS = [
	"name",
	"uuid",
	"session_date",
	"sales_person",
	"employee",
	"user",
	"company",
	"vehicle_warehouse",
	"status",
	"opened_at",
	"closed_at",
	"opening_cash",
	"total_invoiced",
	"total_collected",
	"total_returns",
	"cash_expected",
	"deposited_amount",
	"variance_amount",
	"load_stock_entry",
	"return_stock_entry",
	"reconciled_by",
	"reconciled_at",
	"notes",
	"reconcile_notes",
]

INVOICE_BRIEF_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"posting_date",
	"due_date",
	"status",
	"docstatus",
	"is_return",
	"return_against",
	"currency",
	"net_total",
	"base_net_total",
	"total_taxes_and_charges",
	"base_total_taxes_and_charges",
	"grand_total",
	"base_grand_total",
	"rounded_total",
	"outstanding_amount",
	"paid_amount",
	"update_stock",
	"set_warehouse",
	"custom_sfa_uuid",
	"custom_sfa_canvass_session",
	"custom_sfa_canvass_payment_type",
	"custom_sfa_credit_flag",
	"custom_sfa_split_invoice_flag",
	"custom_sfa_split_invoice_total",
	"custom_sfa_split_invoice_count",
	"custom_sfa_requires_escalation",
	"custom_sfa_escalation_reason",
	"custom_sfa_store_visit",
	"workflow_state",
	"creation",
	"modified",
]

INVOICE_ITEM_FIELDS = [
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
	"income_account",
	"cost_center",
	"pricing_rules",
	"is_free_item",
]

STOCK_ENTRY_BRIEF_FIELDS = [
	"name",
	"custom_sfa_uuid",
	"custom_sfa_canvass_session",
	"stock_entry_type",
	"purpose",
	"company",
	"from_warehouse",
	"to_warehouse",
	"posting_date",
	"docstatus",
	"creation",
	"modified",
]

PAYMENT_BRIEF_FIELDS = [
	"name",
	"custom_sfa_uuid",
	"custom_sfa_canvass_session",
	"custom_sfa_sales_person",
	"custom_sfa_receipt_no",
	"party",
	"party_name",
	"company",
	"posting_date",
	"mode_of_payment",
	"paid_amount",
	"received_amount",
	"base_received_amount",
	"reference_no",
	"reference_date",
	"remarks",
	"status",
	"docstatus",
	"creation",
]


def find_session_by_uuid(uuid_value):
	if not uuid_value:
		return None
	name = frappe.db.get_value("Canvass Session", {"uuid": str(uuid_value)}, "name")
	return frappe.get_doc("Canvass Session", name) if name else None


def find_invoice_by_uuid(uuid_value):
	if not uuid_value:
		return None
	name = frappe.db.get_value("Sales Invoice", {"custom_sfa_uuid": str(uuid_value)}, "name")
	return frappe.get_doc("Sales Invoice", name) if name else None


def find_stock_entry_by_uuid(uuid_value):
	if not uuid_value:
		return None
	name = frappe.db.get_value("Stock Entry", {"custom_sfa_uuid": str(uuid_value)}, "name")
	return frappe.get_doc("Stock Entry", name) if name else None


def open_session_for_user(user=None):
	user = user or frappe.session.user
	name = frappe.db.get_value(
		"Canvass Session",
		{"user": user, "status": "Open"},
		"name",
		order_by="opened_at desc, creation desc",
	)
	return frappe.get_doc("Canvass Session", name) if name else None


def session_stock_entries(session_name, purpose=None):
	filters = {"custom_sfa_canvass_session": session_name, "docstatus": 1}
	if purpose:
		stock_entry_type = stock_entry_type_for_purpose(purpose)
		if not stock_entry_type:
			return []
		filters["stock_entry_type"] = stock_entry_type
	return frappe.get_all(
		"Stock Entry",
		filters=filters,
		fields=STOCK_ENTRY_BRIEF_FIELDS,
		order_by="creation asc",
		limit=100,
	)


def session_invoice_rows(session_name, include_drafts=False):
	filters = {"custom_sfa_canvass_session": session_name}
	if not include_drafts:
		filters["docstatus"] = 1
	rows = frappe.get_all(
		"Sales Invoice",
		filters=filters,
		fields=INVOICE_BRIEF_FIELDS,
		order_by="creation asc",
		limit=500,
	)
	return attach_sales_person("Sales Invoice", rows, customer_fallback=True)


def session_invoice_names(session_name):
	return frappe.get_all(
		"Sales Invoice", filters={"custom_sfa_canvass_session": session_name}, pluck="name", limit=500
	)


def session_payment_rows(session_name):
	return frappe.get_all(
		"Payment Entry",
		filters={"custom_sfa_canvass_session": session_name},
		fields=PAYMENT_BRIEF_FIELDS,
		order_by="creation asc",
		limit=500,
	)


def compute_session_totals(session_doc):
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"custom_sfa_canvass_session": session_doc.name, "docstatus": 1},
		fields=["name", "is_return", "base_grand_total", "grand_total", "outstanding_amount"],
		limit=1000,
	)
	total_invoiced = 0.0
	total_returns = 0.0
	return_count = 0
	for row in invoices:
		if cint(row.is_return):
			total_returns += abs(flt(row.base_grand_total or row.grand_total))
			return_count += 1
		else:
			total_invoiced += flt(row.base_grand_total or row.grand_total)
	payments = frappe.get_all(
		"Payment Entry",
		filters={"custom_sfa_canvass_session": session_doc.name, "docstatus": 1},
		fields=[
			"name",
			"base_paid_amount",
			"paid_amount",
			"base_received_amount",
			"received_amount",
			"mode_of_payment",
			"payment_type",
		],
		limit=1000,
	)
	mode_names = {row.mode_of_payment for row in payments if row.mode_of_payment}
	mode_types = {}
	if mode_names:
		for row in frappe.get_all(
			"Mode of Payment",
			filters={"name": ["in", list(mode_names)]},
			fields=["name", "type"],
			limit=100,
		):
			mode_types[row.name] = row.type
	total_collected = 0.0
	cash_collected = 0.0
	for row in payments:
		if row.payment_type == "Pay":
			amount = flt(row.base_paid_amount or row.paid_amount or row.base_received_amount or row.received_amount)
		else:
			amount = flt(row.base_received_amount or row.received_amount or row.base_paid_amount or row.paid_amount)
		sign = -1.0 if row.payment_type == "Pay" else 1.0
		total_collected += amount * sign
		if mode_types.get(row.mode_of_payment) == "Cash" or row.mode_of_payment == "Cash":
			cash_collected += amount * sign
	# Retur nota kredit hanya mengurangi piutang; kas hanya berkurang lewat Payment Entry Pay nyata.
	cash_expected = flt(session_doc.opening_cash) + cash_collected
	deposited = flt(session_doc.deposited_amount)
	variance = cash_expected - deposited if session_doc.status in ("Closed", "Reconciled") else 0.0
	return {
		"total_invoiced": round(total_invoiced, 2),
		"total_collected": round(total_collected, 2),
		"total_returns": round(total_returns, 2),
		"cash_collected": round(cash_collected, 2),
		"cash_expected": round(cash_expected, 2),
		"variance_amount": round(variance, 2),
		"invoice_count": len(invoices) - return_count,
		"return_count": return_count,
		"payment_count": len(payments),
	}


def apply_session_totals(session_doc):
	totals = compute_session_totals(session_doc)
	session_doc.total_invoiced = totals["total_invoiced"]
	session_doc.total_collected = totals["total_collected"]
	session_doc.total_returns = totals["total_returns"]
	session_doc.cash_expected = totals["cash_expected"]
	session_doc.variance_amount = totals["variance_amount"]
	return totals


def vehicle_stock_rows(warehouse):
	if not warehouse:
		return []
	bins = frappe.get_all(
		"Bin",
		filters={"warehouse": warehouse},
		fields=["item_code", "actual_qty", "reserved_qty", "projected_qty", "valuation_rate"],
		order_by="item_code asc",
		limit=5000,
	)
	item_codes = [row.item_code for row in bins]
	item_meta = {}
	if item_codes:
		for row in frappe.get_all(
			"Item",
			filters={"name": ["in", item_codes]},
			fields=["name", "item_name", "stock_uom"],
			limit=5000,
		):
			item_meta[row.name] = row
	result = []
	for row in bins:
		actual = flt(row.actual_qty)
		reserved = flt(row.reserved_qty)
		if abs(actual) < 0.0001 and abs(reserved) < 0.0001:
			continue
		meta = item_meta.get(row.item_code)
		result.append(
			{
				"item_code": row.item_code,
				"item_name": meta.item_name if meta else row.item_code,
				"uom": meta.stock_uom if meta else None,
				"warehouse": warehouse,
				"actual_qty": actual,
				"reserved_qty": reserved,
				"available_qty": actual - reserved,
				"projected_qty": flt(row.projected_qty),
				"valuation_rate": flt(row.valuation_rate),
			}
		)
	return result


def vehicle_has_stock(warehouse):
	if not warehouse:
		return False
	for row in frappe.get_all(
		"Bin", filters={"warehouse": warehouse}, fields=["item_code", "actual_qty"], limit=5000
	):
		if abs(flt(row.actual_qty)) > 0.0001:
			return True
	return False


def allowed_warehouse_rows(ctx, company=None, require=True):
	return get_allowed_warehouses(require=require, company=company or ctx.get("company"), ctx=ctx)


def validate_vehicle_warehouse(warehouse, ctx, company=None):
	allowed = allowed_warehouse_rows(ctx, company=company, require=True)
	names = {row["name"] for row in allowed}
	if not warehouse or warehouse not in names:
		frappe.throw(
			_("Gudang kendaraan berada di luar izin Anda atau tidak ditemukan."),
			frappe.PermissionError,
		)
	if not is_vehicle_warehouse_name(warehouse):
		frappe.throw(
			_("Gudang {0} bukan gudang kendaraan SFA.").format(warehouse), frappe.ValidationError
		)
	return next(row for row in allowed if row["name"] == warehouse)


def validate_allowed_warehouse(warehouse, ctx, company=None, allow_vehicle=False):
	allowed = allowed_warehouse_rows(ctx, company=company, require=True)
	names = {row["name"] for row in allowed}
	if not warehouse or warehouse not in names:
		frappe.throw(
			_("Gudang {0} berada di luar izin Anda.").format(warehouse), frappe.PermissionError
		)
	is_vehicle = is_vehicle_warehouse_name(warehouse)
	if is_vehicle and not allow_vehicle:
		frappe.throw(
			_("Gudang {0} adalah gudang kendaraan dan tidak dapat dipakai sebagai gudang tujuan muat.").format(
				warehouse
			),
			frappe.ValidationError,
		)
	return next(row for row in allowed if row["name"] == warehouse)


def _deposit_rows(doc):
	return [
		{
			"deposit_date": row.deposit_date,
			"mode_of_payment": row.mode_of_payment,
			"amount": flt(row.amount),
			"reference_no": row.reference_no,
			"payment_entry": row.payment_entry,
			"recorded_by": row.get("recorded_by"),
			"reason": row.get("reason"),
			"late_deposit_uuid": row.get("late_deposit_uuid"),
		}
		for row in doc.get("deposits") or []
	]


def session_data(doc, with_details=False):
	totals = compute_session_totals(doc)
	entries = session_stock_entries(doc.name)
	load_entry = doc.load_stock_entry or next(
		(row.name for row in entries if canvass_purpose_for_stock_entry(row) == "Load"), None
	)
	return_entry = doc.return_stock_entry or next(
		(row.name for row in entries if canvass_purpose_for_stock_entry(row) == "Return"), None
	)
	sales_person_name = frappe.db.get_value("Sales Person", doc.sales_person, "sales_person_name")
	employee_name = frappe.db.get_value("Employee", doc.employee, "employee_name")
	warehouse_name = frappe.db.get_value("Warehouse", doc.vehicle_warehouse, "warehouse_name")
	data = {
		"name": doc.name,
		"uuid": doc.uuid,
		"session_date": doc.session_date,
		"sales_person": doc.sales_person,
		"sales_person_name": sales_person_name,
		"employee": doc.employee,
		"employee_name": employee_name,
		"user": doc.user,
		"company": doc.company,
		"vehicle_warehouse": doc.vehicle_warehouse,
		"vehicle_warehouse_name": warehouse_name,
		"status": doc.status,
		"opened_at": doc.opened_at,
		"closed_at": doc.closed_at,
		"opening_cash": flt(doc.opening_cash),
		"total_invoiced": totals["total_invoiced"],
		"total_collected": totals["total_collected"],
		"total_returns": totals["total_returns"],
		"cash_collected": totals["cash_collected"],
		"cash_expected": totals["cash_expected"],
		"deposited_amount": flt(doc.deposited_amount),
		"variance_amount": totals["variance_amount"],
		"invoice_count": totals["invoice_count"],
		"return_count": totals["return_count"],
		"payment_count": totals["payment_count"],
		"load_stock_entry": load_entry,
		"return_stock_entry": return_entry,
		"reconciled_by": doc.reconciled_by,
		"reconciled_at": doc.reconciled_at,
		"notes": doc.notes,
		"reconcile_notes": doc.reconcile_notes,
		"deposits": _deposit_rows(doc),
		"stock_entries": entries,
		"totals": totals,
	}
	if with_details:
		invoices = session_invoice_rows(doc.name)
		data["invoices"] = [row for row in invoices if not cint(row.is_return)]
		data["returns"] = [row for row in invoices if cint(row.is_return)]
		from sfa_mobile.utils.payment_limits import attach_payment_limits

		attach_payment_limits(data["invoices"])
		pending_returns = frappe.get_all(
			"Sales Invoice",
			filters={
				"custom_sfa_canvass_session": doc.name,
				"is_return": 1,
				"docstatus": 0,
			},
			fields=INVOICE_BRIEF_FIELDS,
			order_by="creation desc",
			limit=100,
		)
		attach_sales_person("Sales Invoice", pending_returns, customer_fallback=True)
		data["pending_returns"] = [
			row for row in pending_returns if row.get("workflow_state") != "Ditolak"
		]
		data["payments"] = session_payment_rows(doc.name)
	return data


def invoice_data(doc):
	data = {field: doc.get(field) for field in INVOICE_BRIEF_FIELDS}
	data["sales_person"] = get_sales_person(doc)
	data["items"] = [
		{field: row.get(field) for field in INVOICE_ITEM_FIELDS} for row in doc.get("items") or []
	]
	data["is_draft"] = doc.docstatus == 0
	data["is_submitted"] = doc.docstatus == 1
	data["is_return"] = bool(cint(doc.is_return))
	data["payments"] = _invoice_payments(doc.name)
	return data


def _invoice_payments(invoice_name):
	refs = frappe.get_all(
		"Payment Entry Reference",
		filters={
			"reference_doctype": "Sales Invoice",
			"reference_name": invoice_name,
			"parenttype": "Payment Entry",
		},
		fields=["parent", "allocated_amount"],
		limit=100,
	)
	if not refs:
		return []
	parents = [row.parent for row in refs]
	allocated = {}
	for row in refs:
		allocated[row.parent] = allocated.get(row.parent, 0.0) + flt(row.allocated_amount)
	payments = frappe.get_all(
		"Payment Entry",
		filters={"name": ["in", parents]},
		fields=[
			"name",
			"mode_of_payment",
			"docstatus",
			"status",
			"posting_date",
			"received_amount",
			"base_received_amount",
			"custom_sfa_canvass_session",
		],
		limit=100,
	)
	for row in payments:
		row["allocated_amount"] = allocated.get(row.name, 0.0)
	return payments


def stock_entry_data(doc):
	data = {field: doc.get(field) for field in STOCK_ENTRY_BRIEF_FIELDS}
	data["canvass_purpose"] = canvass_purpose_for_stock_entry(doc)
	data["items"] = [
		{
			"item_code": row.item_code,
			"item_name": row.item_name,
			"qty": flt(row.qty),
			"uom": row.uom,
			"conversion_factor": flt(row.conversion_factor) or 1,
			"stock_qty": flt(row.get("transfer_qty") or row.qty),
			"s_warehouse": row.s_warehouse,
			"t_warehouse": row.t_warehouse,
			"basic_rate": flt(row.basic_rate),
			"basic_amount": flt(row.basic_amount),
		}
		for row in doc.get("items") or []
	]
	data["total_qty"] = sum(flt(row.qty) for row in doc.get("items") or [])
	data["total_amount"] = flt(doc.get("total_amount"))
	data["is_draft"] = doc.docstatus == 0
	data["is_submitted"] = doc.docstatus == 1
	return data


def parse_items(items):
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
			}
		)
	return parsed


def income_account_for(item_code, company):
	account = frappe.db.get_value(
		"Item Default", {"parent": item_code, "company": company}, "income_account"
	)
	return account or frappe.get_cached_value("Company", company, "default_income_account")


def build_invoice_rows(parsed_items, customer_doc, customer, company, vehicle_warehouse):
	rows = []
	free_rows = []
	first_pricing = None
	warehouse_row = {
		"name": vehicle_warehouse,
		"warehouse_name": frappe.db.get_value("Warehouse", vehicle_warehouse, "warehouse_name")
		or vehicle_warehouse,
		"company": company,
		"warehouse_type": VEHICLE_WAREHOUSE_TYPE,
		"is_vehicle": True,
	}
	for idx, row in enumerate(parsed_items, start=1):
		item_code = row["item_code"]
		item_meta = frappe.db.get_value(
			"Item", item_code, ["item_name", "is_sales_item", "disabled", "stock_uom"], as_dict=True
		)
		if not item_meta:
			frappe.throw(
				_("Baris #{0}: Item {1} tidak ditemukan.").format(idx, item_code),
				frappe.DoesNotExistError,
			)
		if item_meta.disabled or not cint(item_meta.is_sales_item):
			frappe.throw(
				_("Baris #{0}: Item {1} tidak dapat dijual.").format(idx, item_code),
				frappe.ValidationError,
			)
		pricing = get_pricing_details(
			item_code,
			customer=customer,
			customer_doc=customer_doc,
			company=company,
			qty=row["qty"],
			uom=row["uom"],
			warehouse=vehicle_warehouse,
			transaction_date=nowdate(),
		)
		if not first_pricing:
			first_pricing = pricing
		conversion_factor = flt(pricing["conversion_factor"]) or 1
		income_account = income_account_for(item_code, company)
		invoice_row = {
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
			"warehouse": vehicle_warehouse,
			"income_account": income_account,
			"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
		}
		if pricing.get("pricing_rules_raw"):
			invoice_row["pricing_rules"] = pricing["pricing_rules_raw"]
		rows.append(invoice_row)
		for free in pricing["promo"].get("free_items") or []:
			free_cf = flt(free.get("conversion_factor")) or 1
			free_qty = flt(free.get("qty")) or 1
			free_rows.append(
				{
					"item_code": free["item_code"],
					"item_name": free.get("item_name"),
					"qty": free_qty,
					"uom": free.get("uom")
					or frappe.db.get_value("Item", free["item_code"], "stock_uom"),
					"conversion_factor": free_cf,
					"stock_qty": free_qty * free_cf,
					"rate": flt(free.get("rate")),
					"price_list_rate": flt(free.get("price_list_rate")),
					"warehouse": vehicle_warehouse,
					"income_account": income_account_for(free["item_code"], company),
					"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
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
	required = {}
	for row in rows:
		required[row["item_code"]] = required.get(row["item_code"], 0.0) + flt(row.get("stock_qty") or row["qty"])
	stock_map = get_stock_for_items(list(required.keys()), [warehouse_row])
	for item_code, needed in required.items():
		rows_for_item = stock_map.get(item_code, {}).get("by_warehouse") or []
		available = flt(rows_for_item[0].get("available_qty")) if rows_for_item else 0.0
		if needed > available + 0.0001:
			frappe.throw(
				_("Stok {0} di gudang kendaraan kurang: butuh {1}, tersedia {2}.").format(
					item_code, needed, available
				),
				frappe.ValidationError,
			)
	return rows, first_pricing


def invoice_payload_signature(customer, session_name, parsed_items, payment_type="Credit"):
	rows = []
	for row in parsed_items:
		uom = row["uom"] or frappe.db.get_value("Item", row["item_code"], "sales_uom")
		if not uom:
			uom = frappe.db.get_value("Item", row["item_code"], "stock_uom")
		rows.append((row["item_code"], round(flt(row["qty"]), 6), uom or ""))
	rows.sort()
	return {
		"customer": customer,
		"session": session_name,
		"payment_type": payment_type or "Credit",
		"items": rows,
	}


def invoice_doc_signature(doc):
	rows = []
	for row in doc.get("items") or []:
		if cint(row.get("is_free_item")):
			continue
		rows.append((row.item_code, round(flt(row.qty), 6), row.uom or ""))
	rows.sort()
	return {
		"customer": doc.customer,
		"session": doc.custom_sfa_canvass_session,
		"payment_type": doc.get("custom_sfa_canvass_payment_type") or "Credit",
		"items": rows,
	}


def validate_canvass_invoice_before_validate(doc):
	session_name = doc.get("custom_sfa_canvass_session")
	if not session_name:
		return
	if cint(doc.get("is_return")):
		return
	for row in doc.get("items") or []:
		if cint(row.get("is_free_item")):
			continue
		warehouse = doc.set_warehouse or frappe.db.get_value(
			"Canvass Session", session_name, "vehicle_warehouse"
		)
		pricing = get_pricing_details(
			row.item_code,
			customer=doc.customer,
			company=doc.company,
			qty=row.qty,
			uom=row.uom,
			warehouse=warehouse,
			transaction_date=doc.posting_date,
		)
		expected_rate = flt(pricing["rate"])
		if abs(flt(row.rate) - expected_rate) > 0.01:
			frappe.throw(
				_("Harga item {0} harus dihitung server (rate {1}, seharusnya {2}).").format(
					row.item_code, flt(row.rate), expected_rate
				),
				frappe.ValidationError,
			)


def validate_canvass_sales_invoice(doc, method=None):
	session_name = doc.get("custom_sfa_canvass_session")
	if not session_name:
		return
	session = frappe.db.get_value(
		"Canvass Session",
		session_name,
		["name", "status", "user", "sales_person", "vehicle_warehouse", "company"],
		as_dict=True,
	)
	if not session:
		frappe.throw(_("Canvass Session {0} tidak ditemukan.").format(session_name), frappe.DoesNotExistError)
	if session.status != "Open" and not cint(doc.get("is_return")):
		frappe.throw(
			_("Sesi canvass harus berstatus Open (status {0}).").format(session.status),
			frappe.ValidationError,
		)
	if cint(doc.get("is_return")) and session.status not in ("Open", "Closed"):
		frappe.throw(
			_("Retur canvass tidak dapat diproses pada sesi berstatus {0}.").format(
				session.status
			),
			frappe.ValidationError,
		)
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if user != "Administrator" and "System Manager" not in roles and session.user != user:
		workflow_roles = roles & {"Sales Manager", "Stock User", "Stock Manager"}
		if not (cint(doc.get("is_return")) and not doc.is_new() and workflow_roles):
			frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
	if not cint(doc.get("update_stock")):
		frappe.throw(
			_("Sales Invoice canvass harus memakai update_stock=1."), frappe.ValidationError
		)
	if doc.get("set_warehouse") != session.vehicle_warehouse:
		frappe.throw(
			_("Sales Invoice canvass harus memakai gudang kendaraan {0}.").format(
				session.vehicle_warehouse
			),
			frappe.ValidationError,
		)
	if not doc.get("items"):
		frappe.throw(_("Sales Invoice canvass harus memiliki item."), frappe.ValidationError)
	for row in doc.get("items") or []:
		if not row.get("warehouse"):
			row.warehouse = session.vehicle_warehouse
		if row.get("warehouse") != session.vehicle_warehouse:
			frappe.throw(
				_("Baris {0}: gudang item harus gudang kendaraan {1}.").format(
					row.idx, session.vehicle_warehouse
				),
				frappe.ValidationError,
			)
	if cint(doc.get("is_return")):
		if not doc.get("return_against"):
			frappe.throw(_("Sales Invoice retur wajib mengisi return_against."), frappe.ValidationError)
		if not frappe.db.exists("Sales Invoice", doc.return_against):
			frappe.throw(_("Sales Invoice return_against tidak ditemukan."), frappe.DoesNotExistError)
		orig = frappe.db.get_value(
			"Sales Invoice",
			doc.return_against,
			["name", "docstatus", "customer", "custom_sfa_canvass_session", "is_return"],
			as_dict=True,
		)
		if cint(orig.is_return) or orig.docstatus != 1:
			frappe.throw(
				_("Retur hanya dapat dibuat terhadap Sales Invoice submitted non-retur."),
				frappe.ValidationError,
			)
		if orig.custom_sfa_canvass_session != session_name or orig.customer != doc.customer:
			frappe.throw(
				_("Sales Invoice retur tidak sesuai dengan sesi atau customer faktur asal."),
				frappe.ValidationError,
			)
	if get_sales_person(doc) and get_sales_person(doc) != session.sales_person:
		frappe.throw(_("Sales Person tidak sesuai dengan sesi canvass."), frappe.ValidationError)


def validate_canvass_payment_entry(doc, method=None):
	session_name = doc.get("custom_sfa_canvass_session")
	if not session_name:
		return
	session = frappe.db.get_value(
		"Canvass Session",
		session_name,
		["name", "status", "user", "sales_person", "vehicle_warehouse", "company"],
		as_dict=True,
	)
	if not session:
		frappe.throw(_("Canvass Session {0} tidak ditemukan.").format(session_name), frappe.DoesNotExistError)
	if session.status in ("Reconciled", "Cancelled"):
		frappe.throw(
			_("Sesi canvass sudah {0} dan tidak dapat diubah.").format(session.status),
			frappe.ValidationError,
		)
	if doc.is_new() and session.status != "Open":
		frappe.throw(
			_("Payment Entry canvass baru hanya boleh untuk sesi Open."), frappe.ValidationError
		)
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if (
		doc.is_new()
		and user != "Administrator"
		and "System Manager" not in roles
		and "Accounts User" not in roles
		and session.user != user
	):
		frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
	payment_type = doc.get("payment_type")
	if payment_type not in ("Receive", "Pay") or doc.get("party_type") != "Customer":
		frappe.throw(
			_("Payment Entry canvass harus Receive/Pay dari Customer."), frappe.ValidationError
		)
	references = doc.get("references") or []
	if not references:
		frappe.throw(
			_("Payment Entry canvass harus memiliki referensi Sales Invoice sesi."),
			frappe.ValidationError,
		)
	for row in references:
		if row.reference_doctype != "Sales Invoice":
			frappe.throw(_("Referensi canvass hanya Sales Invoice."), frappe.ValidationError)
		inv = frappe.db.get_value(
			"Sales Invoice",
			row.reference_name,
			["name", "customer", "custom_sfa_canvass_session", "docstatus", "is_return"],
			as_dict=True,
		)
		if not inv or inv.docstatus != 1 or inv.custom_sfa_canvass_session != session_name:
			frappe.throw(
				_("Referensi {0} bukan Sales Invoice sesi canvass ini.").format(row.reference_name),
				frappe.ValidationError,
			)
		if inv.customer != doc.party:
			frappe.throw(_("Customer referensi tidak sama dengan party."), frappe.ValidationError)
		if payment_type == "Receive" and cint(inv.is_return):
			frappe.throw(
				_("Payment Entry Receive tidak boleh merujuk Sales Invoice retur."),
				frappe.ValidationError,
			)
		if payment_type == "Pay" and not cint(inv.is_return):
			frappe.throw(
				_("Payment Entry Pay canvass hanya boleh merujuk Sales Invoice retur sesi ini."),
				frappe.ValidationError,
			)
	if get_sales_person(doc) and get_sales_person(doc) != session.sales_person:
		frappe.throw(_("Sales Person tidak sesuai dengan sesi canvass."), frappe.ValidationError)


def validate_canvass_stock_entry(doc, method=None):
	session_name = doc.get("custom_sfa_canvass_session")
	if not session_name:
		return
	session = frappe.db.get_value(
		"Canvass Session",
		session_name,
		["name", "status", "user", "sales_person", "vehicle_warehouse", "company"],
		as_dict=True,
	)
	if not session:
		frappe.throw(_("Canvass Session {0} tidak ditemukan.").format(session_name), frappe.DoesNotExistError)
	purpose = canvass_purpose_for_stock_entry(doc)
	vehicle = session.vehicle_warehouse
	if purpose == "Load":
		if session.status != "Open":
			frappe.throw(
				_("Muat stok hanya untuk sesi canvass berstatus Open."), frappe.ValidationError
			)
		if doc.get("to_warehouse") != vehicle:
			frappe.throw(
				_("Muat stok harus ke gudang kendaraan {0}.").format(vehicle), frappe.ValidationError
			)
		if not doc.get("from_warehouse") or doc.get("from_warehouse") == vehicle:
			frappe.throw(_("Gudang asal muat stok tidak valid."), frappe.ValidationError)
		for row in doc.get("items") or []:
			if row.get("t_warehouse") != vehicle:
				frappe.throw(_("Item muat stok harus ke gudang kendaraan."), frappe.ValidationError)
	elif purpose == "Return":
		if session.status != "Closed":
			frappe.throw(
				_("Retur stok hanya untuk sesi canvass berstatus Closed."), frappe.ValidationError
			)
		if doc.get("from_warehouse") != vehicle:
			frappe.throw(
				_("Retur stok harus dari gudang kendaraan {0}.").format(vehicle), frappe.ValidationError
			)
		if not doc.get("to_warehouse") or doc.get("to_warehouse") == vehicle:
			frappe.throw(_("Gudang tujuan retur stok tidak valid."), frappe.ValidationError)
		for row in doc.get("items") or []:
			if row.get("s_warehouse") != vehicle:
				frappe.throw(_("Item retur stok harus dari gudang kendaraan."), frappe.ValidationError)
	else:
		frappe.throw(
			_(
				"Stock Entry Type harus SFA Canvass Load atau SFA Canvass Return untuk transaksi canvass."
			),
			frappe.ValidationError,
		)
	if doc.get("company") and session.company and doc.company != session.company:
		frappe.throw(_("Company Stock Entry tidak sesuai sesi canvass."), frappe.ValidationError)
