import frappe

from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase

CUSTOMER_COUNT = 450
ITEM_COUNT = 1200
SHARED_MODIFIED = "2026-01-01 00:00:00.000000"
BOUNDARY_MODIFIED = "2026-02-02 00:00:00.000000"
BOUNDARY_ALLOWED_COUNT = 240
BOUNDARY_OTHER_SP_COUNT = 10
BOUNDARY_OTHER_TERRITORY_COUNT = 10


class TestSyncPullPagination(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.extra_customers = [
			f"SFA-PAGE-CUST-{i:04d}-{cls.suffix}" for i in range(1, CUSTOMER_COUNT + 1)
		]
		cls.extra_items = [
			f"SFA-PAGE-ITEM-{i:04d}-{cls.suffix}" for i in range(1, ITEM_COUNT + 1)
		]
		cls.boundary_allowed = [
			f"SFA-BOUND-B-OK-{i:04d}-{cls.suffix}"
			for i in range(1, BOUNDARY_ALLOWED_COUNT + 1)
		]
		cls.boundary_other_sp = [
			f"SFA-BOUND-A-OTHERSP-{i:04d}-{cls.suffix}"
			for i in range(1, BOUNDARY_OTHER_SP_COUNT + 1)
		]
		cls.boundary_other_territory = [
			f"SFA-BOUND-C-TERRB-{i:04d}-{cls.suffix}"
			for i in range(1, BOUNDARY_OTHER_TERRITORY_COUNT + 1)
		]
		cls._bulk_insert_customers()
		cls._bulk_insert_boundary_customers()
		cls._bulk_insert_items()

	@classmethod
	def _bulk_insert_customers(cls):
		fields = [
			"name",
			"customer_name",
			"customer_type",
			"customer_group",
			"territory",
			"disabled",
			"modified",
			"creation",
			"owner",
			"modified_by",
			"docstatus",
			"idx",
		]
		values = [
			(
				name,
				name,
				"Company",
				cls.customer_group,
				cls.territory_a,
				0,
				SHARED_MODIFIED,
				SHARED_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				0,
			)
			for name in cls.extra_customers
		]
		frappe.db.bulk_insert("Customer", fields, values)
		team_fields = [
			"name",
			"creation",
			"modified",
			"modified_by",
			"owner",
			"docstatus",
			"idx",
			"sales_person",
			"allocated_percentage",
			"allocated_amount",
			"incentives",
			"parent",
			"parentfield",
			"parenttype",
		]
		team_values = [
			(
				f"st-{i:04d}-{cls.suffix}",
				SHARED_MODIFIED,
				SHARED_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				1,
				cls.sp_sales1,
				100,
				0,
				0,
				name,
				"sales_team",
				"Customer",
			)
			for i, name in enumerate(cls.extra_customers, start=1)
		]
		frappe.db.bulk_insert("Sales Team", team_fields, team_values)

	@classmethod
	def _bulk_insert_boundary_customers(cls):
		fields = [
			"name",
			"customer_name",
			"customer_type",
			"customer_group",
			"territory",
			"disabled",
			"modified",
			"creation",
			"owner",
			"modified_by",
			"docstatus",
			"idx",
		]
		team_fields = [
			"name",
			"creation",
			"modified",
			"modified_by",
			"owner",
			"docstatus",
			"idx",
			"sales_person",
			"allocated_percentage",
			"allocated_amount",
			"incentives",
			"parent",
			"parentfield",
			"parenttype",
		]
		rows = [
			*[(name, cls.territory_a, cls.sp_sales1) for name in cls.boundary_allowed],
			*[(name, cls.territory_a, cls.sp_sales2) for name in cls.boundary_other_sp],
			*[
				(name, cls.territory_b, cls.sp_sales_b)
				for name in cls.boundary_other_territory
			],
		]
		values = [
			(
				name,
				name,
				"Company",
				cls.customer_group,
				territory,
				0,
				BOUNDARY_MODIFIED,
				BOUNDARY_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				0,
			)
			for name, territory, _sp in rows
		]
		frappe.db.bulk_insert("Customer", fields, values)
		team_values = [
			(
				f"st-bound-{i:04d}-{cls.suffix}",
				BOUNDARY_MODIFIED,
				BOUNDARY_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				1,
				sp,
				100,
				0,
				0,
				name,
				"sales_team",
				"Customer",
			)
			for i, (name, _territory, sp) in enumerate(rows, start=1)
		]
		frappe.db.bulk_insert("Sales Team", team_fields, team_values)

	@classmethod
	def _bulk_insert_items(cls):
		fields = [
			"name",
			"item_code",
			"item_name",
			"item_group",
			"stock_uom",
			"is_stock_item",
			"is_sales_item",
			"disabled",
			"has_batch_no",
			"has_serial_no",
			"modified",
			"creation",
			"owner",
			"modified_by",
			"docstatus",
			"idx",
		]
		values = [
			(
				name,
				name,
				name,
				cls.item_group,
				"Nos",
				1,
				1,
				0,
				0,
				0,
				SHARED_MODIFIED,
				SHARED_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				0,
			)
			for name in cls.extra_items
		]
		frappe.db.bulk_insert("Item", fields, values)

	def _collect_pages(self, cursor_key, list_key, has_more_key, next_cursor_key):
		names = []
		pages = []
		cursor = None
		while True:
			pull = sync_api.pull(**{cursor_key: cursor})["data"]
			page_names = [row["name"] for row in pull[list_key]]
			pages.append(page_names)
			names.extend(page_names)
			if not pull[has_more_key]:
				break
			cursor = pull[next_cursor_key]
			self.assertTrue(cursor)
		return names, pages

	def test_customers_paginate_until_exhausted(self):
		frappe.set_user(self.user_sales1)
		try:
			first = sync_api.pull()["data"]
			self.assertEqual(len(first["customers"]), 200)
			self.assertTrue(first["customers_has_more"])
			self.assertTrue(first["has_more"])
			self.assertTrue(first["next_customer_cursor"])

			names, pages = self._collect_pages(
				"customer_cursor", "customers", "customers_has_more", "next_customer_cursor"
			)
			self.assertEqual(len(names), len(set(names)), "cursor tidak boleh duplikat")
			self.assertEqual(len(pages[0]), 200)
			self.assertGreaterEqual(len(pages), 3)
			for name in self.extra_customers:
				self.assertIn(name, names)
			self.assertIn(self.customer_a1, names)
			self.assertNotIn(self.customer_b1, names)
		finally:
			frappe.set_user("Administrator")

	def test_items_paginate_until_exhausted(self):
		frappe.set_user(self.user_sales1)
		try:
			total_expected = frappe.db.count("Item", {"is_sales_item": 1})
			self.assertGreater(total_expected, ITEM_COUNT)
			first = sync_api.pull()["data"]
			self.assertEqual(len(first["items"]), 1000)
			self.assertTrue(first["items_has_more"])
			self.assertTrue(first["has_more"])
			self.assertTrue(first["next_item_cursor"])

			names, pages = self._collect_pages(
				"item_cursor", "items", "items_has_more", "next_item_cursor"
			)
			self.assertEqual(len(names), len(set(names)), "cursor tidak boleh duplikat")
			self.assertEqual(len(names), total_expected)
			self.assertEqual(len(pages[0]), 1000)
			for name in self.extra_items:
				self.assertIn(name, names)
		finally:
			frappe.set_user("Administrator")

	def test_invalid_cursor_rejected(self):
		frappe.set_user(self.user_sales1)
		try:
			with self.assertRaises(frappe.ValidationError):
				sync_api.pull(customer_cursor="bukan-json")
			with self.assertRaises(frappe.ValidationError):
				sync_api.pull(item_cursor='{"modified": "", "name": ""}')
		finally:
			frappe.set_user("Administrator")

	def test_same_modified_across_page_boundary_no_loss_or_duplicates(self):
		frappe.set_user(self.user_sales1)
		try:
			names, pages = self._collect_pages(
				"customer_cursor", "customers", "customers_has_more", "next_customer_cursor"
			)
			self.assertEqual(len(names), len(set(names)), "cursor tidak boleh duplikat")
			self.assertGreaterEqual(len(pages), 4)
			boundary_seen = [name for name in names if name in set(self.boundary_allowed)]
			self.assertEqual(boundary_seen, sorted(self.boundary_allowed))
			for name in [*self.boundary_other_sp, *self.boundary_other_territory]:
				self.assertNotIn(name, names)
			self.assertIn(self.customer_a1, names)
			self.assertNotIn(self.customer_sales2, names)
			self.assertNotIn(self.customer_b1, names)
		finally:
			frappe.set_user("Administrator")

		frappe.set_user(self.user_sales2)
		try:
			names_sp, _pages = self._collect_pages(
				"customer_cursor", "customers", "customers_has_more", "next_customer_cursor"
			)
			self.assertEqual(len(names_sp), len(set(names_sp)))
			self.assertEqual(set(names_sp), {self.customer_sales2, *self.boundary_other_sp})
		finally:
			frappe.set_user("Administrator")

		frappe.set_user(self.user_sales_b)
		try:
			names_b, _pages = self._collect_pages(
				"customer_cursor", "customers", "customers_has_more", "next_customer_cursor"
			)
			self.assertEqual(len(names_b), len(set(names_b)))
			self.assertEqual(set(names_b), {self.customer_b1, *self.boundary_other_territory})
		finally:
			frappe.set_user("Administrator")

	def test_same_modified_items_across_page_boundary_no_loss_or_duplicates(self):
		frappe.set_user(self.user_sales1)
		try:
			names, pages = self._collect_pages(
				"item_cursor", "items", "items_has_more", "next_item_cursor"
			)
			self.assertEqual(len(names), len(set(names)), "cursor tidak boleh duplikat")
			self.assertGreaterEqual(len(pages), 2)
			extra_seen = [name for name in names if name in set(self.extra_items)]
			self.assertEqual(extra_seen, sorted(self.extra_items))
			total_expected = frappe.db.count("Item", {"is_sales_item": 1})
			self.assertEqual(len(names), total_expected)
		finally:
			frappe.set_user("Administrator")
