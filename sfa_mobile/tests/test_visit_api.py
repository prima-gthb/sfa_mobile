import uuid

import frappe
from frappe.utils import add_days, getdate

from sfa_mobile.api.v1 import route as route_api
from sfa_mobile.api.v1 import visit as visit_api
from sfa_mobile.tests.base import SFATestCase


class TestVisitApi(SFATestCase):
	def _make_sales_order(self, customer, sales_person, store_visit=None):
		company_currency = frappe.db.get_value("Company", self.company, "default_currency")
		delivery_date = add_days(getdate(), 1)
		doc = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": customer,
				"company": self.company,
				"transaction_date": getdate(),
				"delivery_date": delivery_date,
				"currency": company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": company_currency,
				"plc_conversion_rate": 1,
				"custom_sfa_sales_person": sales_person,
				"custom_sfa_store_visit": store_visit,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"items": [
					{
						"item_code": self.base_item_code,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": 1000,
						"delivery_date": delivery_date,
					}
				],
			}
		)
		doc.insert()
		return doc.name

	def test_direct_store_visit_mutations_blocked(self):
		from frappe.client import set_value

		frappe.set_user(self.user_sales1)
		direct = frappe.get_doc(
			{
				"doctype": "Store Visit",
				"uuid": str(uuid.uuid4()),
				"sales_person": self.sp_sales1,
				"employee": self.emp_sales1,
				"user": self.user_sales1,
				"company": self.company,
				"customer": self.customer_a1,
				"status": "Completed",
				"checkin_latitude": -5.14005,
				"checkin_longitude": 119.43005,
				"checkout_latitude": -5.14005,
				"checkout_longitude": 119.43005,
			}
		)
		with self.assertRaises(frappe.PermissionError):
			direct.insert()

		visit = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			photo="/private/files/selfie.jpg",
		)["data"]
		name = visit["name"]
		with self.assertRaises(frappe.ValidationError):
			set_value("Store Visit", name, "status", "Completed")
		with self.assertRaises(frappe.ValidationError):
			set_value("Store Visit", name, "has_order", 1)

		doc = frappe.get_doc("Store Visit", name)
		doc.notes = "edit langsung"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_checkout_outcome_is_server_derived(self):
		frappe.set_user(self.user_sales1)
		visit = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			photo="/private/files/selfie.jpg",
		)["data"]

		with self.assertRaises(frappe.ValidationError):
			visit_api.checkout(
				name=visit["name"],
				latitude=-5.14005,
				longitude=119.43005,
				photo="/private/files/out.jpg",
				has_order=1,
			)

		frappe.set_user("Administrator")
		order_name = self._make_sales_order(
			self.customer_a1, self.sp_sales1, store_visit=visit["name"]
		)
		frappe.set_user(self.user_sales1)
		checked_out = visit_api.checkout(
			name=visit["name"],
			latitude=-5.14005,
			longitude=119.43005,
			photo="/private/files/out.jpg",
			has_order=0,
		)["data"]
		self.assertEqual(checked_out["has_order"], 1)
		self.assertEqual(checked_out["sales_order"], order_name)
		self.assertIsNone(checked_out["no_order_reason"])

		# SO yang tertaut ke kunjungan lain ditolak.
		other_visit = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			photo="/private/files/selfie2.jpg",
		)["data"]
		with self.assertRaises(frappe.ValidationError):
			visit_api.checkout(
				name=other_visit["name"],
				latitude=-5.14005,
				longitude=119.43005,
				photo="/private/files/out2.jpg",
				has_order=1,
				sales_order=order_name,
			)

	def test_checkin_idempotent_and_mock_block(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		res = visit_api.checkin(
			uuid=uid,
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			accuracy=5,
			photo="/private/files/selfie.jpg",
			checkin_device_time=frappe.utils.now_datetime(),
			device_id="dev-1",
			app_version="1.0.0",
		)
		self.assertEqual(res["status"], "success")
		data = res["data"]
		self.assertEqual(data["status"], "Checked In")
		self.assertEqual(data["sales_person"], self.sp_sales1)
		self.assertEqual(data["employee"], self.emp_sales1)
		self.assertEqual(data["territory"], self.territory_a)
		self.assertEqual(data["geo_status"], "Within Radius")
		self.assertLess(data["checkin_distance_m"], 100)
		self.assertIsNotNone(data["checkin_time"])
		self.assertIsNotNone(data["checkin_device_time"])
		name = data["name"]

		again = visit_api.checkin(
			uuid=uid,
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			photo="/private/files/selfie.jpg",
		)
		self.assertEqual(again["status"], "exists")
		self.assertEqual(again["data"]["name"], name)

		with self.assertRaises(frappe.ValidationError):
			visit_api.checkin(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a1,
				latitude=-5.14005,
				longitude=119.43005,
				photo="/private/files/selfie.jpg",
				is_mock_location=1,
			)

	def test_outside_radius_flagged_and_scope_denied(self):
		frappe.set_user(self.user_sales1)
		res = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a2,
			latitude=-5.20,
			longitude=119.50,
			photo="/private/files/selfie.jpg",
		)
		self.assertEqual(res["status"], "success")
		self.assertEqual(res["data"]["geo_status"], "Outside Radius")
		self.assertGreater(res["data"]["checkin_distance_m"], 100)

		with self.assertRaises(frappe.PermissionError):
			visit_api.checkin(
				uuid=str(uuid.uuid4()),
				customer=self.customer_b1,
				latitude=-5.14,
				longitude=119.50,
				photo="/private/files/selfie.jpg",
			)
		with self.assertRaises(frappe.PermissionError):
			visit_api.checkin(
				uuid=str(uuid.uuid4()),
				customer=self.customer_sales2,
				latitude=-5.141,
				longitude=119.431,
				photo="/private/files/selfie.jpg",
			)

	def test_checkout_flow_and_immutability(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		chk = visit_api.checkin(
			uuid=uid,
			customer=self.customer_a3,
			latitude=-5.14,
			longitude=119.45,
			photo="/private/files/selfie.jpg",
		)
		name = chk["data"]["name"]

		with self.assertRaises(frappe.ValidationError):
			visit_api.checkout(
				uuid=uid,
				latitude=-5.14,
				longitude=119.45,
				photo="/private/files/out.jpg",
				has_order=0,
				no_order_reason=None,
			)

		res = visit_api.checkout(
			uuid=uid,
			latitude=-5.14,
			longitude=119.45,
			photo="/private/files/out.jpg",
			has_order=0,
			no_order_reason="Toko Tutup",
			no_order_notes="Pemilik tutup",
			notes="Selesai",
		)
		self.assertEqual(res["status"], "success")
		data = res["data"]
		self.assertEqual(data["status"], "Completed")
		self.assertEqual(data["no_order_reason"], "Toko Tutup")
		self.assertIsNotNone(data["checkout_time"])
		self.assertGreaterEqual(data["duration_minutes"], 0)

		again = visit_api.checkout(
			uuid=uid,
			latitude=-5.14,
			longitude=119.45,
			photo="/private/files/out.jpg",
			has_order=0,
			no_order_reason="Toko Tutup",
		)
		self.assertEqual(again["status"], "exists")

		doc = frappe.get_doc("Store Visit", name)
		doc.notes = "ubah setelah selesai"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_ownership_and_manager_team_scope(self):
		frappe.set_user(self.user_sales2)
		res2 = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_sales2,
			latitude=-5.141,
			longitude=119.431,
			photo="/private/files/s2.jpg",
		)
		name2 = res2["data"]["name"]

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			visit_api.detail(name2)
		with self.assertRaises(frappe.PermissionError):
			visit_api.checkout(
				name=name2,
				latitude=-5.141,
				longitude=119.431,
				photo="/private/files/x.jpg",
			)
		rows = visit_api.list_visits(limit=100)["data"]
		self.assertNotIn(name2, {row["name"] for row in rows})

		frappe.set_user(self.user_manager_a)
		self.assertEqual(visit_api.detail(name2)["data"]["name"], name2)

		frappe.set_user(self.user_sales_b)
		resb = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_b1,
			latitude=-5.14,
			longitude=119.50,
			photo="/private/files/sb.jpg",
		)
		nameb = resb["data"]["name"]

		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.PermissionError):
			visit_api.detail(nameb)

	def test_route_plan_stop_link(self):
		monday = add_days(getdate(), -getdate().weekday())
		frappe.set_user(self.user_manager_a)
		plan = route_api.generate(
			sales_person=self.sp_sales1,
			week_start_date=str(monday),
			start_latitude=-5.14,
			start_longitude=119.43,
		)["data"]
		stop_a1 = next(s for s in plan["stops"] if s["customer"] == self.customer_a1)
		stop_a2 = next(s for s in plan["stops"] if s["customer"] == self.customer_a2)

		frappe.set_user(self.user_sales1)
		res = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14,
			longitude=119.43,
			photo="/private/files/selfie.jpg",
			route_plan_stop=stop_a1["name"],
		)
		self.assertEqual(res["data"]["route_plan"], plan["name"])
		self.assertEqual(res["data"]["route_plan_stop"], stop_a1["name"])

		with self.assertRaises(frappe.ValidationError):
			visit_api.checkin(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a1,
				latitude=-5.14,
				longitude=119.43,
				photo="/private/files/selfie.jpg",
				route_plan_stop=stop_a2["name"],
			)
