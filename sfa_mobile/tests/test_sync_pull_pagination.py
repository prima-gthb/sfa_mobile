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
		cls._bulk_insert_bins()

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

	@classmethod
	def _stock_warehouse(cls):
		warehouses = frappe.get_all(
			"Warehouse",
			filters={"company": cls.company, "is_group": 0, "disabled": 0},
			limit=1,
			pluck="name",
		)
		if warehouses:
			return warehouses[0]
		abbr = frappe.get_cached_value("Company", cls.company, "abbr")
		doc = frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": f"SFA Page Test WH {cls.suffix}",
				"company": cls.company,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _bulk_insert_bins(cls):
		cls.stock_warehouse = cls._stock_warehouse()
		cls._add_user_permission(cls.user_sales1, "Warehouse", cls.stock_warehouse)
		fields = [
			"name",
			"creation",
			"modified",
			"owner",
			"modified_by",
			"docstatus",
			"idx",
			"item_code",
			"warehouse",
			"actual_qty",
			"reserved_qty",
			"projected_qty",
			"stock_uom",
			"company",
		]
		values = [
			(
				f"sfa-bin-{i:04d}-{cls.suffix}",
				SHARED_MODIFIED,
				SHARED_MODIFIED,
				"Administrator",
				"Administrator",
				0,
				0,
				name,
				cls.stock_warehouse,
				10,
				2,
				8,
				"Nos",
				cls.company,
			)
			for i, name in enumerate(cls.extra_items, start=1)
		]
		frappe.db.bulk_insert("Bin", fields, values)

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

	def test_stock_snapshot_sent_for_every_item_page(self):
		frappe.set_user(self.user_sales1)
		try:
			pages = 0
			seen = set()
			cursor = None
			expected = set(self.extra_items)
			while True:
				pull = (
					sync_api.pull(item_cursor=cursor)["data"]
					if cursor
					else sync_api.pull()["data"]
				)
				pages += 1
				page_items = {row["name"] for row in pull["items"]}
				page_extra = page_items & expected
				self.assertTrue(page_extra)
				stock_by_item = {}
				for row in pull["stock_snapshot"]:
					stock_by_item.setdefault(row["item_code"], []).append(row)
				for name in page_extra:
					rows = stock_by_item.get(name)
					self.assertTrue(
						rows, f"stok item {name} tidak dikirim di halaman {pages}"
					)
					row = rows[0]
					self.assertEqual(row["warehouse"], self.stock_warehouse)
					self.assertEqual(row["actual_qty"], 10)
					self.assertEqual(row["available_qty"], 8)
					self.assertEqual(row["projected_qty"], 8)
					seen.add(name)
				if not pull["items_has_more"]:
					break
				cursor = pull["next_item_cursor"]
				self.assertTrue(cursor)
			self.assertGreaterEqual(pages, 2)
			self.assertEqual(seen, expected)
		finally:
			frappe.set_user("Administrator")

	def test_resume_page_still_sends_extras_when_requested(self):
		frappe.set_user("Administrator")
		disabled_item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": f"SFA-PAGE-DISABLED-{self.suffix}",
				"item_name": f"SFA Page Disabled {self.suffix}",
				"item_group": self.item_group,
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"is_sales_item": 1,
				"disabled": 1,
			}
		).insert()
		frappe.set_user(self.user_sales1)
		try:
			first = sync_api.pull()["data"]
			self.assertTrue(first["warehouses"])
			self.assertIn(disabled_item.name, first["inactive_item_codes"])

			resumed = sync_api.pull(
				customer_cursor=first["next_customer_cursor"],
				item_cursor=first["next_item_cursor"],
				include_extras=True,
			)["data"]
			self.assertEqual(resumed["warehouses"], first["warehouses"])
			self.assertEqual(
				resumed["inactive_item_codes"], first["inactive_item_codes"]
			)
			self.assertIn(disabled_item.name, resumed["inactive_item_codes"])
			self.assertEqual(resumed["pricing_rules"], first["pricing_rules"])
			self.assertEqual(resumed["sales_orders"], first["sales_orders"])
			self.assertEqual(resumed["territories"], first["territories"])
			self.assertIsInstance(resumed["stock_snapshot"], list)

			skipped = sync_api.pull(
				customer_cursor=first["next_customer_cursor"],
				item_cursor=first["next_item_cursor"],
				include_extras=False,
			)["data"]
			self.assertEqual(skipped["warehouses"], [])
			self.assertEqual(skipped["inactive_item_codes"], [])
			self.assertEqual(skipped["pricing_rules"], [])
			self.assertEqual(skipped["sales_orders"], [])
			self.assertIsInstance(skipped["stock_snapshot"], list)

			legacy = sync_api.pull(
				customer_cursor=first["next_customer_cursor"],
				item_cursor=first["next_item_cursor"],
			)["data"]
			self.assertEqual(legacy["warehouses"], [])
			self.assertEqual(legacy["inactive_item_codes"], [])
			self.assertEqual(legacy["pricing_rules"], [])
		finally:
			frappe.set_user("Administrator")
