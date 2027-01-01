import json

import frappe
from frappe.contacts.doctype.address.address import get_default_address
from frappe.utils import cint, flt, getdate, nowdate
from erpnext.accounts.party import (
	get_address_tax_category,
	get_default_tax_template,
	get_party_shipping_address,
	set_taxes,
)
from erpnext.controllers.accounts_controller import _get_taxes_and_charges
from erpnext.stock.get_item_details import (
	ItemDetailsCtx,
	_get_item_tax_map,
	get_item_tax_template,
)

SALES_TAX_TEMPLATE_DOCTYPE = "Sales Taxes and Charges Template"

TAX_ROW_COPY_FIELDS = (
	"charge_type",
	"row_id",
	"account_head",
	"cost_center",
	"description",
	"included_in_print_rate",
	"included_in_paid_amount",
	"set_by_item_tax_template",
	"is_tax_withholding_account",
	"project",
	"rate",
	"dont_recompute_tax",
	"account_currency",
)


def _customer_addresses(customer_doc):
	billing_address = customer_doc.get("customer_primary_address") or get_default_address(
		"Customer", customer_doc.name
	)
	shipping_address = get_party_shipping_address("Customer", customer_doc.name)
	return billing_address or None, shipping_address or None


def resolve_tax_category(customer_doc, billing_address=None, shipping_address=None):
	if billing_address is None or shipping_address is None:
		default_billing, default_shipping = _customer_addresses(customer_doc)
		billing_address = billing_address if billing_address is not None else default_billing
		shipping_address = shipping_address if shipping_address is not None else default_shipping
	return (
		get_address_tax_category(
			customer_doc.get("tax_category"),
			billing_address=billing_address,
			shipping_address=shipping_address,
		)
		or ""
	)


def _valid_template(template, company):
	if not template:
		return None
	row = frappe.db.get_value(
		SALES_TAX_TEMPLATE_DOCTYPE, template, ["company", "disabled"], as_dict=True
	)
	if not row or row.company != company or cint(row.disabled):
		return None
	return template


def resolve_sales_taxes(customer, company, posting_date=None, customer_doc=None):
	if not customer_doc:
		customer_doc = frappe.get_doc("Customer", customer)
	posting_date = getdate(posting_date or nowdate())
	billing_address, shipping_address = _customer_addresses(customer_doc)
	tax_category = resolve_tax_category(
		customer_doc,
		billing_address=billing_address,
		shipping_address=shipping_address,
	)
	template = set_taxes(
		customer_doc.name,
		"Customer",
		posting_date,
		company,
		customer_group=customer_doc.get("customer_group"),
		tax_category=tax_category or None,
		billing_address=billing_address,
		shipping_address=shipping_address,
	)
	template = _valid_template(template, company)
	if not template:
		template = _valid_template(
			get_default_tax_template(SALES_TAX_TEMPLATE_DOCTYPE, company), company
		)
	taxes = _get_taxes_and_charges(SALES_TAX_TEMPLATE_DOCTYPE, template) if template else []
	return {
		"tax_category": tax_category or "",
		"taxes_and_charges": template,
		"taxes": taxes or [],
	}


def _parse_tax_map(value):
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			return {}
	return value if isinstance(value, dict) else {}


def refresh_item_tax_fields(doc, tax_category, posting_date, tax_rows):
	company = doc.get("company")
	posting_date = getdate(
		posting_date or doc.get("posting_date") or doc.get("transaction_date") or nowdate()
	)
	tax_context = {"company": company, "taxes": tax_rows}
	for item in doc.get("items") or []:
		item_code = item.get("item_code")
		if not item_code:
			continue
		item_doc = frappe.get_cached_doc("Item", item_code)
		ctx = ItemDetailsCtx(
			{
				"item_code": item_code,
				"company": company,
				"tax_category": tax_category or "",
				"transaction_date": posting_date,
				"posting_date": posting_date,
			}
		)
		template = get_item_tax_template(ctx, item_doc)
		item.item_tax_template = template
		item.item_tax_rate = _get_item_tax_map(
			doc=tax_context, tax_template=template, as_json=True
		)


def ensure_item_tax_rows(tax_rows, item_rows):
	existing = {row.get("account_head") for row in tax_rows if row.get("account_head")}
	for item in item_rows or []:
		for account_head, rate in _parse_tax_map(item.get("item_tax_rate")).items():
			if not account_head or account_head in existing:
				continue
			if rate is None or rate == "N/A":
				continue
			tax_rows.append(
				{
					"charge_type": "On Net Total",
					"account_head": account_head,
					"rate": 0,
					"description": account_head,
					"set_by_item_tax_template": 1,
				}
			)
			existing.add(account_head)


def _tax_signature(doc):
	return (
		doc.get("tax_category") or "",
		doc.get("taxes_and_charges") or "",
		tuple(
			(
				row.get("account_head"),
				row.get("charge_type"),
				round(flt(row.get("rate")), 6),
				cint(row.get("included_in_print_rate")),
				cint(row.get("set_by_item_tax_template")),
				row.get("description") or "",
			)
			for row in doc.get("taxes") or []
		),
		tuple(
			(
				item.get("item_code"),
				item.get("item_tax_template") or "",
				item.get("item_tax_rate") or "",
			)
			for item in doc.get("items") or []
		),
	)


def apply_sales_taxes_to_document(doc, customer_doc=None, company=None, posting_date=None):
	company = company or doc.get("company")
	if customer_doc is None:
		customer_doc = frappe.get_doc("Customer", doc.get("customer"))
	posting_date = getdate(
		posting_date or doc.get("posting_date") or doc.get("transaction_date") or nowdate()
	)
	before = _tax_signature(doc)
	config = resolve_sales_taxes(
		customer_doc.name, company, posting_date, customer_doc=customer_doc
	)
	tax_rows = [dict(row) for row in config["taxes"]]
	refresh_item_tax_fields(doc, config["tax_category"], posting_date, tax_rows)
	ensure_item_tax_rows(tax_rows, doc.get("items") or [])
	if doc.meta.has_field("tax_category"):
		doc.tax_category = config["tax_category"] or ""
	if doc.meta.has_field("taxes_and_charges"):
		doc.taxes_and_charges = config["taxes_and_charges"] or None
	doc.set("taxes", [])
	for row in tax_rows:
		doc.append("taxes", row)
	return _tax_signature(doc) != before


def tax_config_from_reference(doc):
	taxes = []
	for row in doc.get("taxes") or []:
		taxes.append(
			{
				field: row.get(field)
				for field in TAX_ROW_COPY_FIELDS
				if row.get(field) is not None
			}
		)
	return {
		"tax_category": doc.get("tax_category") or "",
		"taxes_and_charges": doc.get("taxes_and_charges") or None,
		"taxes": taxes,
	}
