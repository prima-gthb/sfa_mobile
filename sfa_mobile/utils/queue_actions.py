import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from sfa_mobile.utils.dates import parse_client_datetime

ACTION_DISCARD = "Discard"
ACTION_USE_SERVER = "Use Server"
ACTION_REVIEW = "Review"
DISCARDABLE_OP_TYPES = ("sales_order", "sales_order_update")
MONEY_OP_TYPES = (
	"payment_entry_draft",
	"canvass_invoice",
	"canvass_return",
	"canvass_payment",
	"expense_claim",
)
ACTION_ALIASES = {
	"discard": ACTION_DISCARD,
	"buang": ACTION_DISCARD,
	"use server": ACTION_USE_SERVER,
	"use_server": ACTION_USE_SERVER,
	"gunakan data server": ACTION_USE_SERVER,
	"review": ACTION_REVIEW,
	"perlu review": ACTION_REVIEW,
	"need_review": ACTION_REVIEW,
}
MAX_VALUE_LENGTH = 200000
MAX_REASON_LENGTH = 500


def normalize_action_type(value):
	raw = str(value or "").strip()
	if raw in (ACTION_DISCARD, ACTION_USE_SERVER, ACTION_REVIEW):
		return raw
	return ACTION_ALIASES.get(raw.lower())


def _stringify_value(value):
	if value in (None, ""):
		return None
	if isinstance(value, str):
		text = value.strip()
		if not text:
			return None
		return text[:MAX_VALUE_LENGTH]
	return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)[:MAX_VALUE_LENGTH]


def validate_action_fields(doc):
	action_type = normalize_action_type(doc.action_type)
	if not action_type:
		frappe.throw(_("Jenis aksi antrean tidak valid."), frappe.ValidationError)
	doc.action_type = action_type
	doc.transaction_type = str(doc.transaction_type or "").strip().lower()
	doc.transaction_uuid = str(doc.transaction_uuid or "").strip()
	if not doc.transaction_type:
		frappe.throw(_("Jenis transaksi wajib diisi."), frappe.ValidationError)
	if not doc.transaction_uuid:
		frappe.throw(_("UUID transaksi wajib diisi."), frappe.ValidationError)
	if len(doc.transaction_uuid) > 140:
		frappe.throw(_("UUID transaksi terlalu panjang."), frappe.ValidationError)
	doc.reason = str(doc.reason or "").strip()[:MAX_REASON_LENGTH]
	doc.local_payload = _stringify_value(doc.local_payload)
	doc.server_value = _stringify_value(doc.server_value)
	if action_type == ACTION_DISCARD:
		if doc.transaction_type not in DISCARDABLE_OP_TYPES:
			frappe.throw(
				_("Antrean {0} tidak boleh dibuang; hanya draft order yang dapat dibuang.").format(
					doc.transaction_type
				),
				frappe.ValidationError,
			)
		if not doc.reason:
			frappe.throw(_("Alasan pembuangan wajib diisi."), frappe.ValidationError)
	if (
		action_type == ACTION_USE_SERVER
		and doc.transaction_type in MONEY_OP_TYPES
		and (not doc.local_payload or doc.local_payload in ("{}", "null", "[]"))
	):
		frappe.throw(
			_("Gunakan Data Server untuk transaksi uang wajib menyimpan salinan data lokal."),
			frappe.ValidationError,
		)


def find_action_log(action_uuid):
	if not action_uuid:
		return None
	name = frappe.db.get_value(
		"Queue Action Log", {"action_uuid": str(action_uuid)}, "name"
	)
	return frappe.get_doc("Queue Action Log", name) if name else None


def action_data(doc):
	return {
		"name": doc.name,
		"action_uuid": doc.action_uuid,
		"action_type": doc.action_type,
		"transaction_type": doc.transaction_type,
		"transaction_uuid": doc.transaction_uuid,
		"server_reference": doc.server_reference,
		"user": doc.user,
		"acted_at": doc.acted_at,
		"received_at": doc.received_at,
		"reason": doc.reason,
		"local_payload": doc.local_payload,
		"server_value": doc.server_value,
		"device_id": doc.device_id,
		"app_version": doc.app_version,
		"decision": doc.get("decision"),
		"decision_reference": doc.get("decision_reference"),
		"decision_reason": doc.get("decision_reason"),
		"decided_by": doc.get("decided_by"),
		"decided_at": doc.get("decided_at"),
	}


def review_decisions_for_user(user, limit=200):
	if not user:
		return []
	rows = frappe.get_all(
		"Queue Action Log",
		filters={
			"user": user,
			"action_type": ACTION_REVIEW,
			"decision": ["is", "set"],
		},
		fields=[
			"name",
			"action_uuid",
			"transaction_type",
			"transaction_uuid",
			"decision",
			"decision_reference",
			"decision_reason",
			"decided_by",
			"decided_at",
			"reason",
		],
		order_by="decided_at desc, modified desc",
		limit=limit,
	)
	return [
		{
			"name": row.name,
			"action_uuid": row.action_uuid,
			"transaction_type": row.transaction_type,
			"transaction_uuid": row.transaction_uuid,
			"decision": row.decision,
			"decision_reference": row.decision_reference,
			"decision_reason": row.decision_reason,
			"decided_by": row.decided_by,
			"decided_at": str(row.decided_at) if row.decided_at else None,
			"reason": row.reason,
		}
		for row in rows
	]


def _validate_payload(payload):
	if not isinstance(payload, dict):
		frappe.throw(_("Payload aksi antrean tidak valid."), frappe.ValidationError)
	action_uuid = str(payload.get("action_uuid") or payload.get("uuid") or "").strip()
	if not action_uuid:
		frappe.throw(_("action_uuid wajib diisi."), frappe.ValidationError)
	action_type = normalize_action_type(payload.get("action") or payload.get("action_type"))
	if not action_type:
		frappe.throw(_("Jenis aksi antrean tidak valid."), frappe.ValidationError)
	return action_uuid, action_type


def record_action(payload):
	action_uuid, action_type = _validate_payload(payload)
	existing = find_action_log(action_uuid)
	if existing:
		if existing.user != frappe.session.user and frappe.session.user != "Administrator":
			frappe.throw(_("Aksi antrean ini milik pengguna lain."), frappe.PermissionError)
		return existing, False
	doc = frappe.get_doc(
		{
			"doctype": "Queue Action Log",
			"action_uuid": action_uuid,
			"action_type": action_type,
			"transaction_type": payload.get("op_type") or payload.get("transaction_type"),
			"transaction_uuid": payload.get("op_uuid") or payload.get("transaction_uuid"),
			"server_reference": payload.get("server_reference"),
			"user": frappe.session.user,
			"acted_at": parse_client_datetime(payload.get("acted_at")) or now_datetime(),
			"reason": payload.get("reason"),
			"local_payload": payload.get("local_value", payload.get("local_payload")),
			"server_value": payload.get("server_value", payload.get("server_payload")),
			"device_id": payload.get("device_id"),
			"app_version": payload.get("app_version"),
		}
	)
	try:
		doc.insert()
	except frappe.DuplicateEntryError:
		existing = find_action_log(action_uuid)
		if existing:
			return existing, False
		raise
	return doc, True
