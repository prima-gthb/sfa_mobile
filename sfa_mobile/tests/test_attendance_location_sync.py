import time
import uuid
from datetime import timedelta
from io import BytesIO

import frappe
from frappe.client import insert as client_insert
from frappe.client import set_value as client_set_value
from frappe.utils import add_to_date, get_datetime, now_datetime

from sfa_mobile.api.v1 import attendance as attendance_api
from sfa_mobile.api.v1 import auth as auth_api
from sfa_mobile.api.v1 import location as location_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.dates import parse_client_datetime


class TestAttendanceApi(SFATestCase):
	def _clear_checkins(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Employee Checkin", {"employee": self.emp_sales1})

	def test_attendance_checkin_checkout(self):
		frappe.set_user(self.user_sales1)
		status = attendance_api.status()
		self.assertFalse(status["data"]["clocked_in"])

		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-1",
			photo=self.make_photo(self.user_sales1, "att-in"),
		)
		self.assertEqual(checkin["status"], "success")
		self.assertEqual(checkin["data"]["log_type"], "IN")
		self.assertEqual(checkin["data"]["custom_sfa_sales_person"], self.sp_sales1)

		status = attendance_api.status()
		self.assertTrue(status["data"]["clocked_in"])

		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkin(latitude=-5.14, longitude=119.43, device_id="dev-1")

		time.sleep(1.05)
		checkout = attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-1",
			photo=self.make_photo(self.user_sales1, "att-out"),
		)
		self.assertEqual(checkout["data"]["log_type"], "OUT")
		status = attendance_api.status()
		self.assertFalse(status["data"]["clocked_in"])

		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				device_id="dev-1",
				is_mock_location=1,
				photo=self.make_photo(self.user_sales1, "att-mock"),
			)

		history = attendance_api.history()["data"]
		names = {row["name"] for row in history}
		self.assertIn(checkin["data"]["name"], names)
		self.assertIn(checkout["data"]["name"], names)

	def test_attendance_offline_uuid_device_time_and_idempotency(self):
		self._clear_checkins()
		frappe.set_user(self.user_sales1)
		in_uuid = str(uuid.uuid4())
		out_uuid = str(uuid.uuid4())
		base_time = add_to_date(now_datetime(), days=-1).replace(
			hour=8, minute=0, second=0, microsecond=0
		)
		in_time = base_time.strftime("%Y-%m-%d %H:%M:%S")
		out_time = base_time.replace(hour=17).strftime("%Y-%m-%d %H:%M:%S")
		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-offline",
			device_time=in_time,
			uuid=in_uuid,
			photo=self.make_photo(self.user_sales1, "att-off-in"),
		)
		self.assertEqual(checkin["status"], "success")
		self.assertEqual(checkin["data"]["custom_sfa_uuid"], in_uuid)
		self.assertEqual(
			frappe.utils.get_datetime(checkin["data"]["time"]),
			parse_client_datetime(in_time),
		)

		replay = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			device_id="dev-offline",
			device_time=in_time,
			uuid=in_uuid,
		)
		self.assertEqual(replay["status"], "exists")
		self.assertEqual(replay["data"]["name"], checkin["data"]["name"])

		frappe.set_user(self.user_sales2)
		with self.assertRaises(frappe.PermissionError):
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				device_id="dev-other",
				uuid=in_uuid,
			)
		frappe.set_user(self.user_sales1)
		checkout = attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-offline",
			device_time=out_time,
			uuid=out_uuid,
			photo=self.make_photo(self.user_sales1, "att-off-out"),
		)
		self.assertEqual(checkout["status"], "success")
		self.assertEqual(checkout["data"]["log_type"], "OUT")
		self.assertEqual(checkout["data"]["custom_sfa_uuid"], out_uuid)
		self.assertEqual(
			frappe.utils.get_datetime(checkout["data"]["time"]),
			parse_client_datetime(out_time),
		)
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"custom_sfa_uuid": in_uuid}), 1
		)
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"custom_sfa_uuid": out_uuid}), 1
		)

	def _set_attendance_time_settings(self, **values):
		frappe.set_user("Administrator")
		doc = frappe.get_single("SFA Settings")
		backup = {key: doc.get(key) for key in values}

		def restore():
			frappe.set_user("Administrator")
			current = frappe.get_single("SFA Settings")
			for key, value in backup.items():
				current.set(key, value)
			current.save()

		self.addCleanup(restore)
		for key, value in values.items():
			doc.set(key, value)
		doc.save()

	def _upload_via_handler(self, is_private, filename):
		from PIL import Image
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		from frappe.app import make_form_dict
		from frappe.handler import upload_file

		buffer = BytesIO()
		Image.new("RGB", (12, 12), (30, 60, 90)).save(buffer, format="JPEG")
		builder = EnvironBuilder(
			method="POST",
			path="/api/method/upload_file",
			base_url="http://localhost",
			data={
				"is_private": str(is_private),
				"file": (BytesIO(buffer.getvalue() + bytes([is_private])), filename),
			},
			content_type="multipart/form-data",
		)
		previous_request = getattr(frappe.local, "request", None)
		previous_form = getattr(frappe.local, "form_dict", None)
		frappe.local.request = Request(builder.get_environ())
		make_form_dict(frappe.local.request)
		try:
			return upload_file()
		finally:
			if previous_request is not None:
				frappe.local.request = previous_request
			elif hasattr(frappe.local, "request"):
				del frappe.local.request
			if previous_form is not None:
				frappe.local.form_dict = previous_form

	def test_attendance_upload_file_private_flag_is_enforced(self):
		self._clear_checkins()
		frappe.set_user(self.user_sales1)
		public_file = self._upload_via_handler(0, "attendance_public_dbg.jpg")
		self.assertEqual(public_file.is_private, 0)
		self.assertTrue(public_file.file_url.startswith("/files/"))
		with self.assertRaises(frappe.ValidationError) as public_error:
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-upload-public",
				photo=public_file.file_url,
			)
		self.assertIn("File privat", str(public_error.exception))

		private_file = self._upload_via_handler(1, "attendance_private_dbg.jpg")
		self.assertEqual(private_file.is_private, 1)
		self.assertTrue(private_file.file_url.startswith("/private/files/"))
		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-upload-private",
			photo=private_file.file_url,
		)
		self.assertEqual(checkin["status"], "success")
		self.assertEqual(checkin["data"]["custom_sfa_photo"], private_file.file_url)

	def test_offline_attendance_records_skew_late_sync_and_review(self):
		self._clear_checkins()
		self._set_attendance_time_settings(
			device_time_skew_minutes=10, late_sync_minutes=30
		)
		frappe.set_user(self.user_sales1)
		device_time = now_datetime() - timedelta(minutes=45)
		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-offline-flag",
			device_time=device_time,
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-flag-in"),
		)
		self.assertEqual(checkin["status"], "success")
		data = checkin["data"]
		self.assertEqual(
			get_datetime(data["time"]).replace(microsecond=0),
			device_time.replace(microsecond=0),
		)
		self.assertGreaterEqual(data["custom_sfa_time_skew_seconds"], 45 * 60)
		self.assertEqual(data["custom_sfa_time_skew_flagged"], 1)
		self.assertEqual(data["custom_sfa_late_sync"], 1)
		self.assertEqual(data["custom_sfa_review_required"], 1)
		self.assertIn("time_skew", data["custom_sfa_review_reasons"])
		self.assertIn("late_sync", data["custom_sfa_review_reasons"])
		self.assertIsNotNone(data["custom_sfa_device_time"])
		self.assertIsNotNone(data["custom_sfa_server_time"])

		small_skew_time = now_datetime() - timedelta(minutes=2)
		checkout = attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-offline-flag",
			device_time=small_skew_time,
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-flag-out"),
		)["data"]
		self.assertEqual(
			get_datetime(checkout["time"]).replace(microsecond=0),
			small_skew_time.replace(microsecond=0),
		)
		self.assertEqual(checkout["custom_sfa_time_skew_flagged"], 0)
		self.assertEqual(checkout["custom_sfa_late_sync"], 0)
		self.assertEqual(checkout["custom_sfa_review_required"], 0)

	def test_future_device_time_rejected_beyond_tolerance(self):
		self._clear_checkins()
		self._set_attendance_time_settings(
			device_time_skew_minutes=10, late_sync_minutes=30
		)
		frappe.set_user(self.user_sales1)
		future = now_datetime() + timedelta(minutes=30)
		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-future",
				device_time=future,
				uuid=str(uuid.uuid4()),
				photo=self.make_photo(self.user_sales1, "att-future"),
			)
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"employee": self.emp_sales1}), 0
		)

		within_tolerance = now_datetime() + timedelta(minutes=5)
		accepted = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-future-ok",
			device_time=within_tolerance,
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-future-ok"),
		)
		self.assertEqual(accepted["status"], "success")
		self.assertEqual(
			get_datetime(accepted["data"]["time"]).replace(microsecond=0),
			within_tolerance.replace(microsecond=0),
		)

		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkout(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-future-ok",
				device_time=now_datetime() + timedelta(minutes=30),
				uuid=str(uuid.uuid4()),
				photo=self.make_photo(self.user_sales1, "att-future-out"),
			)

	def test_future_device_time_rejected_by_sync_push(self):
		self._clear_checkins()
		self._set_attendance_time_settings(
			device_time_skew_minutes=10, late_sync_minutes=30
		)
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		op = {
			"op_uuid": uid,
			"type": "attendance_checkin",
			**sync_owner_fields(),
			"payload": {
				"uuid": uid,
				"latitude": -5.14,
				"longitude": 119.43,
				"accuracy": 8,
				"device_id": "dev-future-sync",
				"device_time": (now_datetime() + timedelta(minutes=30)).isoformat(),
				"is_mock_location": 0,
				"photo": self.make_photo(self.user_sales1, "att-future-sync"),
			},
		}
		res = sync_api.push(operations=[op])["data"]
		self.assertEqual(res["results"][0]["status"], "failed")
		self.assertIn("di depan server", res["results"][0]["message"])
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"employee": self.emp_sales1}), 0
		)
		frappe.set_user("Administrator")
		logs = frappe.get_all(
			"Queue Action Log",
			filters={"transaction_uuid": uid},
			fields=["action_type", "transaction_type", "reason", "local_payload"],
		)
		self.assertEqual(len(logs), 1)
		self.assertEqual(logs[0].action_type, "Review")
		self.assertEqual(logs[0].transaction_type, "attendance_checkin")
		self.assertIn("di depan server", logs[0].reason)
		self.assertIn(uid, logs[0].local_payload)


