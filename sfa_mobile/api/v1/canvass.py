import json

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow as apply_workflow_transition
from frappe.utils import add_days, cint, flt, getdate, now_datetime, nowdate

from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1.common import get_user_context, server_time
from sfa_mobile.utils.canvass_credit import normalize_payment_type
from sfa_mobile.utils.canvass import (
	INVOICE_BRIEF_FIELDS,
	allowed_warehouse_rows,
	apply_session_totals,
	build_invoice_rows,
	compute_session_totals,
	find_invoice_by_uuid,
	find_session_by_uuid,
	find_stock_entry_by_uuid,
	income_account_for,
	invoice_data,
	invoice_doc_signature,
	invoice_payload_signature,
	open_session_for_user,
	parse_items,
	session_data,
	session_invoice_rows,
	session_payment_rows,
	session_stock_entries,
	stock_entry_data,
	validate_allowed_warehouse,
	validate_vehicle_warehouse,
	vehicle_has_stock,
	vehicle_stock_rows,
)
from sfa_mobile.utils.catalog import (
	default_company,
	get_allowed_warehouses,
	get_stock_for_items,
)
from sfa_mobile.utils.context import check_customer_scope, require_roles, sfa_server_action
from sfa_mobile.utils.native_fields import (
	canvass_purpose_for_stock_entry,
	stock_entry_type_for_purpose,
)
from sfa_mobile.utils.sales_team import (
	attach_sales_person,
	get_sales_person,
	sales_team_row,
)
from sfa_mobile.utils.dates import parse_client_datetime
from sfa_mobile.utils.response import conflict, exists, success
from sfa_mobile.utils.supervision import allowed_sales_person_names
from sfa_mobile.utils.taxes import (
	apply_sales_taxes_to_document,
	tax_config_from_reference,
)
from sfa_mobile.utils.queue_actions import guard_queue_decision

CANVASS_ROLES = ("Canvasser",)
CANVASS_READ_ROLES = ("Canvasser", "Sales Manager", "Accounts User", "Stock User")
STOCK_ROLES = ("Stock User",)
ACCOUNTS_ROLES = ("Accounts User",)


def _canvasser_context():
	require_roles(CANVASS_ROLES)
	return get_user_context(require_employee=True, require_sales_person=True)


def _resolve_open_session(ctx, session_name=None):
	if session_name:
		if not frappe.db.exists("Canvass Session", session_name):
			frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
		doc = frappe.get_doc("Canvass Session", session_name)
		if doc.status != "Open":
			frappe.throw(
				_("Sesi canvass harus berstatus Open (status {0}).").format(doc.status),
				frappe.ValidationError,
			)
	else:
		doc = open_session_for_user(ctx["user"])
		if not doc:
			frappe.throw(
				_("Tidak ada sesi canvass Open. Buka sesi terlebih dahulu."),
				frappe.ValidationError,
			)
	user = frappe.session.user
	if user != "Administrator" and doc.user != user:
		frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
	if ctx.get("sales_person") and doc.sales_person != ctx["sales_person"]:
		frappe.throw(_("Sesi canvass milik Sales Person lain."), frappe.PermissionError)
	return doc


def _assert_session_read_scope(doc, ctx, roles):
	user = frappe.session.user
	if user == "Administrator" or "System Manager" in roles:
		return
	if "Accounts User" in roles:
		companies = ctx.get("companies")
		if companies and doc.company not in companies:
			frappe.throw(_("Sesi canvass berada di luar perusahaan Anda."), frappe.PermissionError)
		doc.check_permission("read")
		return
	if "Sales Manager" in roles:
		allowed = allowed_sales_person_names(user)
		if allowed is not None and doc.sales_person not in allowed:
			frappe.throw(_("Sesi canvass berada di luar tim Anda."), frappe.PermissionError)
		return
	if "Stock User" in roles:
		allowed = get_allowed_warehouses(require=True, company=doc.company, ctx=ctx)
		if doc.vehicle_warehouse not in {row["name"] for row in allowed}:
			frappe.throw(
				_("Gudang kendaraan sesi canvass berada di luar izin Anda."), frappe.PermissionError
			)
		doc.check_permission("read")
		return
	if "Canvasser" in roles:
		if doc.user != user and (not ctx.get("sales_person") or doc.sales_person != ctx["sales_person"]):
			frappe.throw(_("Sesi canvass milik canvasser lain."), frappe.PermissionError)
		return
	frappe.throw(_("Anda tidak memiliki izin untuk aksi ini."), frappe.PermissionError)


def _parse_deposits(deposits):
	if deposits is None:
		return []
	if isinstance(deposits, str):
		try:
			deposits = json.loads(deposits)
		except ValueError:
			frappe.throw(_("Format deposits tidak valid."), frappe.ValidationError)
	if not isinstance(deposits, list):
		frappe.throw(_("deposits harus berupa daftar."), frappe.ValidationError)
	if len(deposits) > 20:
		frappe.throw(_("Maksimal 20 baris setoran."), frappe.ValidationError)
	parsed = []
	for idx, row in enumerate(deposits, start=1):
		if not isinstance(row, dict):
			frappe.throw(_("Setoran #{0} tidak valid.").format(idx), frappe.ValidationError)
		amount = flt(row.get("amount"))
		if amount <= 0:
			frappe.throw(_("Setoran #{0}: amount harus lebih dari 0.").format(idx), frappe.ValidationError)
		mode = (row.get("mode_of_payment") or "").strip() or None
		if mode and not frappe.db.exists("Mode of Payment", mode):
			frappe.throw(_("Setoran #{0}: Mode of Payment tidak ditemukan.").format(idx), frappe.ValidationError)
		payment_entry = (row.get("payment_entry") or "").strip() or None
		if payment_entry and not frappe.db.exists("Payment Entry", payment_entry):
			frappe.throw(_("Setoran #{0}: Payment Entry tidak ditemukan.").format(idx), frappe.ValidationError)
		parsed.append(
			{
				"deposit_date": getdate(row.get("deposit_date") or nowdate()),
				"mode_of_payment": mode,
				"amount": round(amount, 2),
				"reference_no": (row.get("reference_no") or "").strip() or None,
				"payment_entry": payment_entry,
			}
		)
	return parsed


