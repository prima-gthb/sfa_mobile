import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, now_datetime

from sfa_mobile.utils.catalog import get_credit_status
from sfa_mobile.utils.context import existing_fields

ORDER_GUARD_FIELDS = [
	"custom_sfa_credit_flag",
	"custom_sfa_split_invoice_flag",
	"custom_sfa_split_invoice_total",
	"custom_sfa_split_invoice_count",
	"custom_sfa_requires_escalation",
	"custom_sfa_escalation_reason",
]


def _settings():
	return frappe.get_single("SFA Settings")


def _order_total(doc):
	return flt(doc.get("base_grand_total") or doc.get("grand_total") or 0)


def _recent_other_orders(doc, window_hours):
	fields = existing_fields(
		"Sales Order",
		[
			"name",
			"docstatus",
			"status",
			"workflow_state",
			"grand_total",
			"base_grand_total",
			"creation",
		],
	)
	start = add_to_date(now_datetime(), hours=-max(cint(window_hours) or 24, 1))
	filters = {
		"customer": doc.customer,
		"company": doc.company,
		"docstatus": ["in", [0, 1]],
		"creation": [">=", start],
	}
	if doc.get("name"):
		filters["name"] = ["!=", doc.name]
	rows = frappe.get_all(
		"Sales Order",
		filters=filters,
		fields=fields,
		order_by="creation desc",
		limit=100,
	)
	result = []
	for row in rows:
		if row.get("status") in ("Closed", "Cancelled"):
			continue
		if row.get("workflow_state") == "Ditolak":
			continue
		result.append(row)
	return result


def _recent_other_invoices(doc, window_hours, settings=None):
	fields = existing_fields(
		"Sales Invoice",
		[
			"name",
			"docstatus",
			"status",
			"workflow_state",
			"grand_total",
			"base_grand_total",
			"outstanding_amount",
			"is_return",
			"creation",
		],
	)
	start = add_to_date(now_datetime(), hours=-max(cint(window_hours) or 24, 1))
	filters = {
		"customer": doc.customer,
		"company": doc.company,
		"docstatus": ["in", [0, 1]],
		"is_return": 0,
		"creation": [">=", start],
	}
	if doc.doctype == "Sales Invoice" and doc.get("name"):
		filters["name"] = ["!=", doc.name]
	rows = frappe.get_all(
		"Sales Invoice",
		filters=filters,
		fields=fields,
		order_by="creation desc",
		limit=100,
	)
	exempt_paid_cash = bool(
		cint((settings or {}).get("canvass_cash_exempt_from_credit"))
	)
	result = []
	for row in rows:
		if row.get("workflow_state") == "Ditolak":
			continue
		if exempt_paid_cash and _invoice_settled_in_cash(row):
			continue
		result.append(row)
	return result


def _invoice_settled_in_cash(row):
	total = flt(row.get("base_grand_total") or row.get("grand_total"))
	if total <= 0 or flt(row.get("outstanding_amount")) > 0.005:
		return False
	rows = frappe.db.sql(
		"""
		SELECT pr.allocated_amount, pe.mode_of_payment, mop.type AS mode_type
		FROM `tabPayment Entry Reference` pr
		INNER JOIN `tabPayment Entry` pe ON pe.name = pr.parent
		LEFT JOIN `tabMode of Payment` mop ON mop.name = pe.mode_of_payment
		WHERE pr.parenttype = 'Payment Entry'
		  AND pr.reference_doctype = 'Sales Invoice'
		  AND pr.reference_name = %s
		  AND pe.docstatus = 1
		  AND pe.payment_type = 'Receive'
		  AND pe.party_type = 'Customer'
		""",
		(row.get("name"),),
		as_dict=True,
	)
	cash_total = 0.0
	for entry in rows:
		mode_type = (entry.get("mode_type") or "").strip().lower()
		mode_name = (entry.get("mode_of_payment") or "").strip().lower()
		if mode_type == "cash" or mode_name == "cash":
			cash_total += flt(entry.get("allocated_amount"))
	return cash_total + 0.005 >= total


def _linked_invoice_names(orders, invoices):
	order_names = [row.get("name") for row in orders if row.get("name")]
	invoice_names = [row.get("name") for row in invoices if row.get("name")]
	if not order_names or not invoice_names:
		return set()
	rows = frappe.get_all(
		"Sales Invoice Item",
		filters={
			"parent": ["in", invoice_names],
			"parenttype": "Sales Invoice",
			"sales_order": ["in", order_names],
		},
		pluck="parent",
		limit=1000,
	)
	return set(rows)


def evaluate_split_invoice(doc, credit_limit=0, settings=None):
	settings = settings or _settings()
	window_hours = cint(settings.get("split_invoice_window_hours")) or 24
	threshold = flt(settings.get("split_invoice_threshold_amount"))
	if threshold <= 0:
		threshold = flt(credit_limit)
	current_total = _order_total(doc)
	others = _recent_other_orders(doc, window_hours)
	other_invoices = _recent_other_invoices(doc, window_hours, settings=settings)
	linked = _linked_invoice_names(others, other_invoices)
	if linked:
		other_invoices = [
			row for row in other_invoices if row.get("name") not in linked
		]
	other_total = 0.0
	pending_total = 0.0
	for row in others + other_invoices:
		total = flt(row.get("base_grand_total") or row.get("grand_total"))
		other_total += total
		if cint(row.get("docstatus")) == 0:
			pending_total += total
	combined = round(other_total + current_total, 2)
	count = len(others) + len(other_invoices) + 1
	flagged = count > 1 and (threshold <= 0 or combined > threshold + 0.01)
	return {
		"flag": flagged,
		"count": count,
		"combined_total": combined,
		"threshold": threshold,
		"window_hours": window_hours,
		"pending_total": round(pending_total, 2),
		"other_orders": [row.get("name") for row in others if row.get("name")],
		"other_invoices": [
			row.get("name") for row in other_invoices if row.get("name")
		],
	}