class TestLocationApi(SFATestCase):
	def _point(self, **overrides):
		point = {
			"point_uuid": str(uuid.uuid4()),
			"recorded_at": str(now_datetime()),
			"latitude": -5.14,
			"longitude": 119.43,
			"accuracy": 10,
			"device_id": "dev-1",
		}
		point.update(overrides)
		return point

	def _prepare_location_insert(self, label):
		frappe.set_user(self.user_sales1)
		location_api.give_consent(consent_given=1, consent_version="v1")
		attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			device_id="dev-loc-direct",
			photo=self.make_photo(self.user_sales1, label),
		)

	def _prepare_isolated_location_user(self, key):
		frappe.set_user("Administrator")
		user = self._make_user(key, ["Sales User"])
		employee = self._make_employee(key, user)
		sales_person = self._make_sales_person(
			f"_Test SFA SP {key} {self.suffix}",
			parent=self.sp_manager_a,
			is_group=0,
			employee=employee,
		)
		frappe.db.delete("User Permission", {"user": user})
		frappe.get_doc(
			{
				"doctype": "Location Consent",
				"user": user,
				"consent_given": 1,
				"consent_version": "v1",
			}
		).insert()
		frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"log_type": "IN",
				"time": now_datetime(),
				"device_id": "dev-loc-isolated",
			}
		).insert()
		frappe.set_user(user)
		return user, employee, sales_person

	def _location_payload(self, **overrides):
		payload = {
			"doctype": "Location Log",
			"point_uuid": str(uuid.uuid4()),
			"user": frappe.session.user,
			"recorded_at": str(now_datetime()),
			"latitude": -5.14,
			"longitude": 119.43,
			"accuracy": 8,
			"device_id": "dev-loc-direct",
		}
		payload.update(overrides)
		return payload

	def test_location_log_identity_filled_from_session_user(self):
		user, employee, sales_person = self._prepare_isolated_location_user("loc_fill")
		doc = client_insert(self._location_payload())
		self.assertEqual(doc["user"], user)
		self.assertEqual(doc["employee"], employee)
		self.assertEqual(doc["sales_person"], sales_person)

	def test_location_log_rejects_other_employee_or_sales_person(self):
		user, employee, sales_person = self._prepare_isolated_location_user("loc_spoof")
		with self.assertRaises(frappe.PermissionError):
			client_insert(self._location_payload(employee=self.emp_sales2))
		with self.assertRaises(frappe.PermissionError):
			client_insert(self._location_payload(sales_person=self.sp_sales2))

	def test_location_log_server_time_always_from_server(self):
		self._prepare_location_insert("att-loc-time")
		fake_time = "2000-01-01 00:00:00"
		doc = client_insert(self._location_payload(server_time=fake_time))
		self.assertEqual(doc["employee"], self.emp_sales1)
		self.assertEqual(doc["sales_person"], self.sp_sales1)
		self.assertNotEqual(str(doc["server_time"]), fake_time)
		self.assertLess(
			abs((get_datetime(doc["server_time"]) - now_datetime()).total_seconds()),
			120,
		)
		frappe.set_user("Administrator")
		client_set_value("Location Log", doc["name"], "server_time", "2001-01-01 00:00:00")
		self.assertEqual(
			str(frappe.db.get_value("Location Log", doc["name"], "server_time")),
			str(doc["server_time"]),
		)

	def test_consent_push_window_and_idempotency(self):
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			location_api.push(points=[self._point()])

		consent = location_api.give_consent(consent_given=1, consent_version="v1")
		self.assertEqual(consent["status"], "success")
		self.assertTrue(location_api.consent_status()["data"]["consent_given"])

		no_attendance = location_api.push(points=[self._point()])
		self.assertEqual(no_attendance["data"]["created"], 0)
		self.assertTrue(no_attendance["data"]["rejected"])

		attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			device_id="dev-1",
			photo=self.make_photo(self.user_sales1, "att-loc-in"),
		)
		p1, p2 = self._point(), self._point()
		pushed = location_api.push(points=[p1, p2])
		self.assertEqual(pushed["data"]["created"], 2)
		self.assertEqual(pushed["data"]["exists"], 0)

		again = location_api.push(points=[p1, p2])
		self.assertEqual(again["data"]["created"], 0)
		self.assertEqual(again["data"]["exists"], 2)

		mock = location_api.push(points=[self._point(is_mock_location=1)])
		self.assertEqual(mock["data"]["created"], 0)
		self.assertTrue(mock["data"]["rejected"])

		time.sleep(1.05)
		attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			device_id="dev-1",
			photo=self.make_photo(self.user_sales1, "att-loc-out"),
		)
		after_out = location_api.push(points=[self._point()])
		self.assertEqual(after_out["data"]["created"], 0)
		self.assertTrue(after_out["data"]["rejected"])


