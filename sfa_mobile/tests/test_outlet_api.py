import uuid

import frappe
from frappe.client import set_value
from frappe.utils import get_datetime
from frappe.utils import now_datetime

from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields


class TestOutletApi(SFATestCase):
	def setUp(self):
		super().setUp()
		self._cleanup_outlet_requests()

	def _cleanup_outlet_requests(self):
		frappe.set_user("Administrator")
		sales_persons = [self.sp_sales1, self.sp_sales2, self.sp_sales_b]
		for doctype in ("Outlet Request", "Geo Tag Request"):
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
			filters={"custom_sfa_outlet_request": ["is", "set"]},
			pluck="name",
		):
			try:
				frappe.delete_doc("Customer", name, ignore_permissions=True, force=True)
			except Exception:
				pass

	def _create_noo(self, user, uuid_value=None, **overrides):
		frappe.set_user(user)
		payload = {
			"uuid": uuid_value or str(uuid.uuid4()),
			"prospect_name": f"_Test SFA NOO {self.suffix} {uuid.uuid4().hex[:4]}",
			"address_line1": "Jl. Uji No 1",
			"city": "Makassar",
			"latitude": -5.1405,
			"longitude": 119.4305,
			"accuracy": 10,
			"device_time": now_datetime(),
			"owner_name": "Pemilik Uji",
			"phone": "08123456789",
		}
		payload.setdefault("photo", self.make_photo(user, "noo"))
		payload.update(overrides)
		return outlet_api.create_request(**payload)

	def test_create_and_approve_outlet_request(self):
		res = self._create_noo(self.user_sales1)
		self.assertEqual(res["status"], "success")
		data = res["data"]
		self.assertEqual(data["status"], "Pending")
		self.assertEqual(data["sales_person"], self.sp_sales1)
		self.assertEqual(data["territory"], self.territory_a)
		name = data["name"]

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.review_request(name, "approve")

		frappe.set_user(self.user_manager_a)
		reviewed = outlet_api.review_request(name, "approve", review_notes="OK")
		self.assertEqual(reviewed["status"], "success")
		req = reviewed["data"]["request"]
		self.assertEqual(req["status"], "Approved")
		customer_name = reviewed["data"]["customer"]
		address_name = reviewed["data"]["address"]
		contact_name = reviewed["data"]["contact"]
		self.assertTrue(customer_name and address_name and contact_name)

		customer = frappe.get_doc("Customer", customer_name)
		self.assertEqual(customer.territory, self.territory_a)
		self.assertEqual(customer.custom_sfa_outlet_request, name)
		self.assertEqual(customer.custom_sfa_geo_source, "NOO")
		self.assertAlmostEqual(customer.custom_sfa_latitude, -5.1405, places=4)
		self.assertEqual(customer.customer_primary_address, address_name)
		self.assertEqual(customer.customer_primary_contact, contact_name)
		self.assertEqual(customer.sales_team[0].sales_person, self.sp_sales1)
		address = frappe.get_doc("Address", address_name)
		self.assertEqual(address.city, "Makassar")
		self.assertEqual(address.country, "Indonesia")
		contact = frappe.get_doc("Contact", contact_name)
		self.assertEqual(contact.mobile_no, "08123456789")

	def test_reject_outlet_request(self):
		res = self._create_noo(self.user_sales1)
		name = res["data"]["name"]
		frappe.set_user(self.user_manager_a)
		rejected = outlet_api.review_request(name, "reject", review_notes="Data tidak lengkap")
		self.assertEqual(rejected["data"]["request"]["status"], "Rejected")
		self.assertFalse(rejected["data"]["request"]["customer"])
		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.ValidationError):
			outlet_api.review_request(name, "approve")

	def test_outlet_request_idempotent(self):
		uid = str(uuid.uuid4())
		first = self._create_noo(self.user_sales1, uuid_value=uid)
		second = self._create_noo(self.user_sales1, uuid_value=uid)
		self.assertEqual(first["status"], "success")
		self.assertEqual(second["status"], "exists")
		self.assertEqual(first["data"]["name"], second["data"]["name"])

	def test_outlet_scope_and_territory(self):
		frappe.set_user(self.user_sales1)
		res = outlet_api.list_outlets(limit=100)
		names = {row["name"] for row in res["data"]}
		self.assertIn(self.customer_a1, names)
		self.assertNotIn(self.customer_b1, names)
		self.assertNotIn(self.customer_sales2, names)

		with self.assertRaises(frappe.PermissionError):
			outlet_api.outlet_detail(self.customer_b1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.outlet_detail(self.customer_sales2)

		near = outlet_api.nearby(-5.1400, 119.4300, radius_km=2, limit=10)
		nearby_names = [row["name"] for row in near["data"]]
		self.assertIn(self.customer_a1, nearby_names)
		self.assertNotIn(self.customer_b1, nearby_names)
		distances = [row["distance_km"] for row in near["data"]]
		self.assertEqual(distances, sorted(distances))

	def test_noo_outside_territory_denied(self):
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.create_request(
				uuid=str(uuid.uuid4()),
				prospect_name=f"_Test SFA Outlet B NOO {self.suffix}",
				address_line1="Jl. Luar Wilayah",
				latitude=-5.14,
				longitude=119.5,
				territory=self.territory_b,
			)

	def test_manager_team_scope(self):
		res = self._create_noo(self.user_sales2)
		name = res["data"]["name"]

		frappe.set_user(self.user_manager_a)
		manager_rows = outlet_api.request_list(limit=100)["data"]
		self.assertIn(name, {row["name"] for row in manager_rows})

		frappe.set_user(self.user_sales1)
		sales_rows = outlet_api.request_list(limit=100)["data"]
		self.assertNotIn(name, {row["name"] for row in sales_rows})
		with self.assertRaises(frappe.PermissionError):
			outlet_api.request_detail(name)

	def test_geo_tag_request_approve(self):
		frappe.set_user(self.user_sales1)
		res = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=now_datetime(),
		)
		self.assertEqual(res["status"], "success")
		tag = res["data"]
		self.assertEqual(tag["status"], "Pending")
		self.assertIsNotNone(tag["distance_from_existing_m"])

		with self.assertRaises(frappe.PermissionError):
			outlet_api.review_geo_tag(tag["name"], "approve")

		frappe.set_user(self.user_manager_a)
		approved = outlet_api.review_geo_tag(tag["name"], "approve", "OK")
		self.assertEqual(approved["data"]["request"]["status"], "Approved")
		customer = frappe.get_doc("Customer", self.customer_a1)
		self.assertAlmostEqual(customer.custom_sfa_latitude, -5.1410, places=4)
		self.assertAlmostEqual(customer.custom_sfa_longitude, 119.4310, places=4)
		self.assertEqual(customer.custom_sfa_geo_source, "Geotag")

	def test_direct_status_mutations_blocked(self):
		frappe.set_user(self.user_sales1)
		tag = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=now_datetime(),
		)["data"]
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Geo Tag Request", tag["name"])
		doc.status = "Approved"
		doc.review_notes = "manual via form"
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		with self.assertRaises(frappe.PermissionError):
			set_value("Geo Tag Request", tag["name"], "status", "Approved")
		self.assertEqual(frappe.db.get_value("Geo Tag Request", tag["name"], "status"), "Pending")
		customer = frappe.get_doc("Customer", self.customer_a1)
		self.assertAlmostEqual(customer.custom_sfa_latitude, -5.14, places=4)
		self.assertAlmostEqual(customer.custom_sfa_longitude, 119.43, places=4)

		req = self._create_noo(self.user_sales1)["data"]
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Outlet Request", req["name"])
		doc.status = "Rejected"
		doc.review_notes = "manual reject via form"
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		with self.assertRaises(frappe.PermissionError):
			set_value("Outlet Request", req["name"], "status", "Rejected")
		doc = frappe.get_doc("Outlet Request", req["name"])
		doc.customer = self.customer_a1
		doc.status = "Approved"
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		self.assertEqual(frappe.db.get_value("Outlet Request", req["name"], "status"), "Pending")

	def test_geo_tag_coordinate_mismatches_read_only_and_latest(self):
		frappe.set_user("Administrator")
		original = frappe.db.get_value(
			"Customer",
			self.customer_a2,
			[
				"custom_sfa_latitude",
				"custom_sfa_longitude",
				"custom_sfa_geo_source",
				"custom_sfa_geo_updated_at",
			],
			as_dict=True,
		)

		def restore():
			frappe.set_user("Administrator")
			frappe.db.set_value("Customer", self.customer_a2, original, update_modified=False)

		self.addCleanup(restore)
		frappe.set_user(self.user_sales1)
		older = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a2,
			latitude=-5.1410,
			longitude=119.4410,
			accuracy=5,
			device_time=now_datetime(),
		)["data"]
		newer = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a2,
			latitude=-5.1420,
			longitude=119.4420,
			accuracy=5,
			device_time=now_datetime(),
		)["data"]
		frappe.set_user(self.user_manager_a)
		outlet_api.review_geo_tag(older["name"], "approve")
		outlet_api.review_geo_tag(newer["name"], "approve")
		report = outlet_api.geo_tag_coordinate_mismatches()
		self.assertEqual(report["status"], "success")
		rows = [row for row in report["data"]["mismatches"] if row["customer"] == self.customer_a2]
		self.assertEqual(rows, [])

		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Customer",
			self.customer_a2,
			{
				"custom_sfa_latitude": original.custom_sfa_latitude,
				"custom_sfa_longitude": original.custom_sfa_longitude,
			},
			update_modified=False,
		)
		frappe.set_user(self.user_manager_a)
		report = outlet_api.geo_tag_coordinate_mismatches()
		rows = [row for row in report["data"]["mismatches"] if row["customer"] == self.customer_a2]
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["request"], newer["name"])
		self.assertAlmostEqual(rows[0]["request_latitude"], -5.142, places=4)
		self.assertAlmostEqual(rows[0]["request_longitude"], 119.442, places=4)
		self.assertAlmostEqual(rows[0]["customer_latitude"], original.custom_sfa_latitude, places=4)
		self.assertGreater(rows[0]["distance_m"], 0)
		self.assertNotEqual(rows[0]["request"], older["name"])
		self.assertAlmostEqual(
			frappe.db.get_value("Customer", self.customer_a2, "custom_sfa_latitude"),
			original.custom_sfa_latitude,
			places=4,
		)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.geo_tag_coordinate_mismatches()

	def test_request_and_geo_tag_list_sales_own_only_and_status_filter(self):
		own_noo = self._create_noo(self.user_sales1)["data"]
		other_noo = self._create_noo(
			self.user_sales2,
			prospect_name=f"_Test SFA Outlet Sales2 {self.suffix} {uuid.uuid4().hex[:6]}",
			phone=f"0813{uuid.uuid4().hex[:8]}",
			latitude=-5.1600,
			longitude=119.4305,
		)["data"]

		frappe.set_user(self.user_sales1)
		geo_own = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1411,
			longitude=119.4311,
			accuracy=5,
			device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "geo-own"),
		)["data"]
		frappe.set_user(self.user_sales2)
		geo_other = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_sales2,
			latitude=-5.1422,
			longitude=119.4322,
			accuracy=5,
			device_time=now_datetime(),
			photo=self.make_photo(self.user_sales2, "geo-other"),
		)["data"]

		frappe.set_user(self.user_sales1)
		own_requests = outlet_api.request_list(limit=100)["data"]
		own_names = {row["name"] for row in own_requests}
		self.assertIn(own_noo["name"], own_names)
		self.assertNotIn(other_noo["name"], own_names)
		pending_requests = outlet_api.request_list(status="Pending", limit=100)["data"]
		self.assertIn(own_noo["name"], {row["name"] for row in pending_requests})
		approved_requests = outlet_api.request_list(status="Approved", limit=100)["data"]
		self.assertNotIn(own_noo["name"], {row["name"] for row in approved_requests})
		self.assertIn("review_notes", own_requests[0])

		own_geo = outlet_api.geo_tag_list(limit=100)["data"]
		own_geo_names = {row["name"] for row in own_geo}
		self.assertIn(geo_own["name"], own_geo_names)
		self.assertNotIn(geo_other["name"], own_geo_names)
		self.assertIn("review_notes", own_geo[0])
		with self.assertRaises(frappe.PermissionError):
			outlet_api.geo_tag_detail(geo_other["name"])

		frappe.set_user(self.user_manager_a)
		manager_requests = outlet_api.request_list(limit=100)["data"]
		manager_geo = outlet_api.geo_tag_list(limit=100)["data"]
		self.assertIn(own_noo["name"], {row["name"] for row in manager_requests})
		self.assertIn(other_noo["name"], {row["name"] for row in manager_requests})
		self.assertIn(geo_own["name"], {row["name"] for row in manager_geo})
		self.assertIn(geo_other["name"], {row["name"] for row in manager_geo})


	def test_requester_cannot_change_evidence_via_desk_or_rest(self):
		frappe.set_user(self.user_sales1)
		req = self._create_noo(self.user_sales1)["data"]
		req_name = req["name"]
		for field, value in (
			("prospect_name", f"Nama Diubah {uuid.uuid4().hex[:6]}"),
			("phone", "08999999999"),
			("latitude", -5.99),
			("longitude", 119.99),
			("accuracy", 99),
			("photo", "/private/files/diubah.jpg"),
		):
			with self.assertRaises(frappe.ValidationError, msg=field):
				set_value("Outlet Request", req_name, field, value)
			self.assertEqual(
				frappe.db.get_value("Outlet Request", req_name, field),
				req.get(field),
				field,
			)
		frappe.set_user(self.user_sales1)
		doc = frappe.get_doc("Outlet Request", req_name)
		doc.latitude = -5.98
		with self.assertRaises(frappe.ValidationError):
			doc.save()

		tag = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "geo-lock"),
		)["data"]
		for field, value in (
			("latitude", -5.88),
			("longitude", 119.88),
			("accuracy", 88),
			("photo", "/private/files/diubah.jpg"),
		):
			with self.assertRaises(frappe.ValidationError, msg=field):
				set_value("Geo Tag Request", tag["name"], field, value)
			self.assertEqual(
				frappe.db.get_value("Geo Tag Request", tag["name"], field),
				tag.get(field),
				field,
			)
		frappe.set_user(self.user_sales1)
		tag_doc = frappe.get_doc("Geo Tag Request", tag["name"])
		tag_doc.latitude = -5.87
		with self.assertRaises(frappe.ValidationError):
			tag_doc.save()

	def test_manager_correction_revalidates_and_records_history(self):
		frappe.set_user(self.user_sales1)
		req = self._create_noo(self.user_sales1)["data"]
		req_name = req["name"]
		version_before = frappe.db.count(
			"Version", {"ref_doctype": "Outlet Request", "docname": req_name}
		)

		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Outlet Request", req_name)
		doc.prospect_name = f"_Test SFA Koreksi {uuid.uuid4().hex[:6]}"
		doc.phone = "081277778888"
		doc.latitude = -5.1550
		doc.longitude = 119.4550
		doc.accuracy = 7
		doc.photo = self.make_photo(self.user_manager_a, "noo-mgr")
		doc.save()
		doc.reload()
		self.assertEqual(doc.prospect_name, doc.prospect_name)
		self.assertAlmostEqual(doc.latitude, -5.1550, places=4)
		self.assertAlmostEqual(doc.longitude, 119.4550, places=4)
		self.assertEqual(doc.accuracy, 7)
		self.assertIn("/private/files/", doc.photo)
		version_after = frappe.db.count(
			"Version", {"ref_doctype": "Outlet Request", "docname": req_name}
		)
		self.assertGreater(version_after, version_before)
		versions = frappe.get_all(
			"Version",
			filters={"ref_doctype": "Outlet Request", "docname": req_name},
			fields=["data"],
			order_by="creation desc",
			limit=1,
		)
		self.assertIn("latitude", versions[0].data)
		self.assertIn("-5.155", versions[0].data)

		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Outlet Request", req_name)
		doc.latitude = 999
		doc.longitude = 999
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc = frappe.get_doc("Outlet Request", req_name)
		customer = frappe.get_doc("Customer", self.customer_a1)
		doc.prospect_name = f"_Test SFA Duplikat Koreksi {uuid.uuid4().hex[:6]}"
		doc.phone = "081211112222"
		doc.latitude = customer.custom_sfa_latitude
		doc.longitude = customer.custom_sfa_longitude
		with self.assertRaises(frappe.ValidationError):
			doc.save()

		approved = outlet_api.review_request(req_name, "approve", review_notes="OK")
		self.assertEqual(approved["data"]["request"]["status"], "Approved")
		customer_name = approved["data"]["customer"]
		self.assertAlmostEqual(
			frappe.db.get_value("Customer", customer_name, "custom_sfa_latitude"),
			-5.1550,
			places=4,
		)

		frappe.set_user(self.user_sales1)
		tag = outlet_api.create_geo_tag(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.1410,
			longitude=119.4310,
			accuracy=5,
			device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "geo-mgr-orig"),
		)["data"]
		tag_versions = frappe.db.count(
			"Version", {"ref_doctype": "Geo Tag Request", "docname": tag["name"]}
		)
		frappe.set_user(self.user_manager_a)
		tag_doc = frappe.get_doc("Geo Tag Request", tag["name"])
		tag_doc.latitude = -5.1450
		tag_doc.longitude = 119.4450
		tag_doc.accuracy = 6
		tag_doc.photo = self.make_photo(self.user_manager_a, "geo-mgr")
		tag_doc.save()
		tag_doc.reload()
		self.assertAlmostEqual(tag_doc.latitude, -5.1450, places=4)
		self.assertAlmostEqual(tag_doc.longitude, 119.4450, places=4)
		self.assertIsNotNone(tag_doc.distance_from_existing_m)
		self.assertGreater(
			frappe.db.count(
				"Version", {"ref_doctype": "Geo Tag Request", "docname": tag["name"]}
			),
			tag_versions,
		)
		tag_doc.latitude = 999
		tag_doc.longitude = 999
		with self.assertRaises(frappe.ValidationError):
			tag_doc.save()

	def test_offline_sync_push_outlet_request_and_geo_tag_with_photo(self):
		frappe.set_user(self.user_sales1)
		noo_uuid = str(uuid.uuid4())
		geo_uuid = str(uuid.uuid4())
		noo_op = {
			"op_uuid": noo_uuid,
			"type": "outlet_request",
			**sync_owner_fields(),
			"payload": {
				"uuid": noo_uuid,
				"prospect_name": f"_Test SFA NOO Offline {self.suffix}",
				"address_line1": "Jl. Offline 1",
				"territory": self.territory_a,
				"latitude": -5.1405,
				"longitude": 119.4305,
				"accuracy": 10,
				"device_time": str(now_datetime()),
				"photo": self.make_photo(self.user_sales1, "noo-offline"),
			},
		}
		geo_op = {
			"op_uuid": geo_uuid,
			"type": "geo_tag",
			**sync_owner_fields(),
			"payload": {
				"uuid": geo_uuid,
				"customer": self.customer_a1,
				"latitude": -5.1415,
				"longitude": 119.4315,
				"accuracy": 5,
				"device_time": str(now_datetime()),
				"request_type": "Update",
				"photo": self.make_photo(self.user_sales1, "geo-offline"),
			},
		}
		result = sync_api.push(operations=[noo_op, geo_op])["data"]
		self.assertEqual(
			[row["status"] for row in result["results"]], ["success", "success"]
		)
		self.assertEqual(result["results"][0]["data"]["status"], "Pending")
		self.assertEqual(result["results"][1]["data"]["status"], "Pending")

		replay = sync_api.push(operations=[noo_op, geo_op])["data"]
		self.assertEqual(
			[row["status"] for row in replay["results"]], ["exists", "exists"]
		)
		self.assertEqual(
			frappe.db.count("Outlet Request", {"uuid": noo_uuid}), 1
		)
		self.assertEqual(
			frappe.db.count("Geo Tag Request", {"uuid": geo_uuid}), 1
		)
