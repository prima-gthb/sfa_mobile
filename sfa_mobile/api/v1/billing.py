import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, now_datetime, nowdate

from sfa_mobile.api.v1.common import get_user_context, server_time
from sfa_mobile.utils.catalog import default_company
from sfa_mobile.utils.context import check_customer_scope, require_roles
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.payment_limits import (
	attach_payment_limits,
	lock_invoices,
	validate_reference_limits,
)
from sfa_mobile.utils.field_guard import normalize_file_url
from sfa_mobile.utils.sales_cash import ensure_sales_cash_account, is_cash_mode
from sfa_mobile.utils.supervision import resolve_scope_sales_persons
from sfa_mobile.utils.response import conflict, exists, success
from sfa_mobile.utils.sales_team import (
	attach_sales_person,
	get_customer_sales_person,
	get_sales_person,
)
from sfa_mobile.utils.queue_actions import guard_queue_decision

FIELD_ROLES = ("Sales User", "Canvasser")
BILLING_ROLES = ("Sales User", "Canvasser", "Sales Manager", "Accounts User")

INVOICE_FIELDS = [
	"name",
	"customer",
	"customer_name",
	"company",
	"territory",
	"posting_date",
	"due_date",
	"grand_total",
	"base_grand_total",
	"outstanding_amount",
	"currency",
	"status",
	"is_return",
	"debit_to",
	"cost_center",
	"custom_sfa_store_visit",
	"custom_sfa_uuid",
]

PAYMENT_FIELDS = [
	"name",
	"custom_sfa_uuid",
	"custom_sfa_store_visit",
	"custom_sfa_canvass_session",
	"custom_sfa_sales_person",
	"custom_sfa_client_created_at",
	"custom_sfa_receipt_no",
	"custom_sfa_transfer_proof",
	"party_type",
	"party",
	"party_name",
	"company",
	"posting_date",
	"mode_of_payment",
	"paid_from",
	"paid_to",
	"paid_amount",
	"received_amount",
	"base_paid_amount",
	"base_received_amount",
	"source_exchange_rate",
	"target_exchange_rate",
	"total_allocated_amount",
	"unallocated_amount",
	"reference_no",
	"reference_date",
	"remarks",
	"status",
	"docstatus",
	"owner",
	"creation",
	"modified",
]

REFERENCE_FIELDS = [
	"name",
	"reference_doctype",
	"reference_name",
	"due_date",
	"total_amount",
	"outstanding_amount",
	"allocated_amount",
	"exchange_rate",
	"payment_term",
]


def _user_mode(ctx, roles):
	user = frappe.session.user
	if user == "Administrator":
		return "all"
	if "Accounts User" in roles:
		return "accounts"
	if "Sales Manager" in roles:
		return "manager"
	if roles & set(FIELD_ROLES):
		return "field"
	frappe.throw(_("Anda tidak memiliki izin untuk aksi ini."), frappe.PermissionError)


def _allowed_companies(ctx):
	companies = ctx.get("companies")
	return list(companies) if companies else None


def _company_filter(ctx, mode):
	if mode != "accounts":
		return None
	companies = _allowed_companies(ctx)
	if companies is None:
		return None
	return companies


def _customer_sales_person(customer):
	if not customer:
		return None
	return get_customer_sales_person(customer)


def _invoice_sales_person(invoice):
	if not invoice:
		return None
	if isinstance(invoice, dict):
		return (
			invoice.get("sales_person")
			or get_sales_person(invoice)
			or _customer_sales_person(invoice.get("customer"))
		)
	return get_sales_person(invoice) or _customer_sales_person(invoice.customer)


def _payment_sales_person(payment):
	if isinstance(payment, dict):
		return payment.get("custom_sfa_sales_person") or _customer_sales_person(payment.get("party"))
	return payment.custom_sfa_sales_person or _customer_sales_person(payment.party)


def _field_context():
	return get_user_context(require_employee=True, require_sales_person=True)


def _scope_sales_persons(mode, sales_person=None):
	if mode == "field":
		ctx = _field_context()
		if sales_person and sales_person != ctx["sales_person"]:
			frappe.throw(_("Sales Person berada di luar izin Anda."), frappe.PermissionError)
		return {ctx["sales_person"]}, ctx
	if mode == "manager":
		scope = resolve_scope_sales_persons(sales_person)
		return set(scope["names"]), get_user_context()
	if mode == "accounts":
		return None, get_user_context()
	return None, get_user_context()


