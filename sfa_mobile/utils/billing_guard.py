import frappe
from frappe import _
from frappe.model.naming import getseries
from frappe.utils import cint, nowdate

from sfa_mobile.utils.field_guard import normalize_file_url, validate_photo
from sfa_mobile.utils.sales_cash import is_cash_mode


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


def requires_transfer_proof(mode_of_payment):
	return bool(mode_of_payment) and not is_cash_mode(mode_of_payment)


def validate_payment_transfer_proof_input(
	file_url, mode_of_payment, user=None, required_label="Foto bukti transfer"
):
	if not requires_transfer_proof(mode_of_payment):
		return None
	return validate_photo(
		file_url, user=user, label=required_label, required=True
	)


def attach_transfer_proof(payment_name, file_url):
	normalized = normalize_file_url(file_url)
	if not normalized:
		return None
	file_name = frappe.db.get_value("File", {"file_url": normalized}, "name")
	if not file_name:
		frappe.throw(
			_("Foto bukti transfer tidak ditemukan sebagai File di server."),
			frappe.ValidationError,
		)
	file_doc = frappe.get_doc("File", file_name)
	if file_doc.attached_to_doctype and (
		file_doc.attached_to_doctype != "Payment Entry"
		or file_doc.attached_to_name != payment_name
	):
		frappe.throw(
			_("Foto bukti transfer sudah dilampirkan ke dokumen lain."),
			frappe.ValidationError,
		)
	file_doc.attached_to_doctype = "Payment Entry"
	file_doc.attached_to_name = payment_name
	file_doc.is_private = 1
	file_doc.save(ignore_permissions=True)
	return normalize_file_url(file_doc.file_url)


def _transfer_proof_file_row(file_url):
	return frappe.db.get_value(
		"File",
		{"file_url": normalize_file_url(file_url)},
		["name", "is_private", "attached_to_doctype", "attached_to_name"],
		as_dict=True,
	)


def validate_payment_entry_transfer_proof(doc, require_attachment=False, validate_new_file=False):
	if not doc.get("custom_sfa_uuid"):
		return
	if not requires_transfer_proof(doc.get("mode_of_payment")):
		return
	proof = doc.get("custom_sfa_transfer_proof")
	if not proof and require_attachment:
		attachment = frappe.db.get_value(
			"File",
			{
				"attached_to_doctype": "Payment Entry",
				"attached_to_name": doc.name,
				"is_private": 1,
			},
			"file_url",
		)
		if attachment:
			doc.custom_sfa_transfer_proof = attachment
			proof = attachment
	if not proof:
		frappe.throw(
			_("Payment Entry non-tunai dari SFA Mobile wajib memiliki foto bukti transfer."),
			frappe.ValidationError,
		)
	if validate_new_file:
		proof = validate_photo(
			proof,
			user=frappe.session.user,
			label="Foto bukti transfer",
			required=True,
		)
	normalized = normalize_file_url(proof)
	row = _transfer_proof_file_row(normalized)
	if not row:
		frappe.throw(
			_("Foto bukti transfer tidak ditemukan sebagai File di server."),
			frappe.ValidationError,
		)
	if not cint(row.is_private):
		frappe.throw(
			_("Foto bukti transfer harus berupa File privat."),
			frappe.ValidationError,
		)
	if row.attached_to_doctype and (
		row.attached_to_doctype != "Payment Entry"
		or row.attached_to_name != doc.name
	):
		frappe.throw(
			_("Foto bukti transfer sudah dilampirkan ke dokumen lain."),
			frappe.ValidationError,
		)
	if require_attachment and (
		row.attached_to_doctype != "Payment Entry"
		or row.attached_to_name != doc.name
	):
		frappe.throw(
			_("Foto bukti transfer harus dilampirkan pada Payment Entry ini."),
			frappe.ValidationError,
		)
	return normalized