def compute_order_risk(doc, settings=None):
	settings = settings or _settings()
	current_total = _order_total(doc)
	credit_limit = flt(
		frappe.db.get_value(
			"Customer Credit Limit",
			{"parent": doc.customer, "company": doc.company},
			"credit_limit",
		)
	)
	split = evaluate_split_invoice(doc, credit_limit=credit_limit, settings=settings)
	extra_amount = current_total
	if cint(doc.get("docstatus") or 0) == 0:
		extra_amount += flt(split.get("pending_total"))
	credit = get_credit_status(doc.customer, doc.company, extra_amount=extra_amount)
	reasons = []
	if credit.get("exceeded"):
		reasons.append("credit_limit_exceeded")
	if credit.get("overdue"):
		reasons.append("overdue_invoice")
	if split.get("flag"):
		reasons.append("split_invoice")
	credit_action = (settings.get("credit_limit_action") or "Warn").lower()
	overdue_action = (settings.get("overdue_invoice_action") or "Warn").lower()
	blocked_reasons = []
	if credit.get("exceeded") and credit_action == "block":
		blocked_reasons.append("credit_limit_exceeded")
	if credit.get("overdue") and overdue_action == "block":
		blocked_reasons.append("overdue_invoice")
	requires_escalation = bool(
		credit.get("exceeded") or credit.get("overdue") or split.get("flag")
	)
	return {
		"credit": credit,
		"split": split,
		"reasons": reasons,
		"requires_escalation": requires_escalation,
		"blocked": bool(blocked_reasons),
		"blocked_reasons": blocked_reasons,
		"credit_flag": bool(credit.get("exceeded") or credit.get("overdue")),
		"split_flag": bool(split.get("flag")),
	}


def _block_message(doc, risk):
	credit = risk["credit"]
	if "credit_limit_exceeded" in risk["blocked_reasons"]:
		return _(
			"Limit piutang {0} terlampaui: limit {1}, proyeksi piutang {2}."
		).format(doc.customer, credit.get("credit_limit"), credit.get("projected_outstanding"))
	return _("Customer {0} memiliki {1} invoice overdue dengan total {2}.").format(
		doc.customer, credit.get("overdue_count"), credit.get("overdue_amount")
	)


def throw_if_order_blocked(doc, risk):
	if risk and risk.get("blocked"):
		frappe.throw(_block_message(doc, risk), frappe.ValidationError)


def apply_order_guard(doc, method=None, enforce_block=True):
	if doc.flags.get("ignore_sfa_order_guard"):
		return None
	if doc.get("docstatus") not in (0, None):
		return None
	if not doc.meta.has_field("custom_sfa_requires_escalation"):
		return None
	risk = compute_order_risk(doc)
	if enforce_block:
		throw_if_order_blocked(doc, risk)
	split = risk["split"]
	doc.set("custom_sfa_credit_flag", 1 if risk["credit_flag"] else 0)
	doc.set("custom_sfa_split_invoice_flag", 1 if risk["split_flag"] else 0)
	doc.set(
		"custom_sfa_split_invoice_total",
		flt(split.get("combined_total")) if risk["split_flag"] else 0,
	)
	doc.set(
		"custom_sfa_split_invoice_count",
		cint(split.get("count")) if risk["split_flag"] else 0,
	)
	doc.set(
		"custom_sfa_requires_escalation",
		1 if risk["requires_escalation"] else 0,
	)
	doc.set("custom_sfa_escalation_reason", ", ".join(risk["reasons"]))
	return risk


def refresh_order_risk(doc, enforce_block=True):
	doc.flags.ignore_sfa_order_guard = True
	try:
		risk = compute_order_risk(doc)
		if enforce_block and risk["blocked"]:
			frappe.throw(_block_message(doc, risk), frappe.ValidationError)
		split = risk["split"]
		doc.set("custom_sfa_credit_flag", 1 if risk["credit_flag"] else 0)
		doc.set("custom_sfa_split_invoice_flag", 1 if risk["split_flag"] else 0)
		doc.set(
			"custom_sfa_split_invoice_total",
			flt(split.get("combined_total")) if risk["split_flag"] else 0,
		)
		doc.set(
			"custom_sfa_split_invoice_count",
			cint(split.get("count")) if risk["split_flag"] else 0,
		)
		doc.set(
			"custom_sfa_requires_escalation",
			1 if risk["requires_escalation"] else 0,
		)
		doc.set("custom_sfa_escalation_reason", ", ".join(risk["reasons"]))
		doc.save(ignore_permissions=True)
		return risk
	finally:
		doc.flags.ignore_sfa_order_guard = False
