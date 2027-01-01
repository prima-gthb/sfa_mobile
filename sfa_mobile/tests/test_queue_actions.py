import json
import uuid

import frappe
from frappe.utils import now_datetime

from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields


class TestQueueActionLog(SFATestCase):
	def _op(self, action_uuid, payload, user=None):
		return {
			"op_uuid": action_uuid,
			"type": "queue_action",
			**sync_owner_fields(user or frappe.session.user),
			"payload": payload,
		}

	def _payload(self, action_uuid, action, op_type, **overrides):
		payload = {
			"action_uuid": action_uuid,
			"action": action,
			"op_type": op_type,
			"op_uuid": overrides.pop("op_uuid", "txn-1"),
			"reason": "Alasan uji",
			"acted_at": now_datetime().isoformat(),
			"local_value": {"uuid": "txn-1", "customer": self.customer_a1, "amount": 50000},
			"device_id": "dev-test",
			"app_version": "1.0.0",
		}
		payload.update(overrides)
		return payload

	def test_discard_draft_order_logs_action_and_is_idempotent(self):
		frappe.set_user(self.user_sales1)
		action_uuid = str(uuid.uuid4())
		operation = self._op(
			action_uuid,
			self._payload(
				action_uuid,
				"discard",
				"sales_order",
				op_uuid="order-draft-1",
				reason="Salah pilih outlet",
			),
		)
		result = sync_api.push(operations=[operation])["data"]
		row = result["results"][0]
		self.assertEqual(row["status"], "success")
		action = row["data"]["queue_action"]
		self.assertEqual(action["action_type"], "Discard")
		self.assertEqual(action["transaction_type"], "sales_order")
		self.assertEqual(action["transaction_uuid"], "order-draft-1")
		self.assertEqual(action["user"], self.user_sales1)
		self.assertEqual(action["reason"], "Salah pilih outlet")
		self.assertEqual(action["device_id"], "dev-test")
		self.assertEqual(action["app_version"], "1.0.0")
		self.assertIsNotNone(action["acted_at"])
		self.assertIsNotNone(action["received_at"])
		self.assertIn("txn-1", action["local_payload"])
		self.assertIn(self.customer_a1, action["local_payload"])
		self.assertEqual(action["local_payload"], json.dumps(json.loads(action["local_payload"]), ensure_ascii=False, sort_keys=True))
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": action_uuid}), 1
		)

		replay = sync_api.push(operations=[operation])["data"]
		self.assertEqual(replay["results"][0]["status"], "exists")
		self.assertEqual(
			replay["results"][0]["data"]["queue_action"]["name"], action["name"]
		)
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": action_uuid}), 1
		)

	def test_discard_protected_transactions_rejected(self):
		frappe.set_user(self.user_sales1)
		protected = (
			"payment_entry_draft",
			"canvass_invoice",
			"canvass_return",
			"canvass_payment",
			"attendance_checkin",
			"attendance_checkout",
			"visit_checkin",
			"visit_checkout",
		)
		for op_type in protected:
			action_uuid = str(uuid.uuid4())
			operation = self._op(
				action_uuid,
				self._payload(action_uuid, "discard", op_type),
			)
			result = sync_api.push(operations=[operation])["data"]
			row = result["results"][0]
			self.assertEqual(row["status"], "failed", op_type)
			self.assertIn("tidak boleh dibuang", row["message"] or "")
			self.assertEqual(
				frappe.db.count("Queue Action Log", {"action_uuid": action_uuid}), 0
			)

	def test_discard_requires_reason(self):
		frappe.set_user(self.user_sales1)
		action_uuid = str(uuid.uuid4())
		operation = self._op(
			action_uuid,
			self._payload(action_uuid, "discard", "sales_order", reason="   "),
		)
		result = sync_api.push(operations=[operation])["data"]
		row = result["results"][0]
		self.assertEqual(row["status"], "failed")
		self.assertIn("Alasan pembuangan wajib diisi", row["message"] or "")
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": action_uuid}), 0
		)

	def test_use_server_money_requires_local_copy_and_logs(self):
		frappe.set_user(self.user_sales1)
		missing_uuid = str(uuid.uuid4())
		missing = self._op(
			missing_uuid,
			self._payload(
				missing_uuid,
				"use_server",
				"payment_entry_draft",
				local_value=None,
			),
		)
		missing_res = sync_api.push(operations=[missing])["data"]["results"][0]
		self.assertEqual(missing_res["status"], "failed")
		self.assertIn("wajib menyimpan salinan data lokal", missing_res["message"] or "")
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": missing_uuid}), 0
		)

		empty_uuid = str(uuid.uuid4())
		empty = self._op(
			empty_uuid,
			self._payload(
				empty_uuid,
				"use_server",
				"canvass_invoice",
				local_value={},
			),
		)
		empty_res = sync_api.push(operations=[empty])["data"]["results"][0]
		self.assertEqual(empty_res["status"], "failed")
		self.assertIn("wajib menyimpan salinan data lokal", empty_res["message"] or "")
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": empty_uuid}), 0
		)

		action_uuid = str(uuid.uuid4())
		operation = self._op(
			action_uuid,
			self._payload(
				action_uuid,
				"use_server",
				"payment_entry_draft",
				op_uuid="pay-local-1",
				user=self.user_sales2,
				reason="Server sudah dikonfirmasi",
				server_reference="ACC-PAY-0001",
				server_value={"payment": {"name": "ACC-PAY-0001", "received_amount": 50000}},
				local_value={
					"uuid": "pay-local-1",
					"customer": self.customer_a1,
					"amount": 50000,
				},
			),
		)
		result = sync_api.push(operations=[operation])["data"]["results"][0]
		self.assertEqual(result["status"], "success")
		action = result["data"]["queue_action"]
		self.assertEqual(action["action_type"], "Use Server")
		self.assertEqual(action["transaction_type"], "payment_entry_draft")
		self.assertEqual(action["transaction_uuid"], "pay-local-1")
		self.assertEqual(action["user"], self.user_sales1)
		self.assertEqual(action["server_reference"], "ACC-PAY-0001")
		self.assertEqual(action["reason"], "Server sudah dikonfirmasi")
		self.assertIn("50000", action["local_payload"])
		self.assertIn("ACC-PAY-0001", action["server_value"])
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"action_uuid": action_uuid}), 1
		)

		canvass_uuid = str(uuid.uuid4())
		canvass_op = self._op(
			canvass_uuid,
			self._payload(
				canvass_uuid,
				"use_server",
				"canvass_invoice",
				op_uuid="inv-local-1",
				local_value={"uuid": "inv-local-1", "items": [{"item_code": "A1", "qty": 2}]},
			),
		)
		canvass_res = sync_api.push(operations=[canvass_op])["data"]["results"][0]
		self.assertEqual(canvass_res["status"], "success")
		self.assertIn(
			"inv-local-1", canvass_res["data"]["queue_action"]["local_payload"]
		)

	def test_queue_action_owner_scope_and_validation_from_rest(self):
		frappe.set_user(self.user_sales1)
		action_uuid = str(uuid.uuid4())
		operation = self._op(
			action_uuid,
			self._payload(action_uuid, "discard", "sales_order"),
		)
		missing_owner = {
			"op_uuid": action_uuid,
			"type": "queue_action",
			"payload": operation["payload"],
		}
		res = sync_api.push(operations=[missing_owner])["data"]["results"][0]
		self.assertEqual(res["status"], "failed")
		self.assertIn("owner_user", res["message"] or "")

		foreign = {**operation, "owner_user": self.user_sales2}
		res = sync_api.push(operations=[foreign])["data"]["results"][0]
		self.assertEqual(res["status"], "failed")
		self.assertIn("pengguna lain", res["message"] or "")

		created = sync_api.push(operations=[operation])["data"]["results"][0]
		self.assertEqual(created["status"], "success")
		frappe.set_user(self.user_sales2)
		steal = self._op(
			action_uuid,
			self._payload(action_uuid, "discard", "sales_order"),
			user=self.user_sales2,
		)
		steal_res = sync_api.push(operations=[steal])["data"]["results"][0]
		self.assertEqual(steal_res["status"], "failed")
		self.assertIn("milik pengguna lain", steal_res["message"] or "")

		frappe.set_user("Administrator")
		bad = frappe.get_doc(
			{
				"doctype": "Queue Action Log",
				"action_uuid": str(uuid.uuid4()),
				"action_type": "Discard",
				"transaction_type": "payment_entry_draft",
				"transaction_uuid": "pay-1",
				"reason": "coba buang",
				"acted_at": now_datetime(),
			}
		)
		with self.assertRaises(frappe.ValidationError):
			bad.insert()
		no_copy = frappe.get_doc(
			{
				"doctype": "Queue Action Log",
				"action_uuid": str(uuid.uuid4()),
				"action_type": "Use Server",
				"transaction_type": "canvass_invoice",
				"transaction_uuid": "inv-1",
				"reason": "server",
				"acted_at": now_datetime(),
			}
		)
		with self.assertRaises(frappe.ValidationError):
			no_copy.insert()
