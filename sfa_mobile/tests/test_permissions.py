import uuid

import frappe
from frappe.utils import add_days, nowdate

from sfa_mobile.tests.base import SFATestCase


class TestPermissions(SFATestCase):
	def test_customer_create_permissions(self):
		self.assertFalse(frappe.has_permission("Customer", "create", user=self.user_sales1))
		self.assertFalse(frappe.has_permission("Customer", "write", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Customer", "read", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Customer", "create", user=self.user_manager_a))
		self.assertTrue(frappe.has_permission("Address", "create", user=self.user_manager_a))
		self.assertFalse(frappe.has_permission("Customer", "delete", user=self.user_sales1))

	def test_sales_user_cannot_create_customer_directly(self):
		frappe.set_user(self.user_sales1)
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"_Test SFA Forbidden {self.suffix}",
				"customer_type": "Company",
				"territory": self.territory_a,
				"customer_group": self.customer_group,
			}
		)
		with self.assertRaises(frappe.PermissionError):
			doc.insert()

	def test_sales_order_permissions(self):
		self.assertFalse(frappe.has_permission("Sales Order", "submit", user=self.user_sales1))
		self.assertFalse(frappe.has_permission("Sales Order", "cancel", user=self.user_sales1))
		self.assertFalse(frappe.has_permission("Sales Order", "amend", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Sales Order", "create", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Sales Order", "submit", user=self.user_manager_a))

	def test_sales_user_cannot_submit_sales_order(self):
		frappe.set_user("Administrator")
		item = frappe.db.get_value(
			"Item",
			{"is_stock_item": 1, "is_sales_item": 1, "disabled": 0},
			["name", "stock_uom"],
			as_dict=True,
		) or {"name": self.base_item_code, "stock_uom": "Nos"}
		warehouse = frappe.get_all(
			"Warehouse",
			filters={"company": self.company, "is_group": 0, "disabled": 0},
			pluck="name",
			limit=1,
		)[0]
		currency = frappe.db.get_value("Company", self.company, "default_currency")
		price_list = frappe.db.get_single_value("Selling Settings", "selling_price_list") or "Standard Selling"
		so = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": self.customer_a1,
				"company": self.company,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 3),
				"currency": currency,
				"conversion_rate": 1,
				"selling_price_list": price_list,
				"price_list_currency": currency,
				"plc_conversion_rate": 1,
				"set_warehouse": warehouse,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"sales_team": [
					{"sales_person": self.sp_sales1, "allocated_percentage": 100}
				],
				"items": [
					{
						"item_code": item["name"],
						"qty": 1,
						"uom": item["stock_uom"],
						"rate": 1000,
						"warehouse": warehouse,
						"delivery_date": add_days(nowdate(), 3),
					}
				],
			}
		)
		so.insert()
		self.assertEqual(so.docstatus, 0)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			so.reload()
			so.submit()

	def test_canvasser_permissions(self):
		self.assertTrue(frappe.has_permission("Sales Invoice", "create", user=self.user_canvasser))
		self.assertTrue(frappe.has_permission("Sales Invoice", "submit", user=self.user_canvasser))
		self.assertFalse(frappe.has_permission("Sales Invoice", "cancel", user=self.user_canvasser))
		self.assertTrue(frappe.has_permission("Payment Entry", "create", user=self.user_canvasser))
		self.assertFalse(frappe.has_permission("Payment Entry", "submit", user=self.user_canvasser))

	def test_employee_checkin_permissions(self):
		self.assertTrue(frappe.has_permission("Employee Checkin", "create", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Employee Checkin", "read", user=self.user_sales1))
		self.assertFalse(frappe.has_permission("Employee Checkin", "delete", user=self.user_sales1))
		self.assertFalse(frappe.has_permission("Employee Checkin", "write", user=self.user_sales1))
		self.assertTrue(frappe.has_permission("Employee Checkin", "read", user=self.user_manager_a))