class TestSyncApi(SFATestCase):
	def test_config_hides_secret(self):
		frappe.set_user(self.user_sales1)
		config = auth_api.app_config()["data"]
		self.assertEqual(config["settings"]["map_provider"], "OSM")
		self.assertNotIn("google_server_api_key", config["settings"])
		self.assertIsNone(config["settings"]["google_mobile_api_key"])
		self.assertIn("server_time", config)

	def test_pull_scope(self):
		frappe.set_user(self.user_sales1)
		pull = sync_api.pull()["data"]
		customer_names = {row["name"] for row in pull["customers"]}
		self.assertIn(self.customer_a1, customer_names)
		self.assertNotIn(self.customer_sales2, customer_names)
		self.assertNotIn(self.customer_b1, customer_names)
		self.assertEqual({row["name"] for row in pull["territories"]}, {self.territory_a})
		self.assertEqual(pull["sales_person"], self.sp_sales1)
		self.assertTrue(pull["items"])
		item_row = next((row for row in pull["items"] if row["name"] == self.base_item_code), pull["items"][0])
		self.assertIn("barcodes", item_row)
		self.assertIn("uoms", item_row)

		frappe.set_user(self.user_manager_a)
		manager_pull = sync_api.pull()["data"]
		manager_names = {row["name"] for row in manager_pull["customers"]}
		self.assertIn(self.customer_a1, manager_names)
		self.assertIn(self.customer_sales2, manager_names)
		self.assertNotIn(self.customer_b1, manager_names)

	def test_pull_includes_inactive_and_out_of_territory_customers(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Customer", self.customer_a1, "disabled", 1, update_modified=False)
		frappe.db.set_value(
			"Customer", self.customer_a2, "territory", self.territory_b, update_modified=False
		)
		try:
			frappe.set_user(self.user_sales1)
			pull = sync_api.pull()["data"]
			active_names = {row["name"] for row in pull["customers"]}
			inactive = set(pull["inactive_customers"])
			self.assertNotIn(self.customer_a1, active_names)
			self.assertNotIn(self.customer_a2, active_names)
			self.assertIn(self.customer_a1, inactive)
			self.assertIn(self.customer_a2, inactive)
			self.assertIn(self.customer_a3, active_names)
			self.assertNotIn(self.customer_a3, inactive)
			self.assertNotIn(self.customer_b1, inactive)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Customer", self.customer_a1, "disabled", 0, update_modified=False)
			frappe.db.set_value(
				"Customer", self.customer_a2, "territory", self.territory_a, update_modified=False
			)

	def test_pull_inactive_when_customer_moves_sales_person(self):
		frappe.set_user("Administrator")
		row_name = frappe.db.get_value(
			"Sales Team",
			{
				"parent": self.customer_a1,
				"parenttype": "Customer",
				"parentfield": "sales_team",
			},
			"name",
		)
		frappe.db.set_value(
			"Sales Team", row_name, "sales_person", self.sp_sales2, update_modified=False
		)
		try:
			frappe.set_user(self.user_sales1)
			pull = sync_api.pull()["data"]
			active_names = {row["name"] for row in pull["customers"]}
			inactive = set(pull["inactive_customers"])
			self.assertNotIn(self.customer_a1, active_names)
			self.assertIn(self.customer_a1, inactive)
			self.assertIn(self.customer_a3, active_names)
			self.assertNotIn(self.customer_a3, inactive)
			self.assertNotIn(self.customer_b1, inactive)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value(
				"Sales Team",
				row_name,
				"sales_person",
				self.sp_sales1,
				update_modified=False,
			)

	def test_pull_inactive_for_user_without_sales_person_permission(self):
		user = self._make_user("no_sp", ["Sales User"])
		self._add_user_permission(user, "Territory", self.territory_a)
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Customer", self.customer_a1, "disabled", 1, update_modified=False
		)
		try:
			frappe.set_user(user)
			pull = sync_api.pull()["data"]
			active_names = {row["name"] for row in pull["customers"]}
			inactive = set(pull["inactive_customers"])
			self.assertNotIn(self.customer_a1, active_names)
			self.assertIn(self.customer_a1, inactive)
			self.assertIn(self.customer_a3, active_names)
			self.assertNotIn(self.customer_a3, inactive)
			self.assertNotIn(self.customer_b1, inactive)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value(
				"Customer", self.customer_a1, "disabled", 0, update_modified=False
			)

	def test_push_attendance_operations_with_device_time(self):
		frappe.set_user(self.user_sales1)
		in_uuid = str(uuid.uuid4())
		out_uuid = str(uuid.uuid4())
		ops = [
			{
				"op_uuid": in_uuid,
				"type": "attendance_checkin",
				**sync_owner_fields(),
				"payload": {
					"uuid": in_uuid,
					"latitude": -5.14,
					"longitude": 119.43,
					"accuracy": 8,
					"device_id": "dev-offline",
					"device_time": "2026-02-02T08:00:00+00:00",
					"is_mock_location": 0,
					"photo": self.make_photo(self.user_sales1, "att-sync-in"),
				},
			},
			{
				"op_uuid": out_uuid,
				"type": "attendance_checkout",
				**sync_owner_fields(),
				"payload": {
					"uuid": out_uuid,
					"latitude": -5.14,
					"longitude": 119.43,
					"accuracy": 8,
					"device_id": "dev-offline",
					"device_time": "2026-02-02T17:00:00+00:00",
					"is_mock_location": 0,
					"photo": self.make_photo(self.user_sales1, "att-sync-out"),
				},
			},
		]
		res = sync_api.push(operations=ops)["data"]
		self.assertEqual([row["status"] for row in res["results"]], ["success", "success"])
		self.assertEqual(res["results"][0]["data"]["custom_sfa_uuid"], in_uuid)
		self.assertEqual(res["results"][1]["data"]["log_type"], "OUT")
		for row in res["results"]:
			self.assertEqual(row["data"]["custom_sfa_late_sync"], 1)
			self.assertEqual(row["data"]["custom_sfa_time_skew_flagged"], 1)
			self.assertEqual(row["data"]["custom_sfa_review_required"], 1)
			self.assertIn("late_sync", row["data"]["custom_sfa_review_reasons"])
		replay = sync_api.push(operations=ops)["data"]
		self.assertEqual([row["status"] for row in replay["results"]], ["exists", "exists"])
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"custom_sfa_uuid": in_uuid}), 1
		)
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"custom_sfa_uuid": out_uuid}), 1
		)

	def test_sync_log_idempotent(self):
		frappe.set_user(self.user_sales1)
		sync_uuid = str(uuid.uuid4())
		first = sync_api.log(
			sync_uuid=sync_uuid,
			device_id="dev-1",
			app_version="1.0.0",
			sync_type="Push",
			total_records=2,
			success_records=2,
		)
		self.assertEqual(first["status"], "success")
		second = sync_api.log(
			sync_uuid=sync_uuid,
			device_id="dev-1",
			app_version="1.0.0",
			sync_type="Push",
			total_records=2,
			success_records=2,
		)
		self.assertEqual(second["status"], "exists")
		self.assertEqual(first["data"]["name"], second["data"]["name"])
		logs = sync_api.logs()["data"]
		self.assertIn(first["data"]["name"], {row["name"] for row in logs})


