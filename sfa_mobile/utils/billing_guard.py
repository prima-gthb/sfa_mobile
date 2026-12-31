import frappe
from frappe import _
from frappe.model.naming import getseries
from frappe.utils import nowdate


def receipt_series_key(doc):
	prefix = "SFA-RFND" if doc.get("payment_type") == "Pay" else "SFA-RCPT"
	date_part = str(nowdate()).replace("-", "")
	return f"{prefix}-{date_part}"


def ensure_receipt_number(doc):
	"""Nomor bukti cetak selalu dibuat server; nomor dari klien tidak dipercaya."""
	if not doc.get("custom_sfa_uuid"):
		return doc.get("custom_sfa_receipt_no")
	field_exists = doc.meta.has_field("custom_sfa_receipt_no")
	if not field_exists:
		return None
	if doc.is_new():
		key = receipt_series_key(doc)
		sequence = getseries(key, 6)
		doc.set("custom_sfa_receipt_no", f"{key}-{sequence}")
		return doc.get("custom_sfa_receipt_no")
	stored = frappe.db.get_value("Payment Entry", doc.name, "custom_sfa_receipt_no")
	if stored:
		if doc.get("custom_sfa_receipt_no") != stored:
			doc.set("custom_sfa_receipt_no", stored)
		return stored
	key = receipt_series_key(doc)
	sequence = getseries(key, 6)
	doc.set("custom_sfa_receipt_no", f"{key}-{sequence}")
	return doc.get("custom_sfa_receipt_no")


def normalize_receipt_payload_for_print(payment):
	return {
		"name": payment.get("name"),
		"receipt_no": payment.get("custom_sfa_receipt_no"),
		"customer": payment.get("party") or payment.get("customer"),
		"customer_name": payment.get("party_name"),
		"amount": payment.get("received_amount") or payment.get("paid_amount"),
		"mode_of_payment": payment.get("mode_of_payment"),
		"reference_no": payment.get("reference_no"),
		"posting_date": payment.get("posting_date"),
	}
