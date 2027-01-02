import uuid
from datetime import timedelta

import frappe
from frappe.utils import get_datetime, getdate, now_datetime, nowdate

from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import supervision as supervision_api
from sfa_mobile.api.v1 import visit as visit_api
from sfa_mobile.sfa_mobile.report.sfa_visit_review.sfa_visit_review import (
	execute as execute_visit_review,
)
from sfa_mobile.tests.base import SFATestCase


class SFAFieldAuditTestCase(SFATestCase):
	def setUp(self):
		super().setUp()
		self._settings_backup = {}
		self._settings_cleanup_registered = False
		self._cleanup_field_records()

	def _cleanup_field_records(self):
		frappe.set_user("Administrator")
		sales_persons = [self.sp_sales1, self.sp_sales2, self.sp_sales_b]
		for doctype in ("Outlet Request", "Geo Tag Request", "Store Visit"):
			for name in frappe.get_all(
				doctype,
				filters={"sales_person": ["in", sales_persons]},
				pluck="name",
			):
				try:
					frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
				except Exception:
					pass
		for name in frappe.get_all(
			"Customer",
			filters={
				"name": ["like", f"_Test SFA No Coord {self.suffix}%"]
			},
			pluck="name",
		):
			try:
				frappe.delete_doc("Customer", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for name in frappe.get_all(
			"Customer",
			filters={"custom_sfa_outlet_request": ["is", "set"]},
			pluck="name",
		):
			try:
				frappe.delete_doc("Customer", name, ignore_permissions=True, force=True)
			except Exception:
				pass

	def _patch_settings(self, **values):
		frappe.set_user("Administrator")
		if not self._settings_cleanup_registered:
			self.addCleanup(self._restore_settings)
			self._settings_cleanup_registered = True
		for key in values:
			if key not in self._settings_backup:
				self._settings_backup[key] = frappe.db.get_single_value("SFA Settings", key)
		doc = frappe.get_single("SFA Settings")
		for key, value in values.items():
			doc.set(key, value)
		doc.save()

	def _restore_settings(self):
		if not self._settings_backup:
			return
		frappe.set_user("Administrator")
		try:
			doc = frappe.get_single("SFA Settings")
			for key, value in self._settings_backup.items():
				doc.set(key, value)
			doc.save()
		except Exception:
			pass
		self._settings_backup = {}

	def _grant_role(self, user, role):
		frappe.set_user("Administrator")
		user_doc = frappe.get_doc("User", user)
		user_doc.add_roles(role)

		def _cleanup():
			frappe.set_user("Administrator")
			try:
				doc = frappe.get_doc("User", user)
				doc.remove_roles(role)
			except Exception:
				pass

		self.addCleanup(_cleanup)

	def _noo_payload(self, user, **overrides):
		payload = {
			"uuid": str(uuid.uuid4()),
			"prospect_name": f"_Test SFA Audit {self.suffix} {uuid.uuid4().hex[:6]}",
			"address_line1": "Jl. Audit No 1",
			"city": "Makassar",
			"latitude": -5.30,
			"longitude": 119.60,
			"accuracy": 5,
			"device_time": now_datetime(),
			"owner_name": "Pemilik Audit",
			"phone": f"08{uuid.uuid4().int % 10**10:010d}",
		}
		payload.update(overrides)
		payload.setdefault("photo", self.make_photo(user, "noo"))
		return payload

	def _checkin(self, customer, latitude, longitude, **overrides):
		overrides.setdefault("uuid", str(uuid.uuid4()))
		overrides.setdefault("accuracy", 8)
		overrides.setdefault("checkin_device_time", now_datetime())
		overrides.setdefault("photo", self.make_photo(frappe.session.user, "checkin"))
		return visit_api.checkin(
			customer=customer, latitude=latitude, longitude=longitude, **overrides
		)

	def _checkout(self, name, latitude, longitude, **overrides):
		overrides.setdefault("accuracy", 8)
		overrides.setdefault("checkout_device_time", now_datetime())
		overrides.setdefault("photo", self.make_photo(frappe.session.user, "checkout"))
		overrides.setdefault("no_order_reason", "Toko Tutup")
		return visit_api.checkout(
			name=name, latitude=latitude, longitude=longitude, **overrides
		)

	def test_outlet_request_duplicate_phone_name_radius_and_pending(self):
		frappe.set_user("Administrator")
		customer = frappe.get_doc("Customer", self.customer_a1)
		customer.mobile_no = "08120001111"
		customer.save()

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(
					self.user_sales1,
					phone="628120001111",
					prospect_name=f"Outlet Berbeda {uuid.uuid4().hex[:6]}",
				)
			)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(
					self.user_sales1,
					prospect_name=f"{customer.customer_name} Jaya",
				)
			)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(
					self.user_sales1,
					latitude=customer.custom_sfa_latitude,
					longitude=customer.custom_sfa_longitude,
					prospect_name=f"Outlet Radius {uuid.uuid4().hex[:6]}",
				)
			)

		created = outlet_api.create_request(**self._noo_payload(self.user_sales1))
		self.assertEqual(created["status"], "success")
		self.assertFalse(created["data"]["review_required"])
		self.assertIsNotNone(created["data"]["server_time"])
		self.assertEqual(created["data"]["time_skew_flagged"], 0)

		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(
					self.user_sales1,
					prospect_name=created["data"]["prospect_name"],
					phone=created["data"]["phone"],
					latitude=created["data"]["latitude"],
					longitude=created["data"]["longitude"],
				)
			)

	def test_outlet_request_photo_and_direct_insert_guards(self):
		self._patch_settings(require_photo=1)
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(**self._noo_payload(self.user_sales1, photo=None))

		public_photo = self.make_photo(self.user_sales1, "public", is_private=0)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(self.user_sales1, photo=public_photo)
			)

		other_photo = self.make_photo(self.user_sales2, "other")
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.create_request(
				**self._noo_payload(self.user_sales1, photo=other_photo)
			)

		attached_photo = self.make_photo(
			self.user_sales1, "attached", attach_to=("Customer", self.customer_a1)
		)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(self.user_sales1, photo=attached_photo)
			)

		photo = self.make_photo(self.user_sales1, "noo-ok")
		frappe.set_user(self.user_sales1)
		first = outlet_api.create_request(**self._noo_payload(self.user_sales1, photo=photo))
		self.assertEqual(first["status"], "success")
		self.assertEqual(first["data"]["photo"], photo)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(
					self.user_sales1,
					photo=photo,
					latitude=-5.40,
					longitude=119.70,
				)
			)

		# Insert langsung lewat Document API tetap kena validasi server.
		frappe.set_user(self.user_sales1)
		direct = frappe.get_doc(
			{
				"doctype": "Outlet Request",
				"uuid": str(uuid.uuid4()),
				"prospect_name": f"_Test SFA Direct {uuid.uuid4().hex[:6]}",
				"address_line1": "Jl. Direct",
				"territory": self.territory_a,
				"sales_person": self.sp_sales1,
				"company": self.company,
				"latitude": -5.31,
				"longitude": 119.61,
				"accuracy": 5,
				"device_time": now_datetime(),
			}
		)
		with self.assertRaises(frappe.ValidationError):
			direct.insert()

	def test_requester_cannot_review_own_outlet_and_geotag_request(self):
		self._grant_role(self.user_sales1, "Sales Manager")
		frappe.set_user(self.user_sales1)
		created = outlet_api.create_request(**self._noo_payload(self.user_sales1))
		name = created["data"]["name"]
		with self.assertRaises(frappe.PermissionError):
			outlet_api.review_request(name, "approve")
		with self.assertRaises(frappe.PermissionError):
			outlet_api.review_request(name, "reject")

		tag = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=now_datetime(),
		)["data"]
		with self.assertRaises(frappe.PermissionError):
			outlet_api.review_geo_tag(tag["name"], "approve")

		frappe.set_user(self.user_manager_a)
		approved = outlet_api.review_request(name, "approve", review_notes="OK")
		self.assertEqual(approved["data"]["request"]["status"], "Approved")

	def test_outlet_and_geotag_time_skew_late_sync_and_mock_flags(self):
		self._patch_settings(mock_location_action="Warn", require_photo=1)
		frappe.set_user(self.user_sales1)
		lag = now_datetime() - timedelta(minutes=45)
		res = outlet_api.create_request(
			**self._noo_payload(
				self.user_sales1,
				device_time=lag,
				is_mock_location=1,
			)
		)["data"]
		self.assertTrue(res["review_required"])
		self.assertTrue(res["time_skew_flagged"])
		self.assertEqual(res["late_sync"], 1)
		self.assertEqual(res["is_mock_location"], 1)
		self.assertGreater(res["device_time_skew_seconds"], 30 * 60)
		for reason in ("time_skew", "late_sync", "mock_location"):
			self.assertIn(reason, res["review_reasons"])
		self.assertIsNotNone(res["server_time"])
		self.assertIsNotNone(res["device_time"])

		tag = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=lag,
			is_mock_location=1,
		)["data"]
		self.assertTrue(tag["review_required"])
		self.assertTrue(tag["time_skew_flagged"])
		self.assertEqual(tag["late_sync"], 1)
		self.assertIn("mock_location", tag["review_reasons"])
		self.assertIsNotNone(tag["server_time"])

		self._patch_settings(mock_location_action="Block")
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(
				**self._noo_payload(self.user_sales1, is_mock_location=1)
			)

	def test_min_gps_accuracy_enforced_outlet_geotag_and_visit(self):
		self._patch_settings(min_gps_accuracy_meters=15, require_photo=1)
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(**self._noo_payload(self.user_sales1, accuracy=40))
		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_request(**self._noo_payload(self.user_sales1, accuracy=None))
		ok = outlet_api.create_request(**self._noo_payload(self.user_sales1, accuracy=10))
		self.assertEqual(ok["status"], "success")

		with self.assertRaises(frappe.ValidationError):
			outlet_api.create_geo_tag(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a1,
				latitude=-5.1410,
				longitude=119.4310,
				accuracy=50,
				device_time=now_datetime(),
			)
		with self.assertRaises(frappe.ValidationError):
			self._checkin(self.customer_a1, -5.14005, 119.43005, accuracy=60)

	def test_visit_review_flags_photo_guards_and_checkout_flags(self):
		self._patch_settings(
			require_photo=1,
			min_gps_accuracy_meters=20,
			mock_location_action="Warn",
		)
		frappe.set_user("Administrator")
		no_coord = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"_Test SFA No Coord {self.suffix}",
				"customer_type": "Company",
				"customer_group": self.customer_group,
				"territory": self.territory_a,
				"sales_team": [
					{"sales_person": self.sp_sales1, "allocated_percentage": 100}
				],
			}
		).insert()

		frappe.set_user(self.user_sales1)
		lag = now_datetime() - timedelta(hours=2)
		checkin_photo = self.make_photo(self.user_sales1, "checkin-flag")
		visit = self._checkin(
			self.customer_a1,
			-5.14005,
			119.43005,
			photo=checkin_photo,
			checkin_device_time=lag,
			is_mock_location=1,
		)["data"]
		self.assertTrue(visit["review_required"])
		self.assertEqual(visit["checkin_late_sync"], 1)
		self.assertTrue(visit["checkin_time_skew_flagged"])
		self.assertGreater(visit["checkin_time_skew_seconds"], 30 * 60)
		for reason in ("mock_location", "checkin_time_skew", "checkin_late_sync"):
			self.assertIn(reason, visit["review_reasons"])
		self.assertIsNotNone(visit["checkin_time"])
		self.assertIsNotNone(visit["checkin_device_time"])
		self._checkout(visit["name"], -5.14005, 119.43005)

		outside = self._checkin(self.customer_a2, -5.20, 119.50)["data"]
		self.assertTrue(outside["review_required"])
		self.assertIn("outside_radius", outside["review_reasons"])
		self._checkout(outside["name"], -5.20, 119.50)

		with self.assertRaises(frappe.ValidationError):
			self._checkin(self.customer_a1, -5.14005, 119.43005, photo=None)

		unknown = self._checkin(no_coord.name, -5.14005, 119.43005)["data"]
		self.assertTrue(unknown["review_required"])
		self.assertIn("no_coordinates", unknown["review_reasons"])

		public_photo = self.make_photo(self.user_sales1, "public-checkout", is_private=0)
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			self._checkout(unknown["name"], -5.14005, 119.43005, photo=public_photo)

		other_photo = self.make_photo(self.user_sales2, "foreign-checkout")
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			self._checkout(unknown["name"], -5.14005, 119.43005, photo=other_photo)

		with self.assertRaises(frappe.ValidationError):
			self._checkout(unknown["name"], -5.14005, 119.43005, photo=checkin_photo)

		with self.assertRaises(frappe.ValidationError):
			self._checkout(unknown["name"], -5.14005, 119.43005, accuracy=80)

		with self.assertRaises(frappe.ValidationError):
			self._checkout(unknown["name"], -5.14005, 119.43005, photo=None)

		completed = self._checkout(
			unknown["name"],
			-5.14005,
			119.43005,
			checkout_device_time=lag,
		)["data"]
		self.assertEqual(completed["status"], "Completed")
		self.assertEqual(completed["checkout_late_sync"], 1)
		self.assertIn("checkout_late_sync", completed["review_reasons"])
		self.assertIn("checkout_time_skew", completed["review_reasons"])

		self._patch_settings(mock_location_action="Block")
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			self._checkin(
				self.customer_a1,
				-5.14005,
				119.43005,
				is_mock_location=1,
			)

	def test_visit_review_report_lists_review_visits_and_requires_manager(self):
		frappe.set_user(self.user_sales1)
		outside = self._checkin(self.customer_a2, -5.20, 119.50)["data"]
		today = str(getdate(nowdate()))
		with self.assertRaises(frappe.PermissionError):
			execute_visit_review({"from_date": today, "to_date": today})

		frappe.set_user(self.user_manager_a)
		columns, data, _message, _chart, summary = execute_visit_review(
			{"from_date": today, "to_date": today}
		)
		self.assertTrue(columns)
		self.assertTrue(data)
		visit_names = {row[1] for row in data}
		self.assertIn(outside["name"], visit_names)
		self.assertTrue(any(item["label"] == "Total Review" for item in summary))

	def test_visit_review_report_enforces_company_scope(self):
		frappe.set_user(self.user_sales1)
		visit = self._checkin(self.customer_a2, -5.20, 119.50)["data"]
		today = str(getdate(nowdate()))
		frappe.set_user("Administrator")
		other_company = frappe.get_all(
			"Company",
			filters={"name": ["!=", self.company]},
			pluck="name",
			limit=1,
		)[0]
		manager = self._make_user("visitreportco", ["Sales Manager"])
		self._add_user_permission(manager, "Sales Person", self.sp_manager_a)
		self._add_user_permission(manager, "Company", other_company)
		frappe.set_user(manager)
		with self.assertRaises(frappe.PermissionError):
			execute_visit_review(
				{"from_date": today, "to_date": today, "company": self.company}
			)
		_columns, data, _message, _chart, _summary = execute_visit_review(
			{"from_date": today, "to_date": today}
		)
		self.assertEqual(data, [])

	def test_offline_visit_device_duration_and_duration_mismatch_review(self):
		self._patch_settings(visit_duration_mismatch_minutes=5)
		frappe.set_user(self.user_sales1)
		device_start = now_datetime() - timedelta(hours=3)
		visit = self._checkin(
			self.customer_a1,
			-5.14005,
			119.43005,
			checkin_device_time=device_start,
		)["data"]
		server_checkin = get_datetime(visit["checkin_time"])
		self.assertLess(abs((server_checkin - now_datetime()).total_seconds()), 120)
		self.assertNotEqual(server_checkin, get_datetime(device_start))

		device_end = device_start + timedelta(minutes=25)
		completed = self._checkout(
			visit["name"],
			-5.14005,
			119.43005,
			checkout_device_time=device_end,
		)["data"]
		server_checkout = get_datetime(completed["checkout_time"])
		self.assertLess(abs((server_checkout - now_datetime()).total_seconds()), 120)
		self.assertEqual(completed["device_duration_minutes"], 25)
		self.assertEqual(completed["duration_minutes"], 0)
		self.assertEqual(completed["checkin_late_sync"], 1)
		self.assertEqual(completed["checkout_late_sync"], 1)
		self.assertTrue(completed["review_required"])
		for reason in ("checkin_late_sync", "checkout_late_sync", "duration_mismatch"):
			self.assertIn(reason, completed["review_reasons"])

		detail = visit_api.detail(visit["name"])["data"]
		self.assertEqual(detail["device_duration_minutes"], 25)
		self.assertEqual(detail["duration_minutes"], 0)

		frappe.set_user(self.user_manager_a)
		supervision_visits = supervision_api.visits()["data"]["visits"]
		row = next(item for item in supervision_visits if item["name"] == visit["name"])
		self.assertEqual(row["device_duration_minutes"], 25)

	def test_visit_without_duration_mismatch_is_not_flagged(self):
		self._patch_settings(visit_duration_mismatch_minutes=15)
		frappe.set_user(self.user_sales1)
		device_start = now_datetime() - timedelta(minutes=4)
		visit = self._checkin(
			self.customer_a1,
			-5.14005,
			119.43005,
			checkin_device_time=device_start,
		)["data"]
		completed = self._checkout(
			visit["name"],
			-5.14005,
			119.43005,
			checkout_device_time=device_start + timedelta(minutes=3),
		)["data"]
		self.assertEqual(completed["device_duration_minutes"], 3)
		self.assertNotIn("duration_mismatch", completed["review_reasons"])
		self.assertNotEqual(completed["review_required"], 1)

	def test_force_close_resets_device_duration(self):
		frappe.set_user(self.user_sales1)
		visit = self._checkin(
			self.customer_a1,
			-5.14005,
			119.43005,
			checkin_device_time=now_datetime() - timedelta(hours=3),
		)["data"]
		frappe.set_user(self.user_manager_a)
		closed = visit_api.force_close(
			name=visit["name"], reason="Lupa check-out"
		)["data"]
		self.assertEqual(closed["status"], "Completed")
		self.assertIn(closed["device_duration_minutes"], (None, 0))
		self.assertNotIn("duration_mismatch", closed["review_reasons"])
		reloaded = visit_api.detail(visit["name"])["data"]
		self.assertIn(reloaded["device_duration_minutes"], (None, 0))
		self.assertNotIn("duration_mismatch", reloaded["review_reasons"])

	def test_visit_review_report_shows_server_and_device_duration(self):
		self._patch_settings(visit_duration_mismatch_minutes=5)
		frappe.set_user(self.user_sales1)
		device_start = now_datetime() - timedelta(hours=2)
		visit = self._checkin(
			self.customer_a1,
			-5.14005,
			119.43005,
			checkin_device_time=device_start,
		)["data"]
		completed = self._checkout(
			visit["name"],
			-5.14005,
			119.43005,
			checkout_device_time=device_start + timedelta(minutes=30),
		)["data"]
		today = str(getdate(nowdate()))
		frappe.set_user(self.user_manager_a)
		columns, data, _message, _chart, summary = execute_visit_review(
			{"from_date": today, "to_date": today}
		)
		field_index = {col["fieldname"]: index for index, col in enumerate(columns)}
		self.assertIn("duration_minutes", field_index)
		self.assertIn("device_duration_minutes", field_index)
		row = next(
			item
			for item in data
			if item[field_index["visit"]] == visit["name"]
		)
		self.assertEqual(row[field_index["device_duration_minutes"]], 30)
		self.assertEqual(
			row[field_index["duration_minutes"]], completed["duration_minutes"]
		)
		self.assertTrue(any(item["label"] == "Selisih Durasi" for item in summary))