def _assert_invoice_scope(invoice, mode, names, ctx):
	if mode == "all":
		return
	if mode == "accounts":
		return
	sp = _invoice_sales_person(invoice)
	if mode == "field":
		if sp != ctx["sales_person"]:
			frappe.throw(_("Faktur ini milik Sales Person lain."), frappe.PermissionError)
		check_customer_scope(invoice.customer)
		return
	if names is not None and sp not in names:
		frappe.throw(_("Faktur ini berada di luar tim Anda."), frappe.PermissionError)


def _assert_payment_scope(payment, mode, names, ctx):
	if mode == "all":
		return
	if mode == "accounts":
		if hasattr(payment, "check_permission"):
			payment.check_permission("read")
		return
	sp = _payment_sales_person(payment)
	if mode == "field":
		if sp != ctx["sales_person"]:
			frappe.throw(_("Pembayaran ini milik Sales Person lain."), frappe.PermissionError)
		return
	if names is not None and sp not in names:
		frappe.throw(_("Pembayaran ini berada di luar tim Anda."), frappe.PermissionError)


def _invoice_row(invoice):
	today = getdate(nowdate())
	due_date = getdate(invoice.due_date) if invoice.due_date else getdate(invoice.posting_date)
	days_overdue = max((today - due_date).days, 0)
	outstanding = flt(invoice.outstanding_amount)
	return {
		"name": invoice.name,
		"customer": invoice.customer,
		"customer_name": invoice.customer_name,
		"company": invoice.company,
		"territory": invoice.territory,
		"posting_date": invoice.posting_date,
		"due_date": invoice.due_date,
		"grand_total": flt(invoice.base_grand_total or invoice.grand_total),
		"outstanding_amount": outstanding,
		"currency": invoice.currency,
		"status": invoice.status,
		"is_return": cint(invoice.is_return),
		"is_overdue": days_overdue > 0,
		"days_overdue": days_overdue,
		"sales_person": _invoice_sales_person(invoice),
		"store_visit": invoice.custom_sfa_store_visit,
	}


def _payment_data(doc):
	data = {field: doc.get(field) for field in PAYMENT_FIELDS}
	data["customer"] = doc.party
	data["references"] = [
		{field: row.get(field) for field in REFERENCE_FIELDS}
		for row in doc.get("references") or []
	]
	data["is_draft"] = doc.docstatus == 0
	data["is_submitted"] = doc.docstatus == 1
	return data


def _reference_rows(payment_names):
	if not payment_names:
		return {}
	rows = frappe.get_all(
		"Payment Entry Reference",
		filters={"parent": ["in", list(payment_names)], "parenttype": "Payment Entry"},
		fields=["parent", *REFERENCE_FIELDS],
		limit=20000,
	)
	result = {}
	for row in rows:
		item = {field: row.get(field) for field in REFERENCE_FIELDS}
		result.setdefault(row.parent, []).append(item)
	return result


def _parse_references(references):
	if references is None:
		return None
	if isinstance(references, str):
		try:
			references = json.loads(references)
		except ValueError:
			frappe.throw(_("Format references tidak valid."), frappe.ValidationError)
	if not isinstance(references, list):
		frappe.throw(_("references harus berupa daftar."), frappe.ValidationError)
	if not references:
		return None
	if len(references) > 50:
		frappe.throw(_("Maksimal 50 referensi."), frappe.ValidationError)
	parsed = []
	for idx, row in enumerate(references, start=1):
		if not isinstance(row, dict):
			frappe.throw(_("Referensi #{0} tidak valid.").format(idx), frappe.ValidationError)
		reference_name = (row.get("reference_name") or "").strip()
		if not reference_name:
			frappe.throw(_("Referensi #{0}: reference_name wajib diisi.").format(idx), frappe.ValidationError)
		allocated = flt(row.get("allocated_amount"))
		if allocated <= 0:
			frappe.throw(
				_("Referensi #{0}: allocated_amount harus lebih dari 0.").format(idx),
				frappe.ValidationError,
			)
		parsed.append(
			{
				"reference_doctype": (row.get("reference_doctype") or "Sales Invoice").strip(),
				"reference_name": reference_name,
				"allocated_amount": allocated,
			}
		)
	return parsed