def _payment_reference_session(references):
	parsed = billing_api._parse_references(references)
	if parsed and parsed[0]["reference_doctype"] == "Sales Invoice":
		return frappe.db.get_value(
			"Sales Invoice", parsed[0]["reference_name"], "custom_sfa_canvass_session"
		)
	return None


@frappe.whitelist()
def vehicle_warehouses():
	require_roles(("Canvasser", "Stock User"))
	ctx = get_user_context()
	allowed = allowed_warehouse_rows(ctx, require=True)
	def shape(row):
		return {
			"name": row["name"],
			"warehouse_name": row.get("warehouse_name") or row["name"],
			"company": row.get("company"),
			"warehouse_type": row.get("warehouse_type"),
			"is_vehicle": bool(row.get("is_vehicle")),
		}
	return success(
		{
			"warehouses": [shape(row) for row in allowed],
			"vehicle_warehouses": [shape(row) for row in allowed if row.get("is_vehicle")],
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def session_open(uuid=None, vehicle_warehouse=None, opening_cash=0, session_date=None, notes=None):
	ctx = _canvasser_context()
	roles = set(frappe.get_roles())
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	company = ctx.get("company") or default_company(ctx)
	validate_vehicle_warehouse(vehicle_warehouse, ctx, company=company)
	session_date = getdate(session_date or nowdate())
	opening_cash = flt(opening_cash)
	if opening_cash < 0:
		frappe.throw(_("opening_cash tidak boleh negatif."), frappe.ValidationError)
	signature = {
		"session_date": str(session_date),
		"vehicle_warehouse": vehicle_warehouse,
		"opening_cash": round(opening_cash, 2),
		"user": ctx["user"],
	}
	existing = find_session_by_uuid(uuid)
	if existing:
		if existing.user != ctx["user"] and frappe.session.user != "Administrator":
			frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
		existing_signature = {
			"session_date": str(getdate(existing.session_date)),
			"vehicle_warehouse": existing.vehicle_warehouse,
			"opening_cash": round(flt(existing.opening_cash), 2),
			"user": existing.user,
		}
		if existing_signature != signature:
			return conflict(
				{"session": session_data(existing), "conflict": True, "reason": "Payload berbeda untuk uuid yang sama."}
			)
		return exists({"session": session_data(existing), "conflict": False})
	other_open = frappe.db.get_value(
		"Canvass Session",
		{"user": ctx["user"], "session_date": session_date, "status": "Open"},
		"name",
	)
	if other_open:
		frappe.throw(
			_("Masih ada sesi canvass Open untuk user ini pada tanggal tersebut: {0}.").format(other_open),
			frappe.ValidationError,
		)
	try:
		doc = frappe.get_doc(
			{
				"doctype": "Canvass Session",
				"uuid": str(uuid),
				"session_date": session_date,
				"sales_person": ctx["sales_person"],
				"employee": ctx["employee"]["name"],
				"user": ctx["user"],
				"company": company,
				"vehicle_warehouse": vehicle_warehouse,
				"status": "Open",
				"opened_at": now_datetime(),
				"opening_cash": round(opening_cash, 2),
				"notes": notes,
			}
		)
		with sfa_server_action("canvass_session", "open"):
			doc.insert()
	except frappe.DuplicateEntryError:
		existing = find_session_by_uuid(uuid)
		if existing:
			return exists({"session": session_data(existing), "conflict": False})
		raise
	return success({"session": session_data(doc), "conflict": False})


@frappe.whitelist()
def current():
	ctx = _canvasser_context()
	doc = open_session_for_user(ctx["user"])
	return success({"session": session_data(doc, with_details=True) if doc else None, "server_time": server_time()})


@frappe.whitelist()
def session_list(status=None, limit=30):
	require_roles(CANVASS_READ_ROLES)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	user = frappe.session.user
	filters = {}
	if user != "Administrator" and "System Manager" not in roles:
		if "Accounts User" in roles:
			companies = ctx.get("companies")
			if companies:
				filters["company"] = ["in", companies]
		elif "Sales Manager" in roles:
			allowed = allowed_sales_person_names(user)
			if allowed is not None:
				if not allowed:
					frappe.throw(_("User Permission Sales Person belum diatur."), frappe.PermissionError)
				filters["sales_person"] = ["in", list(allowed)]
		elif "Stock User" in roles:
			allowed = get_allowed_warehouses(require=True, ctx=ctx)
			filters["vehicle_warehouse"] = ["in", [row["name"] for row in allowed]]
		elif "Canvasser" in roles:
			filters["user"] = user
		else:
			frappe.throw(_("Anda tidak memiliki izin untuk aksi ini."), frappe.PermissionError)
	if status:
		filters["status"] = status
	rows = frappe.get_all(
		"Canvass Session",
		filters=filters,
		fields=["name"],
		order_by="session_date desc, creation desc",
		limit=min(max(cint(limit) or 30, 1), 100),
	)
	sessions = []
	for row in rows:
		doc = frappe.get_doc("Canvass Session", row.name)
		sessions.append(session_data(doc))
	return success({"sessions": sessions, "server_time": server_time()})


@frappe.whitelist()
def session_detail(name):
	require_roles(CANVASS_READ_ROLES)
	if not name or not frappe.db.exists("Canvass Session", name):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	doc = frappe.get_doc("Canvass Session", name)
	_assert_session_read_scope(doc, ctx, roles)
	return success({"session": session_data(doc, with_details=True), "server_time": server_time()})


@frappe.whitelist()
def session_close(name=None, deposited_amount=None, deposits=None, notes=None):
	ctx = _canvasser_context()
	if not name or not frappe.db.exists("Canvass Session", name):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Canvass Session", name)
	if doc.user != ctx["user"] and frappe.session.user != "Administrator":
		frappe.throw(_("Sesi canvass milik canvasser lain."), frappe.PermissionError)
	if doc.sales_person != ctx["sales_person"]:
		frappe.throw(_("Sesi canvass milik Sales Person lain."), frappe.PermissionError)
	if doc.status != "Open":
		frappe.throw(
			_("Hanya sesi berstatus Open yang dapat ditutup (status {0}).").format(doc.status),
			frappe.ValidationError,
		)
	deposit_rows = _parse_deposits(deposits)
	deposited = flt(deposited_amount) if deposited_amount is not None else sum(
		row["amount"] for row in deposit_rows
	)
	if deposited < 0:
		frappe.throw(_("deposited_amount tidak boleh negatif."), frappe.ValidationError)
	if deposit_rows:
		deposit_total = round(sum(row["amount"] for row in deposit_rows), 2)
		if abs(deposit_total - round(deposited, 2)) > 0.01:
			frappe.throw(
				_("Total rincian setoran ({0}) harus sama dengan deposited_amount ({1}).").format(
					deposit_total, deposited
				),
				frappe.ValidationError,
			)
	doc.deposited_amount = round(deposited, 2)
	if notes is not None:
		doc.notes = notes
	doc.set("deposits", [])
	for row in deposit_rows:
		doc.append("deposits", row)
	doc.status = "Closed"
	doc.closed_at = now_datetime()
	totals = apply_session_totals(doc)
	doc.variance_amount = round(totals["cash_expected"] - doc.deposited_amount, 2)
	with sfa_server_action("canvass_session", "close"):
		doc.save()
	return success({"session": session_data(doc), "server_time": server_time()})


@frappe.whitelist()
def session_late_deposit(name=None, uuid=None, deposits=None, reason=None):
	if not name or not frappe.db.exists("Canvass Session", name):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	uuid_value = str(uuid or "").strip()
	if not uuid_value:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	reason_text = (reason or "").strip()
	if not reason_text:
		frappe.throw(_("Alasan setoran susulan wajib diisi."), frappe.ValidationError)
	parsed_rows = _parse_deposits(deposits)
	if not parsed_rows:
		frappe.throw(_("Minimal satu setoran susulan diperlukan."), frappe.ValidationError)
	for idx, row in enumerate(parsed_rows, start=1):
		if not row.get("reference_no"):
			frappe.throw(
				_("Setoran susulan #{0}: reference_no wajib diisi.").format(idx),
				frappe.ValidationError,
			)
	# Serialisasi permintaan bersamaan untuk sesi yang sama.
	frappe.db.get_value("Canvass Session", name, "name", for_update=True)
	doc = _load_reconcilable_session(name)
	existing = next(
		(
			row
			for row in doc.get("deposits") or []
			if (row.get("late_deposit_uuid") or "").strip() == uuid_value
		),
		None,
	)
	if existing:
		return exists(_late_deposit_payload(doc))
	old_deposited = flt(doc.deposited_amount)
	added_amount = round(sum(flt(row["amount"]) for row in parsed_rows), 2)
	for row in parsed_rows:
		doc.append(
			"deposits",
			{
				**row,
				"recorded_by": frappe.session.user,
				"reason": reason_text,
				"late_deposit_uuid": uuid_value,
			},
		)
	doc.deposited_amount = round(old_deposited + added_amount, 2)
	totals = apply_session_totals(doc)
	doc.variance_amount = round(totals["cash_expected"] - doc.deposited_amount, 2)
	with sfa_server_action("canvass_session", "late_deposit"):
		doc.save()
	return success(_late_deposit_payload(doc))


def _late_deposit_payload(doc):
	totals = compute_session_totals(doc)
	deposited = flt(doc.deposited_amount)
	variance = round(flt(totals["cash_expected"]) - deposited, 2)
	overpaid = variance < -0.01
	return {
		"session": session_data(doc),
		"deposited_amount": deposited,
		"variance_amount": variance,
		"overpaid": overpaid,
		"overpayment_amount": round(abs(variance), 2) if overpaid else 0,
		"requires_decision": overpaid,
		"server_time": server_time(),
	}


def _load_reconcilable_session(name):
	require_roles(ACCOUNTS_ROLES)
	if not name or not frappe.db.exists("Canvass Session", name):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Canvass Session", name)
	doc.check_permission("write")
	if frappe.session.user in (doc.user, doc.owner):
		frappe.throw(
			_("Pembuat sesi canvass tidak dapat merekonsiliasi sesinya sendiri."),
			frappe.PermissionError,
		)
	if doc.status != "Closed":
		frappe.throw(
			_("Hanya sesi berstatus Closed yang dapat direkonsiliasi (status {0}).").format(doc.status),
			frappe.ValidationError,
		)
	return doc


def _reconcile_state(doc):
	totals = compute_session_totals(doc)
	draft_sales_invoices = frappe.get_all(
		"Sales Invoice",
		filters={"custom_sfa_canvass_session": doc.name, "docstatus": 0},
		fields=[
			"name",
			"customer",
			"customer_name",
			"is_return",
			"grand_total",
			"posting_date",
		],
		order_by="creation asc",
		limit=100,
	)
	draft_payments = frappe.get_all(
		"Payment Entry",
		filters={"custom_sfa_canvass_session": doc.name, "docstatus": 0},
		fields=[
			"name",
			"party",
			"party_name",
			"paid_amount",
			"received_amount",
			"posting_date",
			"mode_of_payment",
			"status",
		],
		order_by="creation asc",
		limit=100,
	)
	deposited = flt(doc.deposited_amount)
	variance = round(totals["cash_expected"] - deposited, 2)
	stock_rows = vehicle_stock_rows(doc.vehicle_warehouse)
	return {
		"totals": totals,
		"cash_expected": totals["cash_expected"],
		"deposited_amount": deposited,
		"variance_amount": variance,
		"draft_sales_invoices": draft_sales_invoices,
		"draft_invoices": [row for row in draft_sales_invoices if not cint(row.is_return)],
		"draft_returns": [row for row in draft_sales_invoices if cint(row.is_return)],
		"draft_payments": draft_payments,
		"vehicle_stock": stock_rows,
		"vehicle_has_stock": vehicle_has_stock(doc.vehicle_warehouse),
	}


@frappe.whitelist()
def session_reconcile_preview(name=None):
	doc = _load_reconcilable_session(name)
	state = _reconcile_state(doc)
	preview = {
		"cash_expected": state["cash_expected"],
		"deposited_amount": state["deposited_amount"],
		"variance_amount": state["variance_amount"],
		"draft_invoices": state["draft_invoices"],
		"draft_returns": state["draft_returns"],
		"draft_payments": state["draft_payments"],
		"vehicle_stock": state["vehicle_stock"],
		"vehicle_has_stock": state["vehicle_has_stock"],
		"has_draft_invoice": bool(state["draft_sales_invoices"]),
		"has_draft_payment": bool(state["draft_payments"]),
		"has_variance": abs(flt(state["variance_amount"])) > 0.01,
		"ready": not state["draft_sales_invoices"]
		and not state["draft_payments"]
		and abs(flt(state["variance_amount"])) <= 0.01
		and not state["vehicle_has_stock"],
	}
	return success(
		{
			"session": session_data(doc, with_details=True),
			"preview": preview,
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def session_reconcile(name=None, notes=None):
	doc = _load_reconcilable_session(name)
	state = _reconcile_state(doc)
	draft_si_names = [row.name for row in state["draft_sales_invoices"]]
	if draft_si_names:
		frappe.throw(
			_("Masih ada Sales Invoice draft pada sesi ini: {0}.").format(
				", ".join(draft_si_names[:5])
			),
			frappe.ValidationError,
		)
	draft_pe_names = [row.name for row in state["draft_payments"]]
	if draft_pe_names:
		frappe.throw(
			_("Masih ada Payment Entry draft yang belum dikonfirmasi: {0}.").format(
				", ".join(draft_pe_names[:5])
			),
			frappe.ValidationError,
		)
	totals = state["totals"]
	doc.total_invoiced = totals["total_invoiced"]
	doc.total_collected = totals["total_collected"]
	doc.total_returns = totals["total_returns"]
	doc.cash_expected = totals["cash_expected"]
	doc.variance_amount = state["variance_amount"]
	if abs(flt(doc.variance_amount)) > 0.01:
		frappe.throw(
			_("Selisih kas canvass {0}; kas seharusnya {1}, setoran {2}.").format(
				flt(doc.variance_amount), flt(totals["cash_expected"]), flt(doc.deposited_amount)
			),
			frappe.ValidationError,
		)
	if state["vehicle_has_stock"]:
		frappe.throw(
			_("Masih ada stok di gudang kendaraan {0}; lakukan retur stok terlebih dahulu.").format(
				doc.vehicle_warehouse
			),
			frappe.ValidationError,
		)
	doc.status = "Reconciled"
	doc.reconciled_by = frappe.session.user
	doc.reconciled_at = now_datetime()
	if notes is not None:
		doc.reconcile_notes = notes
	with sfa_server_action("canvass_session", "reconcile"):
		doc.save()
	return success({"session": session_data(doc), "server_time": server_time()})

@frappe.whitelist()
def vehicle_stock(session=None, warehouse=None):
	require_roles(("Canvasser", "Stock User"))
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	if session:
		if not frappe.db.exists("Canvass Session", session):
			frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
		session_doc = frappe.get_doc("Canvass Session", session)
		_assert_session_read_scope(session_doc, ctx, roles)
		warehouse = session_doc.vehicle_warehouse
	elif not warehouse and "Canvasser" in roles:
		session_doc = open_session_for_user(ctx["user"])
		if not session_doc:
			frappe.throw(_("Tidak ada sesi canvass Open."), frappe.ValidationError)
		warehouse = session_doc.vehicle_warehouse
	if not warehouse:
		frappe.throw(_("warehouse atau session wajib diisi."), frappe.ValidationError)
	validate_allowed_warehouse(warehouse, ctx, allow_vehicle=True)
	return success(
		{
			"warehouse": warehouse,
			"items": vehicle_stock_rows(warehouse),
			"server_time": server_time(),
		}
	)


def _existing_invoice_response(doc, ctx, signature, conflict_payload=False):
	session_doc = frappe.get_doc("Canvass Session", doc.custom_sfa_canvass_session)
	if session_doc.user != ctx["user"] and frappe.session.user != "Administrator":
		frappe.throw(_("Sales Invoice canvass milik canvasser lain."), frappe.PermissionError)
	if session_doc.sales_person != ctx["sales_person"] and frappe.session.user != "Administrator":
		frappe.throw(_("Sales Invoice canvass milik Sales Person lain."), frappe.PermissionError)
	if conflict_payload:
		return conflict(
			{
				"invoice": invoice_data(doc),
				"conflict": True,
				"reason": "Payload berbeda dengan dokumen server untuk uuid yang sama.",
			}
		)
	return exists({"invoice": invoice_data(doc), "conflict": False})


@frappe.whitelist()
@guard_queue_decision("canvass_invoice")
def invoice(
	uuid=None,
	customer=None,
	items=None,
	session=None,
	store_visit=None,
	client_created_at=None,
	payment_type=None,
	tax_category=None,
	taxes_and_charges=None,
	taxes=None,
	**kwargs,
):
	ctx = _canvasser_context()
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	if not customer:
		frappe.throw(_("customer wajib diisi."), frappe.ValidationError)
	session_doc = _resolve_open_session(ctx, session)
	parsed_items = parse_items(items)
	payment_type = normalize_payment_type(payment_type)
	signature = invoice_payload_signature(
		customer, session_doc.name, parsed_items, payment_type=payment_type
	)
	existing = find_invoice_by_uuid(uuid)
	if existing:
		is_conflict = signature != invoice_doc_signature(existing)
		return _existing_invoice_response(existing, ctx, signature, conflict_payload=is_conflict)
	customer_doc = check_customer_scope(customer)
	customer_sales_person = get_sales_person(customer_doc)
	if customer_sales_person and customer_sales_person != ctx["sales_person"]:
		frappe.throw(_("Outlet ini bukan milik Sales Person Anda."), frappe.PermissionError)
	visit_name = None
	if store_visit:
		if not frappe.db.exists("Store Visit", store_visit):
			resolved = frappe.db.get_value("Store Visit", {"uuid": str(store_visit)}, "name")
			if resolved:
				store_visit = resolved
		if not frappe.db.exists("Store Visit", store_visit):
			frappe.throw(_("Store Visit tidak ditemukan."), frappe.DoesNotExistError)
		visit = frappe.get_doc("Store Visit", store_visit)
		if visit.customer != customer:
			frappe.throw(_("Store Visit tidak sesuai customer."), frappe.ValidationError)
		if visit.sales_person != ctx["sales_person"]:
			frappe.throw(_("Kunjungan ini milik sales lain."), frappe.PermissionError)
		visit_name = visit.name
	company = session_doc.company or ctx.get("company") or default_company(ctx)
	rows, first_pricing = build_invoice_rows(
		parsed_items,
		customer_doc,
		customer,
		company,
		session_doc.vehicle_warehouse,
	)
	posting_date = getdate(nowdate())
	payload = {
		"doctype": "Sales Invoice",
		"customer": customer,
		"company": company,
		"posting_date": posting_date,
		"due_date": posting_date,
		"currency": first_pricing["currency"],
		"conversion_rate": first_pricing["conversion_rate"] or 1,
		"selling_price_list": first_pricing["price_list"],
		"price_list_currency": first_pricing["price_list_currency"],
		"plc_conversion_rate": 1,
		"update_stock": 1,
		"set_warehouse": session_doc.vehicle_warehouse,
		"ignore_pricing_rule": 0,
		"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
		"custom_sfa_uuid": str(uuid),
		"custom_sfa_canvass_session": session_doc.name,
		"custom_sfa_canvass_payment_type": payment_type,
		"custom_sfa_store_visit": visit_name,
		"custom_sfa_client_created_at": parse_client_datetime(client_created_at) or now_datetime(),
		"sales_team": [sales_team_row(ctx["sales_person"])],
		"items": rows,
	}
	if payment_type == "Credit":
		payment_terms = (
			customer_doc.get("payment_terms")
			if customer_doc.meta.has_field("payment_terms")
			else None
		)
		if payment_terms and frappe.db.exists("Payment Terms Template", payment_terms):
			payload["payment_terms_template"] = payment_terms
			payload.pop("due_date", None)
	try:
		doc = frappe.get_doc(payload)
		apply_sales_taxes_to_document(
			doc, customer_doc=customer_doc, company=company, posting_date=posting_date
		)
		doc.insert()
		doc.submit()
	except frappe.DuplicateEntryError:
		existing = find_invoice_by_uuid(uuid)
		if existing:
			return _existing_invoice_response(existing, ctx, signature)
		raise
	return success({"invoice": invoice_data(doc), "conflict": False})


def _returned_qty_map(original_name):
	rows = frappe.get_all(
		"Sales Invoice",
		filters={
			"return_against": original_name,
			"docstatus": ["in", [0, 1]],
			"is_return": 1,
		},
		fields=["name", "workflow_state"],
		limit=100,
	)
	returns = [row.name for row in rows if row.get("workflow_state") != "Ditolak"]
	if not returns:
		return {}
	result = {}
	for row in frappe.get_all(
		"Sales Invoice Item",
		filters={"parent": ["in", returns]},
		fields=["item_code", "uom", "qty"],
		limit=1000,
	):
		key = (row.item_code, row.uom or "")
		result[key] = result.get(key, 0.0) + abs(flt(row.qty))
	return result


@frappe.whitelist()
@guard_queue_decision("canvass_return")
def create_return(
	uuid=None,
	return_against=None,
	items=None,
	session=None,
	client_created_at=None,
	tax_category=None,
	taxes_and_charges=None,
	taxes=None,
	**kwargs,
):
	ctx = _canvasser_context()
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	if not return_against or not frappe.db.exists("Sales Invoice", return_against):
		frappe.throw(_("Sales Invoice asal tidak ditemukan."), frappe.DoesNotExistError)
	original = frappe.get_doc("Sales Invoice", return_against)
	if original.docstatus != 1 or cint(original.is_return):
		frappe.throw(
			_("Retur hanya untuk Sales Invoice submitted non-retur."), frappe.ValidationError
		)
	session_name = session or original.custom_sfa_canvass_session
	if not session_name:
		frappe.throw(_("Sales Invoice bukan transaksi canvass."), frappe.ValidationError)
	if original.custom_sfa_canvass_session and original.custom_sfa_canvass_session != session_name:
		frappe.throw(_("Sales Invoice tidak berada pada sesi canvass yang diminta."), frappe.ValidationError)
	session_doc = _resolve_open_session(ctx, session_name)
	customer_doc = check_customer_scope(original.customer)
	customer_sales_person = get_sales_person(customer_doc)
	if customer_sales_person and customer_sales_person != ctx["sales_person"]:
		frappe.throw(_("Outlet ini bukan milik Sales Person Anda."), frappe.PermissionError)
	original_items = {}
	for row in original.get("items") or []:
		if cint(row.get("is_free_item")):
			continue
		key = (row.item_code, row.uom or "")
		if key not in original_items:
			original_items[key] = row
	returned_map = _returned_qty_map(original.name)
	requested = parse_items(items) if items is not None else None
	if requested is None:
		requested = []
		for key, row in original_items.items():
			remaining = flt(row.qty) - flt(returned_map.get(key))
			if remaining > 0.0001:
				requested.append(
					{"item_code": row.item_code, "qty": remaining, "uom": row.uom or None}
				)
		if not requested:
			frappe.throw(_("Semua item faktur sudah diretur."), frappe.ValidationError)
	signature = {
		"return_against": original.name,
		"session": session_doc.name,
		"items": sorted(
			(row["item_code"], round(flt(row["qty"]), 6), row["uom"] or "") for row in requested
		),
	}
	existing = find_invoice_by_uuid(uuid)
	if existing:
		if existing.custom_sfa_canvass_session != session_doc.name:
			frappe.throw(_("Sales Invoice canvass milik canvasser lain."), frappe.PermissionError)
		existing_signature = {
			"return_against": existing.return_against,
			"session": existing.custom_sfa_canvass_session,
			"items": sorted(
				(
					row.item_code,
					round(abs(flt(row.qty)), 6),
					row.uom or "",
				)
				for row in existing.get("items") or []
			),
		}
		if existing_signature != signature:
			return conflict(
				{
					"invoice": invoice_data(existing),
					"conflict": True,
					"reason": "Payload retur berbeda dengan dokumen server untuk uuid yang sama.",
				}
			)
		return exists({"invoice": invoice_data(existing), "conflict": False})
	company = session_doc.company or original.company
	return_rows = []
	for idx, row in enumerate(requested, start=1):
		item_code = row["item_code"]
		uom = row["uom"]
		key = None
		for candidate_key, original_row in original_items.items():
			if candidate_key[0] == item_code and (not uom or candidate_key[1] == uom):
				key = candidate_key
				break
		if key is None:
			frappe.throw(
				_("Baris #{0}: Item {1} tidak ada pada faktur asal.").format(idx, item_code),
				frappe.ValidationError,
			)
		original_row = original_items[key]
		remaining = flt(original_row.qty) - flt(returned_map.get(key))
		if flt(row["qty"]) > remaining + 0.0001:
			frappe.throw(
				_("Baris #{0}: qty retur {1} melebihi sisa yang dapat diretur ({2}).").format(
					idx, flt(row["qty"]), remaining
				),
				frappe.ValidationError,
			)
		conversion_factor = flt(original_row.conversion_factor) or 1
		return_rows.append(
			{
				"item_code": item_code,
				"item_name": original_row.item_name,
				"description": original_row.description,
				"qty": -flt(row["qty"]),
				"uom": original_row.uom,
				"conversion_factor": conversion_factor,
				"stock_qty": -flt(row["qty"]) * conversion_factor,
				"rate": flt(original_row.rate),
				"price_list_rate": flt(original_row.price_list_rate),
				"discount_percentage": flt(original_row.discount_percentage),
				"discount_amount": flt(original_row.discount_amount),
				"warehouse": session_doc.vehicle_warehouse,
				"income_account": original_row.income_account
				or income_account_for(item_code, company),
				"cost_center": original_row.cost_center
				or frappe.get_cached_value("Company", company, "cost_center"),
				"item_tax_template": original_row.get("item_tax_template"),
				"item_tax_rate": original_row.get("item_tax_rate"),
				"sales_invoice_item": original_row.name,
			}
		)
	try:
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": original.customer,
				"company": company,
				"posting_date": getdate(nowdate()),
				"due_date": getdate(nowdate()),
				"currency": original.currency,
				"conversion_rate": original.conversion_rate or 1,
				"selling_price_list": original.selling_price_list,
				"price_list_currency": original.price_list_currency or original.currency,
				"plc_conversion_rate": original.plc_conversion_rate or 1,
				"is_return": 1,
				"return_against": original.name,
				"ignore_pricing_rule": 1,
				"update_stock": 1,
				"set_warehouse": session_doc.vehicle_warehouse,
				"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
				"custom_sfa_uuid": str(uuid),
				"custom_sfa_canvass_session": session_doc.name,
				"custom_sfa_canvass_payment_type": original.get("custom_sfa_canvass_payment_type")
				or "Credit",
				"custom_sfa_client_created_at": parse_client_datetime(client_created_at) or now_datetime(),
				"sales_team": [sales_team_row(ctx["sales_person"])],
				"items": return_rows,
				**tax_config_from_reference(original),
			}
		)
		doc.insert()
		doc = apply_workflow_transition(doc, "Ajukan Retur")
		doc.reload()
	except frappe.DuplicateEntryError:
		existing = find_invoice_by_uuid(uuid)
		if existing:
			return exists({"invoice": invoice_data(existing), "conflict": False})
		raise
	return success({"invoice": invoice_data(doc), "conflict": False})


@frappe.whitelist()
@guard_queue_decision("canvass_payment")
def payment(
	uuid=None,
	customer=None,
	sales_invoice=None,
	references=None,
	amount=None,
	mode_of_payment=None,
	reference_no=None,
	reference_date=None,
	remarks=None,
	client_created_at=None,
	session=None,
	transfer_proof=None,
	photo=None,
):
	ctx = _canvasser_context()
	session_name = session
	if not session_name and sales_invoice:
		session_name = frappe.db.get_value(
			"Sales Invoice", sales_invoice, "custom_sfa_canvass_session"
		)
	if not session_name and references:
		session_name = _payment_reference_session(references)
	if not session_name:
		frappe.throw(_("session atau sales_invoice wajib diisi."), frappe.ValidationError)
	session_doc = _resolve_open_session(ctx, session_name)
	return billing_api.payment_draft(
		uuid=uuid,
		customer=customer,
		sales_invoice=sales_invoice,
		references=references,
		amount=amount,
		mode_of_payment=mode_of_payment,
		reference_no=reference_no,
		reference_date=reference_date,
		remarks=remarks,
		client_created_at=client_created_at,
		canvass_session=session_doc.name,
		transfer_proof=transfer_proof,
		photo=photo,
	)


@frappe.whitelist()
def invoice_detail(name=None):
	require_roles(CANVASS_READ_ROLES)
	if not name or not frappe.db.exists("Sales Invoice", name):
		frappe.throw(_("Sales Invoice tidak ditemukan."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Sales Invoice", name)
	if not doc.custom_sfa_canvass_session:
		frappe.throw(_("Sales Invoice ini bukan transaksi canvass."), frappe.ValidationError)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	session_doc = frappe.get_doc("Canvass Session", doc.custom_sfa_canvass_session)
	_assert_session_read_scope(session_doc, ctx, roles)
	return success({"invoice": invoice_data(doc), "server_time": server_time()})


@frappe.whitelist()
def history(limit=50):
	ctx = _canvasser_context()
	limit = min(max(cint(limit) or 50, 1), 200)
	session_names = frappe.get_all(
		"Canvass Session",
		filters={"user": ctx["user"]},
		fields=["name"],
		order_by="session_date desc, creation desc",
		limit=20,
	)
	sessions = [session_data(frappe.get_doc("Canvass Session", row.name)) for row in session_names]
	names = [row["name"] for row in session_names]
	invoices = []
	if names:
		invoices = frappe.get_all(
			"Sales Invoice",
			filters={"custom_sfa_canvass_session": ["in", names], "docstatus": 1},
			fields=INVOICE_BRIEF_FIELDS,
			order_by="creation desc",
			limit=limit,
		)
		attach_sales_person("Sales Invoice", invoices, customer_fallback=True)
	return success(
		{
			"sessions": sessions,
			"invoices": invoices,
			"server_time": server_time(),
		}
	)


def _parsed_items_signature(parsed_items):
	rows = []
	for row in parsed_items:
		uom = row["uom"] or frappe.db.get_value("Item", row["item_code"], "stock_uom")
		rows.append((row["item_code"], round(flt(row["qty"]), 6), uom or ""))
	return sorted(rows)


def _stock_entry_signature(doc):
	return {
		"session": doc.get("custom_sfa_canvass_session"),
		"purpose": canvass_purpose_for_stock_entry(doc),
		"from_warehouse": doc.from_warehouse,
		"to_warehouse": doc.to_warehouse,
		"items": sorted((row.item_code, round(flt(row.qty), 6), row.uom or "") for row in doc.get("items") or []),
	}


def _build_stock_entry(uuid, session_doc, purpose, warehouse, items, remarks=None):
	ctx = get_user_context()
	company = session_doc.company or ctx.get("company") or default_company(ctx)
	if purpose == "Load":
		from_warehouse = warehouse
		to_warehouse = session_doc.vehicle_warehouse
		validate_allowed_warehouse(from_warehouse, ctx, company=company, allow_vehicle=False)
		validate_vehicle_warehouse(to_warehouse, ctx, company=company)
		source_warehouse = from_warehouse
	else:
		from_warehouse = session_doc.vehicle_warehouse
		to_warehouse = warehouse
		validate_vehicle_warehouse(from_warehouse, ctx, company=company)
		validate_allowed_warehouse(to_warehouse, ctx, company=company, allow_vehicle=False)
		source_warehouse = from_warehouse
	parsed_items = parse_items(items)
	allowed = allowed_warehouse_rows(ctx, company=company, require=True)
	source_row = next(item for item in allowed if item["name"] == source_warehouse)
	rows = []
	required = {}
	for idx, row in enumerate(parsed_items, start=1):
		item_code = row["item_code"]
		if not frappe.db.exists("Item", item_code):
			frappe.throw(_("Baris #{0}: Item {1} tidak ditemukan.").format(idx, item_code), frappe.DoesNotExistError)
		item_meta = frappe.db.get_value(
			"Item", item_code, ["stock_uom", "is_stock_item", "disabled"], as_dict=True
		)
		if item_meta.disabled or not cint(item_meta.is_stock_item):
			frappe.throw(_("Baris #{0}: Item {1} bukan item stok aktif.").format(idx, item_code), frappe.ValidationError)
		uom = row["uom"] or item_meta.stock_uom
		if uom == item_meta.stock_uom:
			conversion_factor = 1.0
		else:
			conversion_factor = flt(
				frappe.db.get_value(
					"UOM Conversion Detail", {"parent": item_code, "uom": uom}, "conversion_factor"
				)
			)
			if not conversion_factor:
				frappe.throw(_("Baris #{0}: UOM {1} tidak valid untuk item {2}.").format(idx, uom, item_code), frappe.ValidationError)
		stock_qty = flt(row["qty"]) * conversion_factor
		required[item_code] = required.get(item_code, 0.0) + stock_qty
		valuation_rate = flt(
			frappe.db.get_value(
				"Bin", {"item_code": item_code, "warehouse": source_warehouse}, "valuation_rate"
			)
		)
		item_row = {
			"item_code": item_code,
			"item_name": frappe.db.get_value("Item", item_code, "item_name"),
			"qty": flt(row["qty"]),
			"uom": uom,
			"conversion_factor": conversion_factor,
			"stock_qty": stock_qty,
			"s_warehouse": from_warehouse,
			"t_warehouse": to_warehouse,
		}
		if valuation_rate:
			item_row["basic_rate"] = valuation_rate
		rows.append(item_row)
	stock_map = get_stock_for_items(list(required.keys()), [source_row])
	for item_code, needed in required.items():
		by_wh = stock_map.get(item_code, {}).get("by_warehouse") or []
		available = flt(by_wh[0].get("available_qty")) if by_wh else 0.0
		if needed > available + 0.0001:
			frappe.throw(
				_("Stok {0} di {1} kurang: butuh {2}, tersedia {3}.").format(
					item_code, source_warehouse, needed, available
				),
				frappe.ValidationError,
			)
	stock_entry_type = stock_entry_type_for_purpose(purpose)
	if not stock_entry_type:
		frappe.throw(_("Purpose canvass harus Load atau Return."), frappe.ValidationError)
	payload = {
		"doctype": "Stock Entry",
		"stock_entry_type": stock_entry_type,
		"purpose": "Material Transfer",
		"company": company,
		"from_warehouse": from_warehouse,
		"to_warehouse": to_warehouse,
		"custom_sfa_uuid": str(uuid),
		"custom_sfa_canvass_session": session_doc.name,
		"items": rows,
	}
	if remarks:
		payload["remarks"] = remarks
	doc = frappe.get_doc(payload)
	doc.insert()
	doc.submit()
	return doc


def _validate_stock_warehouses(session_doc, purpose, warehouse):
	ctx = get_user_context()
	company = session_doc.company or ctx.get("company") or default_company(ctx)
	if purpose == "Load":
		validate_allowed_warehouse(warehouse, ctx, company=company, allow_vehicle=False)
		validate_vehicle_warehouse(session_doc.vehicle_warehouse, ctx, company=company)
	else:
		validate_vehicle_warehouse(session_doc.vehicle_warehouse, ctx, company=company)
		validate_allowed_warehouse(warehouse, ctx, company=company, allow_vehicle=False)


def _stock_entry_response(doc, session_doc, conflict_payload=False):
	if conflict_payload:
		return conflict(
			{
				"stock_entry": stock_entry_data(doc),
				"session": session_data(session_doc),
				"conflict": True,
				"reason": "Payload berbeda untuk uuid yang sama.",
			}
		)
	return exists({"stock_entry": stock_entry_data(doc), "session": session_data(session_doc), "conflict": False})


@frappe.whitelist()
def stock_load(uuid=None, session=None, from_warehouse=None, items=None, remarks=None):
	require_roles(STOCK_ROLES)
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	if not session or not frappe.db.exists("Canvass Session", session):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	session_doc = frappe.get_doc("Canvass Session", session)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	_assert_session_read_scope(session_doc, ctx, roles)
	parsed_items = parse_items(items)
	signature = {
		"session": session_doc.name,
		"purpose": "Load",
		"from_warehouse": from_warehouse,
		"to_warehouse": session_doc.vehicle_warehouse,
		"items": _parsed_items_signature(parsed_items),
	}
	existing = find_stock_entry_by_uuid(uuid)
	if existing:
		if existing.get("custom_sfa_canvass_session") != session_doc.name:
			frappe.throw(_("Stock Entry ini milik sesi lain."), frappe.PermissionError)
		is_conflict = signature != _stock_entry_signature(existing)
		return _stock_entry_response(existing, session_doc, conflict_payload=is_conflict)
	_validate_stock_warehouses(session_doc, "Load", from_warehouse)
	if session_doc.status != "Open":
		frappe.throw(_("Muat stok hanya untuk sesi berstatus Open."), frappe.ValidationError)
	if session_stock_entries(session_doc.name, purpose="Load"):
		frappe.throw(_("Sesi canvass ini sudah memiliki Stock Entry muat stok."), frappe.ValidationError)
	try:
		doc = _build_stock_entry(
			uuid, session_doc, "Load", from_warehouse, parsed_items, remarks=remarks
		)
	except frappe.DuplicateEntryError:
		existing = find_stock_entry_by_uuid(uuid)
		if existing:
			return _stock_entry_response(existing, session_doc)
		raise
	return success({"stock_entry": stock_entry_data(doc), "session": session_data(session_doc), "conflict": False})


@frappe.whitelist()
def stock_return(uuid=None, session=None, to_warehouse=None, items=None, remarks=None):
	require_roles(STOCK_ROLES)
	if not uuid:
		frappe.throw(_("uuid wajib diisi."), frappe.ValidationError)
	if not session or not frappe.db.exists("Canvass Session", session):
		frappe.throw(_("Canvass Session tidak ditemukan."), frappe.DoesNotExistError)
	session_doc = frappe.get_doc("Canvass Session", session)
	ctx = get_user_context()
	roles = set(frappe.get_roles())
	_assert_session_read_scope(session_doc, ctx, roles)
	parsed_items = parse_items(items)
	signature = {
		"session": session_doc.name,
		"purpose": "Return",
		"from_warehouse": session_doc.vehicle_warehouse,
		"to_warehouse": to_warehouse,
		"items": _parsed_items_signature(parsed_items),
	}
	existing = find_stock_entry_by_uuid(uuid)
	if existing:
		if existing.get("custom_sfa_canvass_session") != session_doc.name:
			frappe.throw(_("Stock Entry ini milik sesi lain."), frappe.PermissionError)
		is_conflict = signature != _stock_entry_signature(existing)
		return _stock_entry_response(existing, session_doc, conflict_payload=is_conflict)
	_validate_stock_warehouses(session_doc, "Return", to_warehouse)
	if session_doc.status != "Closed":
		frappe.throw(_("Retur stok hanya untuk sesi berstatus Closed."), frappe.ValidationError)
	if session_stock_entries(session_doc.name, purpose="Return"):
		frappe.throw(_("Sesi canvass ini sudah memiliki Stock Entry retur stok."), frappe.ValidationError)
	try:
		doc = _build_stock_entry(
			uuid, session_doc, "Return", to_warehouse, parsed_items, remarks=remarks
		)
	except frappe.DuplicateEntryError:
		existing = find_stock_entry_by_uuid(uuid)
		if existing:
			return _stock_entry_response(existing, session_doc)
		raise
	return success({"stock_entry": stock_entry_data(doc), "session": session_data(session_doc), "conflict": False})
