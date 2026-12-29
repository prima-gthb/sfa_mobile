import frappe
from frappe.utils import add_days, getdate

from sfa_mobile.api.v1 import route as route_api
from sfa_mobile.tests.base import SFATestCase


class TestRouteGenerate(SFATestCase):
	def _monday(self):
		today = getdate()
		return add_days(today, -today.weekday())

	def test_generate_publish_reorder_and_today(self):
		monday = self._monday()
		frappe.set_user(self.user_manager_a)
		res = route_api.generate(
			sales_person=self.sp_sales1,
			week_start_date=str(monday),
			start_latitude=-5.14,
			start_longitude=119.43,
		)
		self.assertEqual(res["status"], "success")
		plan = res["data"]
		self.assertEqual(plan["sales_person"], self.sp_sales1)
		self.assertEqual(plan["status"], "Draft")
		self.assertEqual(plan["week_of_month"], min(4, ((monday.day - 1) // 7) + 1))
		self.assertEqual(plan["total_outlets"], 3)
		stops = [s for s in plan["stops"] if s["day_of_week"] == "Senin"]
		self.assertEqual(
			[s["customer"] for s in stops],
			[self.customer_a1, self.customer_a2, self.customer_a3],
		)
		self.assertEqual([s["sequence"] for s in stops], [1, 2, 3])
		self.assertLess(stops[0]["distance_from_prev_km"], 0.1)
		self.assertGreater(stops[1]["distance_from_prev_km"], 1.0)
		self.assertGreater(stops[2]["distance_from_prev_km"], 1.0)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			route_api.generate(sales_person=self.sp_sales1, week_start_date=str(monday))

		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.PermissionError):
			route_api.generate(sales_person=self.sp_sales_b, week_start_date=str(monday))

		with self.assertRaises(frappe.ValidationError):
			route_api.generate(sales_person=self.sp_sales1, week_start_date=str(monday))

		published = route_api.publish(plan["name"])
		self.assertEqual(published["data"]["status"], "Published")

		today = getdate()
		target = published["data"]["stops"][0]
		reordered = route_api.reorder(
			plan["name"],
			[{"name": target["name"], "visit_date": str(today), "sequence": 1}],
		)
		self.assertEqual(reordered["status"], "success")

		frappe.set_user(self.user_sales1)
		today_res = route_api.today()
		self.assertEqual(today_res["data"]["route_plan"]["name"], plan["name"])
		stop_names = [s["name"] for s in today_res["data"]["stops"]]
		self.assertIn(target["name"], stop_names)
		self.assertFalse(today_res["data"]["stops"][0]["visit"])

	def test_generate_requires_monday(self):
		frappe.set_user(self.user_manager_a)
		tuesday = add_days(self._monday(), 1)
		with self.assertRaises(frappe.ValidationError):
			route_api.generate(sales_person=self.sp_sales1, week_start_date=str(tuesday))


class TestRouteFrequency(SFATestCase):
	def test_frequency_two_per_week(self):
		customer = self._make_customer(
			"F", self.territory_a, self.sp_sales1, lat=-5.1400, lng=119.4600, frequency="2x/minggu"
		)
		monday = add_days(getdate(), -getdate().weekday())
		frappe.set_user(self.user_manager_a)
		res = route_api.generate(
			sales_person=self.sp_sales1,
			week_start_date=str(monday),
			start_latitude=-5.14,
			start_longitude=119.43,
		)
		plan = res["data"]
		days = [s["day_of_week"] for s in plan["stops"] if s["customer"] == customer]
		self.assertEqual(sorted(days), ["Kamis", "Senin"])
		self.assertEqual(plan["total_outlets"], 5)