def _load_invoice(name, mode, names, ctx):
	if not name:
		frappe.throw(_("sales_invoice wajib diisi."), frappe.ValidationError)
	if not frappe.db.exists("Sales Invoice", name):
		frappe.throw(_("Sales Invoice {0} tidak ditemukan.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Invoice", name)
	_assert_invoice_scope(doc, mode, names, ctx)
	if mode == "accounts":
		doc.check_permission("read")
	if doc.docstatus != 1:
		frappe.throw(_("Sales Invoice {0} belum disubmit.").format(name), frappe.ValidationError)
	if cint(doc.is_return):
		frappe.throw(_("Sales Invoice retur tidak dapat ditagih."), frappe.ValidationError)
	if flt(doc.outstanding_amount) <= 0:
		frappe.throw(_("Sales Invoice {0} sudah lunas.").format(name), frappe.ValidationError)
	return doc


def _resolve_payment_references(customer, amount, sales_invoice, references, mode, names, ctx):
	parsed = _parse_references(references)
	if not customer:
		if parsed:
			customer = _load_invoice(parsed[0]["reference_name"], mode, names, ctx).customer
		elif sales_invoice:
			customer = _load_invoice(sales_invoice, mode, names, ctx).customer
		else:
			frappe.throw(_("customer wajib diisi."), frappe.ValidationError)
	if not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer tidak ditemukan."), frappe.DoesNotExistError)
	customer_sales_person = _customer_sales_person(customer)
	if mode == "field":
		check_customer_scope(customer)
		if customer_sales_person and customer_sales_person != ctx["sales_person"]:
			frappe.throw(_("Outlet ini milik Sales Person lain."), frappe.PermissionError)
	elif mode == "manager" and names is not None:
		if customer_sales_person and customer_sales_person not in names:
			frappe.throw(_("Outlet ini berada di luar tim Anda."), frappe.PermissionError)
	if parsed is None:
		if not sales_invoice:
			frappe.throw(_("sales_invoice atau references wajib diisi."), frappe.ValidationError)
		invoice = _load_invoice(sales_invoice, mode, names, ctx)
		if invoice.customer != customer:
			frappe.throw(_("Sales Invoice bukan milik customer ini."), frappe.ValidationError)
		outstanding = flt(invoice.outstanding_amount)
		amount = flt(amount) if amount is not None else outstanding
		if amount <= 0:
			frappe.throw(_("Jumlah pembayaran harus lebih dari 0."), frappe.ValidationError)
		parsed = [
			{
				"reference_doctype": "Sales Invoice",
				"reference_name": invoice.name,
				"allocated_amount": round(amount, 2),
			}
		]
		amount = round(amount, 2)
		return customer, amount, parsed, [invoice]
	amount = flt(amount) if amount is not None else sum(row["allocated_amount"] for row in parsed)
	if amount <= 0:
		frappe.throw(_("Jumlah pembayaran harus lebih dari 0."), frappe.ValidationError)
	amount = round(amount, 2)
	allocated_total = round(sum(row["allocated_amount"] for row in parsed), 2)
	if abs(allocated_total - amount) > 0.01:
		frappe.throw(
			_("Total alokasi ({0}) harus sama dengan jumlah pembayaran ({1}).").format(
				allocated_total, amount
			),
			frappe.ValidationError,
		)
	invoices = []
	seen = set()
	for row in parsed:
		if row["reference_doctype"] != "Sales Invoice":
			frappe.throw(_("Hanya referensi Sales Invoice yang didukung."), frappe.ValidationError)
		if row["reference_name"] in seen:
			frappe.throw(_("Referensi {0} duplikat.").format(row["reference_name"]), frappe.ValidationError)
		seen.add(row["reference_name"])
		invoice = _load_invoice(row["reference_name"], mode, names, ctx)
		if invoice.customer != customer:
			frappe.throw(_("Referensi {0} bukan milik customer ini.").format(invoice.name), frappe.ValidationError)
		row["allocated_amount"] = round(row["allocated_amount"], 2)
		invoices.append(invoice)
	return customer, amount, parsed, invoices


def _payload_signature(customer, amount, mode_of_payment, store_visit, parsed, canvass_session=None, transfer_proof=None):
	return {
		"customer": customer,
		"amount": round(flt(amount), 2),
		"mode_of_payment": mode_of_payment or None,
		"store_visit": store_visit or None,
		"canvass_session": canvass_session or None,
		"transfer_proof": transfer_proof or None,
		"references": sorted(
			(row["reference_name"], round(flt(row["allocated_amount"]), 2)) for row in parsed
		),
	}


def _doc_signature(doc):
	return {
		"customer": doc.party,
		"amount": round(flt(doc.received_amount or doc.paid_amount), 2),
		"mode_of_payment": doc.mode_of_payment or None,
		"store_visit": doc.custom_sfa_store_visit or None,
		"canvass_session": doc.get("custom_sfa_canvass_session") or None,
		"transfer_proof": doc.get("custom_sfa_transfer_proof") or None,
		"references": sorted(
			(row.reference_name, round(flt(row.allocated_amount), 2))
			for row in doc.get("references") or []
			if row.reference_doctype == "Sales Invoice"
		),
	}


def _find_payment_by_uuid(uuid_value, locking=False):
	name = frappe.db.get_value(
		"Payment Entry",
		{"custom_sfa_uuid": str(uuid_value)},
		"name",
		for_update=locking,
	)
	if not name:
		return None
	return frappe.get_doc("Payment Entry", name, for_update=locking)


def _existing_payment_response(doc, mode, names, ctx, conflict_payload=False):
	_assert_payment_scope(doc, mode, names, ctx)
	if conflict_payload:
		return conflict(
			{
				"payment": _payment_data(doc),
				"conflict": True,
				"reason": "Payload berbeda dengan dokumen server untuk uuid yang sama.",
			}
		)
	return exists({"payment": _payment_data(doc), "conflict": False})


def _mode_account(company, mode_of_payment):
	company_doc = frappe.get_cached_doc("Company", company)
	default_cash = company_doc.get("default_cash_account")
	default_bank = company_doc.get("default_bank_account")
	if mode_of_payment:
		mode = frappe.db.get_value(
			"Mode of Payment", mode_of_payment, ["name", "enabled", "type"], as_dict=True
		)
		if not mode:
			frappe.throw(_("Mode of Payment {0} tidak ditemukan.").format(mode_of_payment), frappe.ValidationError)
		if not cint(mode.enabled):
			frappe.throw(_("Mode of Payment {0} tidak aktif.").format(mode_of_payment), frappe.ValidationError)
		account = frappe.db.get_value(
			"Mode of Payment Account",
			{"parent": mode_of_payment, "company": company},
			"default_account",
		)
		if account:
			return account
		frappe.throw(
			_("Akun Mode of Payment {0} untuk perusahaan {1} belum diatur.").format(
				mode_of_payment, company
			),
			frappe.ValidationError,
		)
	return default_cash or default_bank


def _validate_store_visit(store_visit, customer, mode, names, ctx):
	if not store_visit:
		return None
	if not frappe.db.exists("Store Visit", store_visit):
		resolved = frappe.db.get_value("Store Visit", {"uuid": str(store_visit)}, "name")
		if resolved:
			store_visit = resolved
	if not frappe.db.exists("Store Visit", store_visit):
		frappe.throw(_("Store Visit tidak ditemukan."), frappe.DoesNotExistError)
	visit = frappe.get_doc("Store Visit", store_visit)
	if visit.customer != customer:
		frappe.throw(_("Store Visit tidak sesuai dengan customer pembayaran."), frappe.ValidationError)
	if mode == "field":
		if visit.sales_person != ctx["sales_person"]:
			frappe.throw(_("Kunjungan ini milik sales lain."), frappe.PermissionError)
	elif mode == "manager" and names is not None and visit.sales_person not in names:
		frappe.throw(_("Kunjungan ini berada di luar tim Anda."), frappe.PermissionError)
	visit.check_permission("read")
	return visit.name


def _build_payment_entry(uuid, customer, amount, parsed, invoices, mode_of_payment, reference_no, reference_date, remarks, store_visit, client_created_at, ctx, mode, names, canvass_session=None, transfer_proof=None):
	invoice = invoices[0]
	company = invoice.company
	sales_person = _invoice_sales_person(invoice)
	if not canvass_session and sales_person and is_cash_mode(mode_of_payment):
		paid_to = ensure_sales_cash_account(company, sales_person)
	else:
		paid_to = _mode_account(company, mode_of_payment)
	if not paid_to:
		frappe.throw(
			_("Akun kas/bank default perusahaan {0} belum diatur.").format(company),
			frappe.ValidationError,
		)
	visit_name = _validate_store_visit(store_visit, customer, mode, names, ctx)
	company_doc = frappe.get_cached_doc("Company", company)
	posting_date = getdate(nowdate())
	reference_rows = []
	for row, inv in zip(parsed, invoices):
		reference_rows.append(
			{
				"reference_doctype": "Sales Invoice",
				"reference_name": inv.name,
				"due_date": inv.due_date,
				"total_amount": flt(inv.base_grand_total or inv.grand_total),
				"outstanding_amount": flt(inv.outstanding_amount),
				"allocated_amount": round(flt(row["allocated_amount"]), 2),
				"exchange_rate": 1,
			}
		)
	payload = {
		"doctype": "Payment Entry",
		"payment_type": "Receive",
		"company": company,
		"posting_date": posting_date,
		"mode_of_payment": mode_of_payment,
		"party_type": "Customer",
		"party": customer,
		"paid_from": invoice.debit_to,
		"paid_to": paid_to,
		"paid_amount": amount,
		"received_amount": amount,
		"source_exchange_rate": 1,
		"target_exchange_rate": 1,
		"cost_center": invoice.cost_center or company_doc.get("cost_center"),
		"reference_no": reference_no,
		"reference_date": getdate(reference_date) if reference_date else None,
		"remarks": remarks,
		"custom_sfa_uuid": str(uuid),
		"custom_sfa_sales_person": sales_person,
		"custom_sfa_store_visit": visit_name,
		"custom_sfa_canvass_session": canvass_session,
		"custom_sfa_client_created_at": parse_client_datetime(client_created_at) or now_datetime(),
		"custom_sfa_transfer_proof": transfer_proof,
		"references": reference_rows,
	}
	doc = frappe.get_doc(payload)
	doc.flags.ignore_sfa_payment_limit = True
	doc.insert()
	if transfer_proof:
		from sfa_mobile.utils.billing_guard import attach_transfer_proof

		attach_transfer_proof(doc.name, transfer_proof)
	return doc


@frappe.whitelist()
def outstanding(from_date=None, to_date=None, customer=None, sales_person=None, only_overdue=0, limit=100):
	require_roles(BILLING_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	mode = _user_mode(ctx, roles)
	names, ctx = _scope_sales_persons(mode, sales_person)
	companies = _company_filter(ctx, mode)
	filters = {"docstatus": 1, "outstanding_amount": [">", 0]}
	if from_date:
		filters["posting_date"] = [">=", str(getdate(from_date))]
	if to_date:
		filters["posting_date"] = ["<=", str(getdate(to_date))]
	if customer:
		filters["customer"] = customer
	if companies is not None:
		filters["company"] = ["in", companies]
	rows = frappe.get_all(
		"Sales Invoice",
		filters=filters,
		fields=INVOICE_FIELDS,
		order_by="due_date asc, posting_date asc",
		limit=20000,
	)
	attach_sales_person("Sales Invoice", rows, customer_fallback=True)
	today = getdate(nowdate())
	result = []
	for invoice in rows:
		if cint(invoice.is_return):
			continue
		if mode in ("field", "manager"):
			sp = _invoice_sales_person(invoice)
			if mode == "field":
				if sp != ctx["sales_person"]:
					continue
			elif names is not None and sp not in names:
				continue
		row = _invoice_row(invoice)
		if cint(only_overdue) and not row["is_overdue"]:
			continue
		result.append(row)
		result[-1]["sort_due"] = str(row["due_date"] or row["posting_date"])
	result.sort(key=lambda row: (row["due_date"] or row["posting_date"], row["name"]))
	for row in result:
		row.pop("sort_due", None)
	total_outstanding = round(sum(flt(row["outstanding_amount"]) for row in result), 2)
	overdue = [row for row in result if row["is_overdue"]]
	summary = {
		"count": len(result),
		"total_outstanding": total_outstanding,
		"overdue_count": len(overdue),
		"overdue_outstanding": round(sum(flt(row["outstanding_amount"]) for row in overdue), 2),
		"as_of_date": str(today),
	}
	limit = min(max(cint(limit) or 100, 1), 500)
	visible = result[:limit]
	attach_payment_limits(visible)
	return success(
		{
			"invoices": visible,
			"summary": summary,
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def payment_modes(company=None):
	require_roles(BILLING_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	mode = _user_mode(ctx, roles)
	companies = _company_filter(ctx, mode)
	if not company:
		company = ctx.get("company") or default_company(ctx)
		if not company:
			company = frappe.db.get_single_value("SFA Settings", "default_company")
	if not company:
		company = frappe.db.get_single_value("Global Defaults", "default_company")
	if companies and company not in companies:
		frappe.throw(_("Perusahaan berada di luar izin Anda."), frappe.PermissionError)
	if company and not frappe.db.exists("Company", company):
		frappe.throw(_("Perusahaan tidak ditemukan."), frappe.DoesNotExistError)
	rows = []
	if company:
		fallback = frappe.db.get_value("Company", company, "default_cash_account")
		modes = frappe.get_all(
			"Mode of Payment",
			filters={"enabled": 1},
			fields=["name", "type"],
			order_by="name asc",
			limit=100,
		)
		accounts = {
			row.parent: row.default_account
			for row in frappe.get_all(
				"Mode of Payment Account",
				filters={"parent": ["in", [mode_row.name for mode_row in modes]], "company": company},
				fields=["parent", "default_account"],
				limit=500,
			)
		}
		for mode_row in modes:
			rows.append(
				{
					"mode_of_payment": mode_row.name,
					"type": mode_row.type,
					"default_account": accounts.get(mode_row.name) or fallback,
					"configured": bool(accounts.get(mode_row.name)),
				}
			)
	return success({"company": company, "modes_of_payment": rows})


@frappe.whitelist()
@guard_queue_decision("payment_entry_draft")
def payment_draft(
	uuid=None,
	customer=None,
	sales_invoice=None,
	references=None,
	amount=None,
	mode_of_payment=None,
	reference_no=None,
	reference_date=None,
	remarks=None,
	store_visit=None,
	client_created_at=None,
	canvass_session=None,
	transfer_proof=None,
	photo=None,
):
	require_roles(BILLING_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	mode = _user_mode(ctx, roles)
	if mode == "field":
		ctx = _field_context()
	if mode == "manager":
		frappe.throw(
			_("Sales Manager tidak dapat membuat Payment Entry Draft."), frappe.PermissionError
		)
	canvass_doc = None
	if canvass_session:
		if "Canvasser" not in roles:
			frappe.throw(
				_("Hanya Canvasser yang dapat membuat pembayaran sesi canvass."),
				frappe.PermissionError,
			)
		if not frappe.db.exists("Canvass Session", canvass_session):
			frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
		canvass_doc = frappe.get_doc("Canvass Session", canvass_session)
		if canvass_doc.status != "Open":
			frappe.throw(
				_("Pembayaran canvass hanya untuk sesi berstatus Open."), frappe.ValidationError
			)
		if canvass_doc.user != frappe.session.user and frappe.session.user != "Administrator":
			frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
		if mode == "field" and ctx.get("sales_person") != canvass_doc.sales_person:
			frappe.throw(_("Sales Person tidak sesuai sesi canvass."), frappe.PermissionError)
		canvass_session = canvass_doc.name
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	names, ctx = _scope_sales_persons(mode)
	customer, amount, parsed, invoices = _resolve_payment_references(
		customer, amount, sales_invoice, references, mode, names, ctx
	)
	if canvass_doc:
		for invoice in invoices:
			if invoice.custom_sfa_canvass_session != canvass_doc.name:
				frappe.throw(
					_("Sales Invoice {0} bukan bagian dari sesi canvass ini.").format(invoice.name),
					frappe.ValidationError,
				)
			if cint(invoice.is_return):
				frappe.throw(
					_("Sales Invoice retur tidak dapat dibayar melalui sesi canvass."),
					frappe.ValidationError,
				)
	proof_input = transfer_proof or photo
	proof_signature = normalize_file_url(proof_input) if proof_input else None
	signature = _payload_signature(
		customer,
		amount,
		mode_of_payment,
		store_visit,
		parsed,
		canvass_session=canvass_session,
		transfer_proof=proof_signature,
	)
	existing = _find_payment_by_uuid(uuid)
	if existing:
		is_conflict = signature != _doc_signature(existing)
		return _existing_payment_response(existing, mode, names, ctx, conflict_payload=is_conflict)
	invoice_names = sorted({invoice.name for invoice in invoices})
	lock_invoices(invoice_names)
	existing = _find_payment_by_uuid(uuid, locking=True)
	if existing:
		is_conflict = signature != _doc_signature(existing)
		return _existing_payment_response(existing, mode, names, ctx, conflict_payload=is_conflict)
	validate_reference_limits(
		invoice_names,
		parsed,
		current_payment=None,
		exclude_uuid=str(uuid),
		lock=True,
	)
	from sfa_mobile.utils.billing_guard import validate_payment_transfer_proof_input

	proof_url = validate_payment_transfer_proof_input(
		proof_input,
		mode_of_payment,
		user=frappe.session.user,
	)
	try:
		doc = _build_payment_entry(
			uuid,
			customer,
			amount,
			parsed,
			invoices,
			mode_of_payment,
			reference_no,
			reference_date,
			remarks,
			store_visit,
			client_created_at,
			ctx,
			mode,
			names,
			canvass_session=canvass_session,
			transfer_proof=proof_url,
		)
	except frappe.DuplicateEntryError:
		existing = _find_payment_by_uuid(uuid)
		if existing:
			is_conflict = signature != _doc_signature(existing)
			return _existing_payment_response(existing, mode, names, ctx, conflict_payload=is_conflict)
		raise
	return success({"payment": _payment_data(doc), "conflict": False})


@frappe.whitelist()
def payment_draft_list(status=None, limit=50):
	require_roles(BILLING_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	mode = _user_mode(ctx, roles)
	names, ctx = _scope_sales_persons(mode)
	filters = {"payment_type": "Receive", "custom_sfa_uuid": ["is", "set"]}
	if mode == "field":
		filters["custom_sfa_sales_person"] = ctx["sales_person"]
	elif mode == "manager" and names is not None:
		filters["custom_sfa_sales_person"] = ["in", list(names)]
	if mode == "accounts":
		companies = _allowed_companies(ctx)
		if companies:
			filters["company"] = ["in", companies]
	status_value = (status or "").strip().lower()
	if status_value in ("draft", "0"):
		filters["docstatus"] = 0
	elif status_value in ("submitted", "1"):
		filters["docstatus"] = 1
	else:
		filters["docstatus"] = ["in", [0, 1]]
	rows = frappe.get_all(
		"Payment Entry",
		filters=filters,
		fields=PAYMENT_FIELDS,
		order_by="creation desc",
		limit=min(max(cint(limit) or 50, 1), 200),
	)
	references = _reference_rows([row.name for row in rows])
	result = []
	for row in rows:
		item = {field: row.get(field) for field in PAYMENT_FIELDS}
		item["customer"] = row.party
		item["references"] = references.get(row.name, [])
		item["is_draft"] = row.docstatus == 0
		item["is_submitted"] = row.docstatus == 1
		result.append(item)
	return success({"payments": result, "server_time": server_time()})


@frappe.whitelist()
def payment_draft_detail(name=None, uuid=None):
	require_roles(BILLING_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	mode = _user_mode(ctx, roles)
	if mode == "field":
		ctx = _field_context()
	if not name and uuid:
		name = frappe.db.get_value("Payment Entry", {"custom_sfa_uuid": str(uuid)}, "name")
	if not name or not frappe.db.exists("Payment Entry", name):
		frappe.throw(_("Payment Entry tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Payment Entry", name)
	names, ctx = _scope_sales_persons(mode)
	_assert_payment_scope(doc, mode, names, ctx)
	return success({"payment": _payment_data(doc)})


@frappe.whitelist()
def submit_payment(name=None, uuid=None):
	require_roles(("Accounts User",))
	ctx = get_user_context()
	if not name and uuid:
		name = frappe.db.get_value("Payment Entry", {"custom_sfa_uuid": str(uuid)}, "name")
	if not name or not frappe.db.exists("Payment Entry", name):
		frappe.throw(_("Payment Entry tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Payment Entry", name)
	doc.check_permission("submit")
	if doc.payment_type != "Receive":
		frappe.throw(_("Hanya Payment Entry Receive yang dapat dikonfirmasi."), frappe.ValidationError)
	if not doc.custom_sfa_uuid:
		frappe.throw(_("Payment Entry ini bukan draft SFA Mobile."), frappe.ValidationError)
	if doc.docstatus == 1:
		return exists({"payment": _payment_data(doc)})
	if doc.docstatus == 2:
		frappe.throw(_("Payment Entry yang dibatalkan tidak dapat dikonfirmasi."), frappe.ValidationError)
	doc.submit()
	doc.reload()
	return success({"payment": _payment_data(doc)})
