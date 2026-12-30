import time
import uuid

import frappe
from frappe.utils import add_to_date, now_datetime

from sfa_mobile.api.v1 import attendance as attendance_api
from sfa_mobile.api.v1 import auth as auth_api
from sfa_mobile.api.v1 import location as location_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.dates import parse_client_datetime


class TestAttendanceApi(SFATestCase):
	def test_attendance_checkin_checkout(self):
		frappe.set_user(self.user_sales1)
		status = attendance_api.status()
		self.assertFalse(status["data"]["clocked_in"])

		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-1",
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
		)
		self.assertEqual(checkout["data"]["log_type"], "OUT")
		status = attendance_api.status()
		self.assertFalse(status["data"]["clocked_in"])

		with self.assertRaises(frappe.ValidationError):
			attendance_api.checkin(
				latitude=-5.14, longitude=119.43, device_id="dev-1", is_mock_location=1
			)

		history = attendance_api.history()["data"]
		names = {row["name"] for row in history}
		self.assertIn(checkin["data"]["name"], names)
		self.assertIn(checkout["data"]["name"], names)

	def test_attendance_offline_uuid_device_time_and_idempotency(self):
		frappe.set_user(self.user_sales1)
		in_uuid = str(uuid.uuid4())
		out_uuid = str(uuid.uuid4())
		base_time = add_to_date(now_datetime(), days=1).replace(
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

		attendance_api.checkin(latitude=-5.14, longitude=119.43, device_id="dev-1")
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
		attendance_api.checkout(latitude=-5.14, longitude=119.43, device_id="dev-1")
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
				},
			},
		]
		res = sync_api.push(operations=ops)["data"]
		self.assertEqual([row["status"] for row in res["results"]], ["success", "success"])
		self.assertEqual(res["results"][0]["data"]["custom_sfa_uuid"], in_uuid)
		self.assertEqual(res["results"][1]["data"]["log_type"], "OUT")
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
