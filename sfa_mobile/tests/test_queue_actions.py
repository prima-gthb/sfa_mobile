import json
import uuid
from contextlib import contextmanager

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.queue_actions import review_log_for_transaction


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
	def _create_review_log(self, transaction_uuid, op_type="payment_entry_draft", payload=None):
		frappe.set_user(self.user_sales1)
		doc = frappe.get_doc(
			{
				"doctype": "Queue Action Log",
				"action_uuid": str(uuid.uuid4()),
				"action_type": "Review",
				"transaction_type": op_type,
				"transaction_uuid": transaction_uuid,
				"user": self.user_sales1,
				"acted_at": now_datetime(),
				"reason": "Sesi canvass sudah ditutup.",
				"local_payload": json.dumps(
					payload
					or {
						"uuid": transaction_uuid,
						"session": "CS-CLOSED",
						"customer": self.customer_a1,
						"amount": 10000,
					}
				),
			}
		)
		doc.insert()
		return doc

	def test_decision_requires_manager_or_accounts_and_creator_cannot_decide(self):
		log = self._create_review_log("pay-decision-1")
		frappe.set_user(self.user_sales1)
		doc = frappe.get_doc("Queue Action Log", log.name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-1"
		doc.decision_reason = "Sesi sudah ditutup"
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.get_value("Queue Action Log", log.name, "decision")
		)

		user_doc = frappe.get_doc("User", self.user_sales1)
		user_doc.add_roles("Accounts User")
		try:
			frappe.set_user(self.user_sales1)
			doc = frappe.get_doc("Queue Action Log", log.name)
			doc.decision = "Ditolak"
			doc.decision_reference = "REF-1"
			doc.decision_reason = "Sesi sudah ditutup"
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		finally:
			frappe.set_user("Administrator")
			user_doc.reload()
			user_doc.remove_roles("Accounts User")

		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", log.name)
		doc.decision = "Ditolak"
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc = frappe.get_doc("Queue Action Log", log.name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-1"
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc = frappe.get_doc("Queue Action Log", log.name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-1"
		doc.decision_reason = "Sesi sudah ditutup"
		doc.save()
		doc.reload()
		self.assertEqual(doc.decision, "Ditolak")
		self.assertEqual(doc.decided_by, self.user_manager_a)
		self.assertIsNotNone(doc.decided_at)
		doc.decision_reason = "Diubah setelah final"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_accounts_user_can_decide_and_self_transaction_blocked(self):
		log = self._create_review_log("pay-decision-2")
		frappe.set_user("Administrator")
		user_accounts = self._make_user("accounts_qa", ["Accounts User"])
		frappe.set_user(user_accounts)
		doc = frappe.get_doc("Queue Action Log", log.name)
		doc.decision = "Sudah Dicatat"
		doc.decision_reference = "ACC-PAY-0001"
		doc.decision_reason = "Sudah dicatat manual"
		doc.save()
		doc.reload()
		self.assertEqual(doc.decision, "Sudah Dicatat")
		self.assertEqual(doc.decided_by, user_accounts)

		self_log = self._create_review_log("pay-decision-self")
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Queue Action Log",
			self_log.name,
			{"user": self.user_manager_a, "owner": self.user_manager_a},
			update_modified=False,
		)
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", self_log.name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-SELF"
		doc.decision_reason = "Coba putuskan sendiri"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	def test_decision_rejects_closed_or_concurrently_decided_log(self):
		log = self._create_review_log("pay-race-1")
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", log.name)
		closed_at = now_datetime()
		frappe.db.set_value(
			"Queue Action Log",
			log.name,
			{"review_closed": 1, "review_closed_at": closed_at},
			update_modified=False,
		)
		doc.review_closed = 1
		doc.review_closed_at = closed_at
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-RACE"
		doc.decision_reason = "Sudah ditutup push"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

		log2 = self._create_review_log("pay-race-2")
		frappe.set_user(self.user_manager_a)
		doc2 = frappe.get_doc("Queue Action Log", log2.name)
		frappe.db.set_value(
			"Queue Action Log",
			log2.name,
			{
				"decision": "Ditolak",
				"decision_reference": "REF-A",
				"decision_reason": "Keputusan lain",
				"decided_by": self.user_manager_a,
				"decided_at": now_datetime(),
			},
			update_modified=False,
		)
		doc2.decision = "Sudah Dicatat"
		doc2.decision_reference = "REF-B"
		doc2.decision_reason = "Keputusan bersamaan"
		with self.assertRaises(frappe.ValidationError):
			doc2.save()

	def test_online_endpoint_blocks_decided_attendance_uuid(self):
		frappe.set_user(self.user_sales1)
		transaction_uuid = str(uuid.uuid4())
		doc = frappe.get_doc(
			{
				"doctype": "Queue Action Log",
				"action_uuid": str(uuid.uuid4()),
				"action_type": "Review",
				"transaction_type": "attendance_checkin",
				"transaction_uuid": transaction_uuid,
				"user": self.user_sales1,
				"acted_at": now_datetime(),
				"reason": "Ditolak server",
				"local_payload": json.dumps(
					{"uuid": transaction_uuid, "device_time": now_datetime().isoformat()}
				),
			}
		)
		doc.insert()
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", doc.name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-ATT"
		doc.decision_reason = "Absensi ditolak"
		doc.save()
		frappe.set_user(self.user_sales1)
		from sfa_mobile.api.v1 import attendance as attendance_api

		with self.assertRaises(frappe.ValidationError) as ctx:
			attendance_api.checkin(uuid=transaction_uuid)
		self.assertIn("Ditolak", str(ctx.exception))
		self.assertIn("REF-ATT", str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.count(
				"Employee Checkin", {"custom_sfa_uuid": transaction_uuid}
			),
			0,
		)

	def test_pull_returns_decisions_only_for_transaction_owner(self):
		log_own = self._create_review_log("pay-pull-1")
		log_other = self._create_review_log("pay-pull-2")
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Queue Action Log",
			log_other.name,
			"user",
			self.user_sales2,
			update_modified=False,
		)
		frappe.set_user(self.user_manager_a)
		for doc_name, reference, reason in (
			(log_own.name, "REF-PULL", "Sesi sudah ditutup"),
			(log_other.name, "REF-OTHER", "Milik sales lain"),
		):
			doc = frappe.get_doc("Queue Action Log", doc_name)
			doc.decision = "Ditolak"
			doc.decision_reference = reference
			doc.decision_reason = reason
			doc.save()

		frappe.set_user(self.user_sales1)
		pull = sync_api.pull()["data"]
		decisions = {
			row["transaction_uuid"]: row for row in pull["queue_decisions"]
		}
		self.assertIn("pay-pull-1", decisions)
		self.assertNotIn("pay-pull-2", decisions)
		decision = decisions["pay-pull-1"]
		self.assertEqual(decision["transaction_type"], "payment_entry_draft")
		self.assertEqual(decision["decision"], "Ditolak")
		self.assertEqual(decision["decision_reference"], "REF-PULL")
		self.assertEqual(decision["decision_reason"], "Sesi sudah ditutup")
		self.assertEqual(decision["decided_by"], self.user_manager_a)
		self.assertIsNotNone(decision["decided_at"])

	def test_rejected_visit_operation_logged_for_review(self):
		frappe.set_user(self.user_sales1)
		op_uuid = str(uuid.uuid4())
		op = {
			"op_uuid": op_uuid,
			"type": "visit_checkin",
			**sync_owner_fields(),
			"payload": {
				"uuid": op_uuid,
				"customer": f"TIDAK-ADA-{self.suffix}",
				"latitude": -5.14,
				"longitude": 119.43,
			},
		}
		result = sync_api.push(operations=[op])["data"]["results"][0]
		self.assertEqual(result["status"], "failed")
		frappe.set_user("Administrator")
		logs = frappe.get_all(
			"Queue Action Log",
			filters={"transaction_uuid": op_uuid},
			fields=[
				"name",
				"action_type",
				"transaction_type",
				"reason",
				"local_payload",
				"decision",
			],
		)
		self.assertEqual(len(logs), 1)
		self.assertEqual(logs[0].action_type, "Review")
		self.assertEqual(logs[0].transaction_type, "visit_checkin")
		self.assertIn("Customer tidak ditemukan", logs[0].reason)
		self.assertIn(op_uuid, logs[0].local_payload)
		self.assertFalse(logs[0].decision)

		frappe.set_user(self.user_sales1)
		replay = sync_api.push(operations=[op])["data"]["results"][0]
		self.assertEqual(replay["status"], "failed")
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"transaction_uuid": op_uuid}), 1
		)