class TestAttendanceRadiusAndPhoto(SFATestCase):
	def setUp(self):
		super().setUp()
		self._attendance_cleanup()

	def tearDown(self):
		super().tearDown()
		self._attendance_cleanup()

	def _attendance_cleanup(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Shift Assignment",
			filters={"employee": self.emp_sales1},
			pluck="name",
		):
			doc = frappe.get_doc("Shift Assignment", name)
			if doc.docstatus == 1:
				try:
					doc.cancel()
				except Exception:
					pass
			try:
				frappe.delete_doc("Shift Assignment", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		if frappe.db.exists("Employee", self.emp_sales1):
			frappe.db.set_value(
				"Employee",
				self.emp_sales1,
				"custom_sfa_allow_outside_radius",
				0,
				update_modified=False,
			)
		for name in frappe.get_all(
			"Employee Checkin",
			filters={"employee": self.emp_sales1},
			pluck="name",
		):
			try:
				frappe.delete_doc("Employee Checkin", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		settings = frappe.get_single("SFA Settings")
		settings.attendance_radius_action = "Block"
		settings.attendance_default_shift_location = None
		settings.save()
		for name in frappe.get_all(
			"Shift Location",
			filters={"location_name": ["like", f"SFA Test Location {self.suffix}%"]},
			pluck="name",
		):
			try:
				frappe.delete_doc("Shift Location", name, ignore_permissions=True, force=True)
			except Exception:
				pass

	def _make_location(self, radius=100):
		doc = frappe.get_doc(
			{
				"doctype": "Shift Location",
				"location_name": f"SFA Test Location {self.suffix} {uuid.uuid4().hex[:6]}",
				"checkin_radius": radius,
				"latitude": -5.14,
				"longitude": 119.43,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def _make_assignment(self, location, shift_type=None):
		if not shift_type:
			from sfa_mobile.utils.hrms import ensure_field_shift

			shift_type = ensure_field_shift()
		doc = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": self.emp_sales1,
				"shift_type": shift_type,
				"company": self.company,
				"start_date": frappe.utils.getdate(frappe.utils.nowdate()),
				"status": "Active",
				"shift_location": location,
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc.name

	def _set_radius_settings(self, action="Block", default_location=None):
		frappe.set_user("Administrator")
		settings = frappe.get_single("SFA Settings")
		settings.attendance_radius_action = action
		settings.attendance_default_shift_location = default_location
		settings.save()

	def test_attendance_selfie_required_private_owned_and_unused(self):
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError) as missing:
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-selfie",
				uuid=str(uuid.uuid4()),
			)
		self.assertIn("Selfie absensi wajib diisi", str(missing.exception))

		public_photo = self.make_photo(
			self.user_sales1, "att-public", is_private=0
		)
		with self.assertRaises(frappe.ValidationError) as public:
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-selfie",
				uuid=str(uuid.uuid4()),
				photo=public_photo,
			)
		self.assertIn("File privat", str(public.exception))

		foreign_photo = self.make_photo(self.user_sales2, "att-foreign")
		with self.assertRaises(frappe.PermissionError):
			attendance_api.checkin(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-selfie",
				uuid=str(uuid.uuid4()),
				photo=foreign_photo,
			)

		photo_url = self.make_photo(self.user_sales1, "att-used")
		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-selfie",
			uuid=str(uuid.uuid4()),
			photo=photo_url,
		)
		self.assertEqual(checkin["status"], "success")
		self.assertEqual(checkin["data"]["custom_sfa_photo"], photo_url)
		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkout(
				latitude=-5.14,
				longitude=119.43,
				accuracy=8,
				device_id="dev-selfie",
				uuid=str(uuid.uuid4()),
				photo=photo_url,
			)
		checkout = attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-selfie",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-used-out"),
		)
		self.assertEqual(checkout["status"], "success")

	def test_attendance_radius_block_warn_and_employee_exemption(self):
		location = self._make_location(radius=100)
		self._make_assignment(location)
		self._set_radius_settings("Block")

		frappe.set_user(self.user_sales1)
		outside_lat, outside_lng = -5.15, 119.44
		with self.assertRaises(frappe.ValidationError) as blocked:
			attendance_api.checkin(
				latitude=outside_lat,
				longitude=outside_lng,
				accuracy=8,
				device_id="dev-radius",
				uuid=str(uuid.uuid4()),
				photo=self.make_photo(self.user_sales1, "att-radius-block"),
			)
		self.assertIn("di luar radius", str(blocked.exception).lower())
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"employee": self.emp_sales1}), 0
		)

		self._set_radius_settings("Warn")
		frappe.set_user(self.user_sales1)
		warn_in = attendance_api.checkin(
			latitude=outside_lat,
			longitude=outside_lng,
			accuracy=8,
			device_id="dev-radius",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-radius-warn-in"),
		)
		self.assertEqual(warn_in["status"], "success")
		self.assertEqual(warn_in["data"]["custom_sfa_outside_radius"], 1)

		self._set_radius_settings("Block")
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkout(
				latitude=outside_lat,
				longitude=outside_lng,
				accuracy=8,
				device_id="dev-radius",
				uuid=str(uuid.uuid4()),
				photo=self.make_photo(self.user_sales1, "att-radius-block-out"),
			)
		self._set_radius_settings("Warn")
		frappe.set_user(self.user_sales1)
		time.sleep(1.05)
		warn_out = attendance_api.checkout(
			latitude=outside_lat,
			longitude=outside_lng,
			accuracy=8,
			device_id="dev-radius",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-radius-warn-out"),
		)
		self.assertEqual(warn_out["data"]["custom_sfa_outside_radius"], 1)

		# Karyawan dengan pengecualian per karyawan boleh absen di luar radius.
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Employee",
			self.emp_sales1,
			"custom_sfa_allow_outside_radius",
			1,
			update_modified=False,
		)
		self._set_radius_settings("Block")
		frappe.set_user(self.user_sales1)
		exempt = attendance_api.checkin(
			latitude=outside_lat,
			longitude=outside_lng,
			accuracy=8,
			device_id="dev-radius",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "att-radius-exempt"),
		)
		self.assertEqual(exempt["status"], "success")
		self.assertEqual(exempt["data"]["custom_sfa_outside_radius"], 0)

	def test_offline_sync_push_photo_required_and_radius_warn(self):
		location = self._make_location(radius=100)
		self._make_assignment(location)
		self._set_radius_settings("Warn")
		frappe.set_user(self.user_sales1)
		now_value = str(frappe.utils.now_datetime())
		missing_uuid = str(uuid.uuid4())
		missing_op = {
			"op_uuid": missing_uuid,
			"type": "attendance_checkin",
			**sync_owner_fields(),
			"payload": {
				"uuid": missing_uuid,
				"latitude": -5.15,
				"longitude": 119.44,
				"accuracy": 8,
				"device_id": "dev-offline-radius",
				"device_time": now_value,
				"is_mock_location": 0,
			},
		}
		missing = sync_api.push(operations=[missing_op])["data"]
		self.assertEqual(missing["results"][0]["status"], "failed")
		self.assertIn("Selfie absensi wajib diisi", missing["results"][0]["message"])
		self.assertEqual(
			frappe.db.count("Employee Checkin", {"employee": self.emp_sales1}), 0
		)

		photo = self.make_photo(self.user_sales1, "att-sync-radius")
		out_uuid = str(uuid.uuid4())
		out_op = {
			"op_uuid": out_uuid,
			"type": "attendance_checkin",
			**sync_owner_fields(),
			"payload": {
				"uuid": out_uuid,
				"latitude": -5.15,
				"longitude": 119.44,
				"accuracy": 8,
				"device_id": "dev-offline-radius",
				"device_time": now_value,
				"is_mock_location": 0,
				"photo": photo,
			},
		}
		pushed = sync_api.push(operations=[out_op])["data"]
		self.assertEqual(pushed["results"][0]["status"], "success")
		self.assertEqual(pushed["results"][0]["data"]["custom_sfa_outside_radius"], 1)

	def test_ensure_shift_assignment_preserves_hr_assignment_and_uses_default_location(self):
		from sfa_mobile.utils import hrms as hrms_utils

		location = self._make_location(radius=100)
		hr_assignment = self._make_assignment(location)
		frappe.set_user("Administrator")
		name = hrms_utils.ensure_shift_assignment(
			self.emp_sales1, company=self.company
		)
		self.assertEqual(name, hr_assignment)
		assignment_doc = frappe.get_doc("Shift Assignment", hr_assignment)
		self.assertEqual(assignment_doc.shift_location, location)
		self.assertEqual(
			frappe.db.count(
				"Shift Assignment",
				{"employee": self.emp_sales1, "docstatus": 1, "status": "Active"},
			),
			1,
		)

		for name in frappe.get_all(
			"Shift Assignment",
			filters={"employee": self.emp_sales1},
			pluck="name",
		):
			doc = frappe.get_doc("Shift Assignment", name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc("Shift Assignment", name, ignore_permissions=True, force=True)

		self._set_radius_settings("Block", default_location=location)
		frappe.set_user("Administrator")
		fallback = hrms_utils.ensure_shift_assignment(
			self.emp_sales1, company=self.company
		)
		self.assertTrue(fallback)
		self.assertEqual(
			frappe.db.get_value("Shift Assignment", fallback, "shift_location"),
			location,
		)
