import frappe
from frappe import _
from frappe.utils import cint, flt

from sfa_mobile.utils.order_guard import compute_order_risk

PAYMENT_TYPES = ("Cash", "Credit")
PAYMENT_TYPE_ALIASES = {
	"cash": "Cash",
	"tunai": "Cash",
	"credit": "Credit",
	"kredit": "Credit",
}


class CanvassCreditError(frappe.ValidationError):
	error_code = "canvass_credit_blocked"


def normalize_payment_type(value):
	raw = str(value or "").strip().lower()
	if not raw:
		return "Credit"
	normalized = PAYMENT_TYPE_ALIASES.get(raw)
	if not normalized:
		frappe.throw(
			_("payment_type canvass harus Cash atau Credit."), frappe.ValidationError
		)
	return normalized


def _credit_block_message(doc, risk):
	credit = risk["credit"]
	if credit.get("exceeded"):
		return _(
			"Limit piutang canvass {0} terlampaui: limit {1}, proyeksi piutang {2}."
		).format(doc.customer, credit.get("credit_limit"), credit.get("projected_outstanding"))
	return _("Customer {0} memiliki {1} invoice overdue dengan total {2}.").format(
		doc.customer, credit.get("overdue_count"), credit.get("overdue_amount")
	)


def _set_risk_fields(doc, risk):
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


def apply_canvass_credit_guard(doc, method=None):
	if not doc.get("custom_sfa_canvass_session") or cint(doc.get("is_return")):
		return None
	if not doc.meta.has_field("custom_sfa_canvass_payment_type"):
		return None
	if doc.flags.get("ignore_sfa_canvass_credit_guard"):
		return None
	if doc.get("docstatus") not in (0, None):
		return None
	payment_type = normalize_payment_type(
		doc.get("custom_sfa_canvass_payment_type") or "Credit"
	)
	doc.set("custom_sfa_canvass_payment_type", payment_type)
	settings = frappe.get_single("SFA Settings")
	risk = compute_order_risk(doc, settings=settings)
	if risk["blocked"] or risk["credit"].get("exceeded"):
		frappe.throw(_credit_block_message(doc, risk), CanvassCreditError)
	_set_risk_fields(doc, risk)
	return risk


def _cash_allocations(invoice_names):
	names = sorted({name for name in invoice_names if name})
	if not names:
		return {}
	placeholders = ", ".join(["%s"] * len(names))
	rows = frappe.db.sql(
		f"""
		SELECT pr.reference_name, pr.allocated_amount, pe.mode_of_payment, mop.type AS mode_type
		FROM `tabPayment Entry Reference` pr
		INNER JOIN `tabPayment Entry` pe ON pe.name = pr.parent
		LEFT JOIN `tabMode of Payment` mop ON mop.name = pe.mode_of_payment
		WHERE pr.parenttype = 'Payment Entry'
		  AND pr.reference_doctype = 'Sales Invoice'
		  AND pr.reference_name IN ({placeholders})
		  AND pe.docstatus = 1
		  AND pe.payment_type = 'Receive'
		  AND pe.party_type = 'Customer'
		""",
		tuple(names),
		as_dict=True,
	)
	allocated = {}
	for row in rows:
		mode_type = (row.get("mode_type") or "").strip().lower()
		mode_name = (row.get("mode_of_payment") or "").strip().lower()
		if mode_type == "cash" or mode_name == "cash":
			allocated[row.get("reference_name")] = allocated.get(
				row.get("reference_name"), 0.0
			) + flt(row.get("allocated_amount"))
	return allocated


def unsettled_cash_canvass_invoices(session_name):
	rows = frappe.get_all(
		"Sales Invoice",
		filters={
			"custom_sfa_canvass_session": session_name,
			"docstatus": 1,
			"is_return": 0,
			"custom_sfa_canvass_payment_type": "Cash",
		},
		fields=["name", "base_grand_total", "grand_total", "outstanding_amount"],
		limit=500,
	)
	if not rows:
		return []
	allocated = _cash_allocations([row.name for row in rows])
	unsettled = []
	for row in rows:
		total = flt(row.base_grand_total or row.grand_total)
		outstanding = flt(row.outstanding_amount)
		cash_total = flt(allocated.get(row.name))
		if outstanding > 0.005 or cash_total + 0.005 < total:
			unsettled.append(
				{
					"name": row.name,
					"grand_total": round(total, 2),
					"outstanding_amount": round(outstanding, 2),
					"cash_allocated": round(cash_total, 2),
				}
			)
	return unsettled


def ensure_cash_canvass_settled(session_name):
	unsettled = unsettled_cash_canvass_invoices(session_name)
	if not unsettled:
		return
	labels = ", ".join(row["name"] for row in unsettled[:5])
	frappe.throw(
		_(
			"Invoice canvass tunai belum lunas dengan Payment Entry tunai submitted: {0}."
		).format(labels),
		frappe.ValidationError,
	)