class TestQueueDecisionConcurrency(IntegrationTestCase):
	@contextmanager
	def _second_connection(self):
		current = frappe.local.db
		frappe.connect(set_admin_as_user=False)
		second = frappe.local.db
		frappe.local.db = current
		try:
			frappe.local.db = second
			yield
		finally:
			frappe.local.db = current
			second.rollback()
			second.close()

	def _make_review_log(self, suffix):
		doc = frappe.get_doc(
			{
				"doctype": "Queue Action Log",
				"action_uuid": str(uuid.uuid4()),
				"action_type": "Review",
				"transaction_type": "payment_entry_draft",
				"transaction_uuid": f"race-{suffix}-{uuid.uuid4().hex[:8]}",
				"user": "Administrator",
				"acted_at": now_datetime(),
				"reason": "Sesi canvass sudah ditutup.",
				"local_payload": json.dumps({"uuid": "race"}),
			}
		)
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(self._delete_review_log, doc.name)
		return doc

	def _delete_review_log(self, name):
		frappe.set_user("Administrator")
		if frappe.db.exists("Queue Action Log", name):
			frappe.delete_doc("Queue Action Log", name, ignore_permissions=True, force=True)
		frappe.db.commit()

	def test_locked_review_lookup_reads_latest_decision(self):
		log = self._make_review_log("lookup")
		frappe.set_user("Administrator")
		with self.primary_connection():
			initial = review_log_for_transaction(
				"payment_entry_draft", log.transaction_uuid
			)
			self.assertFalse(initial.get("decision"))
			with self._second_connection():
				frappe.db.set_value(
					"Queue Action Log",
					log.name,
					{
						"decision": "Ditolak",
						"decision_reference": "REF-RACE",
						"decision_reason": "Keputusan supervisor lain",
						"decided_by": "Administrator",
						"decided_at": now_datetime(),
					},
					update_modified=False,
				)
				frappe.db.commit()
			locked = review_log_for_transaction(
				"payment_entry_draft", log.transaction_uuid, lock=True
			)
			self.assertEqual(locked.get("decision"), "Ditolak")
			self.assertEqual(locked.get("decision_reference"), "REF-RACE")
			frappe.db.rollback()

	def test_decision_validation_sees_concurrent_review_closed(self):
		log = self._make_review_log("closed")
		frappe.set_user("Administrator")
		with self.primary_connection():
			doc = frappe.get_doc("Queue Action Log", log.name)
			doc._doc_before_save = frappe.get_doc("Queue Action Log", log.name)
			with self._second_connection():
				frappe.db.set_value(
					"Queue Action Log",
					log.name,
					{"review_closed": 1, "review_closed_at": now_datetime()},
					update_modified=False,
				)
				frappe.db.commit()
			doc.decision = "Ditolak"
			doc.decision_reference = "REF-CLOSED"
			doc.decision_reason = "Keputusan bersamaan dengan push"
			with self.assertRaises(frappe.ValidationError):
				doc.validate()
			frappe.db.rollback()

	def test_decision_validation_sees_concurrent_decision(self):
		log = self._make_review_log("decision")
		frappe.set_user("Administrator")
		with self.primary_connection():
			doc = frappe.get_doc("Queue Action Log", log.name)
			doc._doc_before_save = frappe.get_doc("Queue Action Log", log.name)
			with self._second_connection():
				frappe.db.set_value(
					"Queue Action Log",
					log.name,
					{
						"decision": "Sudah Dicatat",
						"decision_reference": "REF-OTHER",
						"decision_reason": "Keputusan lain",
						"decided_by": "Administrator",
						"decided_at": now_datetime(),
					},
					update_modified=False,
				)
				frappe.db.commit()
			doc.decision = "Ditolak"
			doc.decision_reference = "REF-MINE"
			doc.decision_reason = "Keputusan saya"
			with self.assertRaises(frappe.ValidationError):
				doc.validate()
			frappe.db.rollback()
