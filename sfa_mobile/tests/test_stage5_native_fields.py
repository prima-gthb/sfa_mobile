import uuid

import frappe
from frappe.utils import add_days, nowdate

from sfa_mobile.patches import migrate_stage5_native_fields as migration
from sfa_mobile.tests.base import SFATestCase
from sfa_mobile.utils import catalog, native_fields, sales_team
from sfa_mobile.utils.context import get_employee_for_user, get_user_context
from sfa_mobile.utils.security import is_mobile_generic_rest_path


class SFAStage5NativeFieldsTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._create_stage5_data()
		cls.addClassCleanup(cls._cleanup_stage5_data)

	@classmethod
	def _make_warehouse(cls, label, vehicle=False):
		payload = {
			"doctype": "Warehouse",
			"warehouse_name": f"_Test SFA S5 WH {label} {cls.suffix}",
			"company": cls.company,
		}
		if vehicle:
			payload["warehouse_type"] = "Vehicle"
		doc = frappe.get_doc(payload)
		doc.insert()
		return doc.name

	@classmethod
	def _create_stage5_data(cls):
		cls.wh_main = cls._make_warehouse("Main")
		cls.wh_vehicle = cls._make_warehouse("Vehicle", vehicle=True)
		cls.company_currency = frappe.db.get_value(
			"Company", cls.company, "default_currency"
		)
		cls.income_account = frappe.db.get_value(
			"Company", cls.company, "default_income_account"
		)
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.item_code = f"_TEST-SFA-S5-{cls.suffix}"
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.item_code,
				"item_name": f"_Test SFA Stage5 Item {cls.suffix}",
				"item_group": cls.item_group,
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"is_sales_item": 1,
				"item_defaults": [
					{
						"company": cls.company,
						"income_account": cls.income_account,
					}
				],
			}
		).insert()
		cls.sales_order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": cls.customer_a1,
				"company": cls.company,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 1),
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"set_warehouse": cls.wh_main,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"sales_team": [
					{
						"sales_person": cls.sp_sales1,
						"allocated_percentage": 100,
					}
				],
				"items": [
					{
						"item_code": cls.item_code,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": 10000,
						"warehouse": cls.wh_main,
						"delivery_date": add_days(nowdate(), 1),
					}
				],
			}
		).insert()
		cls.sales_invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": cls.customer_a1,
				"company": cls.company,
				"posting_date": nowdate(),
				"due_date": add_days(nowdate(), 7),
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"sales_team": [
					{
						"sales_person": cls.sp_sales1,
						"allocated_percentage": 100,
					}
				],
				"items": [
					{
						"item_code": cls.item_code,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": 10000,
						"income_account": cls.income_account,
						"cost_center": cls.cost_center,
					}
				],
			}
		).insert()
		cls.unassigned_customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"_Test SFA S5 Unassigned {cls.suffix}",
				"customer_type": "Company",
				"customer_group": cls.customer_group,
				"territory": cls.territory_a,
			}
		).insert().name

	@classmethod
	def _cleanup_stage5_data(cls):
		frappe.set_user("Administrator")
		for doctype, name in (
			("Sales Invoice", getattr(cls, "sales_invoice", None) and cls.sales_invoice.name),
			("Sales Order", getattr(cls, "sales_order", None) and cls.sales_order.name),
			("Customer", getattr(cls, "unassigned_customer", None)),
			("Item", getattr(cls, "item_code", None)),
			("Warehouse", getattr(cls, "wh_vehicle", None)),
			("Warehouse", getattr(cls, "wh_main", None)),
		):
			if not name or not frappe.db.exists(doctype, name):
				continue
			try:
				doc = frappe.get_doc(doctype, name)
				if doctype in ("Sales Invoice", "Sales Order") and doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
			except Exception:
				pass

	def test_native_records_replace_legacy_fields_and_patch_is_idempotent(self):
		for doctype, fieldname in migration.LEGACY_CUSTOM_FIELDS:
			self.assertFalse(
				frappe.get_meta(doctype).has_field(fieldname),
				f"{doctype}.{fieldname} masih ada",
			)
		for doctype in (
			"Sales Order",
			"Sales Invoice",
			"Payment Entry",
			"Stock Entry",
			"Employee Checkin",
		):
			self.assertTrue(frappe.get_meta(doctype).has_field("custom_sfa_uuid"))
		self.assertTrue(frappe.db.exists("Warehouse Type", native_fields.VEHICLE_WAREHOUSE_TYPE))
		for stock_entry_type in native_fields.CANVASS_STOCK_ENTRY_TYPES.values():
			self.assertTrue(frappe.db.exists("Stock Entry Type", stock_entry_type))
		# Payment Entry dan Employee Checkin belum punya tabel Sales Team native.
		self.assertTrue(frappe.get_meta("Payment Entry").has_field("custom_sfa_sales_person"))
		self.assertTrue(
			frappe.get_meta("Employee Checkin").has_field("custom_sfa_sales_person")
		)

		migration.execute()
		self.assertFalse(
			frappe.get_meta("Customer").has_field("custom_sfa_sales_person")
		)
		self.assertTrue(frappe.db.exists("Warehouse Type", native_fields.VEHICLE_WAREHOUSE_TYPE))

	def test_employee_user_id_and_user_permission_default_warehouse(self):
		user = self._make_user("s5emp", ["Sales User"])
		employee = self._make_employee("s5emp", user)
		self.assertEqual(get_employee_for_user(user).name, employee)

		self._add_user_permission(user, "Warehouse", self.wh_main)
		migration._set_default_warehouse_permission(user, self.wh_vehicle)
		self.assertTrue(
			frappe.db.exists(
				"User Permission",
				{
					"user": user,
					"allow": "Warehouse",
					"for_value": self.wh_vehicle,
					"is_default": 1,
				},
			)
		)

		frappe.set_user(user)
		ctx = get_user_context()
		allowed = catalog.get_allowed_warehouses(
			require=False, company=self.company, ctx=ctx
		)
		selected = catalog.resolve_warehouse(
			None, ctx=ctx, company=self.company, allowed_warehouses=allowed
		)
		self.assertEqual(selected, self.wh_vehicle)

		frappe.set_user("Administrator")

	def test_default_warehouse_prefers_non_vehicle_without_native_default(self):
		user = self._make_user("s5wh", ["Sales User"])
		self._add_user_permission(user, "Warehouse", self.wh_main)
		self._add_user_permission(user, "Warehouse", self.wh_vehicle)
		frappe.cache.hdel("user_permissions", user)

		frappe.set_user(user)
		ctx = get_user_context()
		allowed = catalog.get_allowed_warehouses(
			require=False, company=self.company, ctx=ctx
		)
		selected = catalog.resolve_warehouse(
			None, ctx=ctx, company=self.company, allowed_warehouses=allowed
		)
		self.assertEqual(selected, self.wh_main)
		self.assertFalse(catalog.default_warehouse_for_user(user))
		frappe.set_user("Administrator")

	def test_warehouse_type_and_stock_entry_type_are_server_native(self):
		self.assertTrue(native_fields.is_vehicle_warehouse_name(self.wh_vehicle))
		self.assertFalse(native_fields.is_vehicle_warehouse_name(self.wh_main))
		allowed = catalog.get_allowed_warehouses(company=self.company)
		by_name = {row["name"]: row for row in allowed}
		self.assertEqual(by_name[self.wh_vehicle]["warehouse_type"], "Vehicle")
		self.assertTrue(by_name[self.wh_vehicle]["is_vehicle"])
		self.assertFalse(by_name[self.wh_main]["is_vehicle"])
		self.assertEqual(
			native_fields.stock_entry_type_for_purpose("Load"), "SFA Canvass Load"
		)
		self.assertEqual(
			native_fields.canvass_purpose_for_stock_entry("SFA Canvass Return"), "Return"
		)

	def test_sales_team_scope_enforced_for_queries_and_direct_access(self):
		for doctype, docname in (
			("Customer", self.customer_a1),
			("Sales Order", self.sales_order.name),
			("Sales Invoice", self.sales_invoice.name),
		):
			frappe.set_user(self.user_sales1)
			own_rows = frappe.get_list(
				doctype,
				filters={"name": docname},
				fields=["name"],
				limit_page_length=10,
			)
			self.assertEqual([row.name for row in own_rows], [docname])

			frappe.set_user(self.user_sales2)
			other_rows = frappe.get_list(
				doctype,
				filters={"name": docname},
				fields=["name"],
				limit_page_length=10,
			)
			self.assertEqual(other_rows, [])
			doc = frappe.get_doc(doctype, docname)
			self.assertFalse(
				frappe.has_permission(doctype, "read", doc=doc, user=self.user_sales2)
			)
			with self.assertRaises(frappe.PermissionError):
				doc.check_permission("read")

		frappe.set_user(self.user_sales1)
		unassigned_rows = frappe.get_list(
			"Customer",
			filters={"name": self.unassigned_customer},
			fields=["name"],
			limit_page_length=10,
		)
		self.assertEqual(unassigned_rows, [])
		self.assertFalse(
			frappe.has_permission(
				"Customer",
				"read",
				doc=frappe.get_doc("Customer", self.unassigned_customer),
				user=self.user_sales1,
			)
		)

		condition = sales_team.sales_team_permission_query(self.user_sales2, "Sales Order")
		self.assertIn("`tabSales Team`", condition)
		self.assertIn(self.sp_sales2, condition)
		self.assertNotIn(self.sp_sales1, condition)
		self.assertTrue(
			is_mobile_generic_rest_path(
				f"/api/resource/Sales Order/{self.sales_order.name}", "PUT"
			)
		)

	def test_patch_sales_team_helper_migrates_and_is_idempotent(self):
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"_Test SFA S5 Migrate {self.suffix}",
				"customer_type": "Company",
				"customer_group": self.customer_group,
				"territory": self.territory_a,
			}
		).insert()
		try:
			self.assertFalse(
				frappe.get_all(
					"Sales Team",
					filters={"parent": customer.name, "parenttype": "Customer"},
				)
			)
			migration._ensure_sales_team_row("Customer", customer.name, self.sp_sales1)
			migration._ensure_sales_team_row("Customer", customer.name, self.sp_sales1)
			rows = frappe.get_all(
				"Sales Team",
				filters={"parent": customer.name, "parenttype": "Customer"},
				fields=["sales_person", "allocated_percentage"],
			)
			self.assertEqual(len(rows), 1)
			self.assertEqual(rows[0].sales_person, self.sp_sales1)
			self.assertEqual(rows[0].allocated_percentage, 100)
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc(
				"Customer", customer.name, ignore_permissions=True, force=True
			)

	def test_native_relationships_store_no_legacy_sales_person_column(self):
		customer = frappe.get_doc("Customer", self.customer_a1)
		order = frappe.get_doc("Sales Order", self.sales_order.name)
		invoice = frappe.get_doc("Sales Invoice", self.sales_invoice.name)
		for doc in (customer, order, invoice):
			self.assertEqual(sales_team.get_sales_person(doc), self.sp_sales1)
			self.assertEqual(
				[row.sales_person for row in doc.get("sales_team") or []],
				[self.sp_sales1],
			)
		self.assertEqual(
			sales_team.get_customer_sales_person(self.customer_a1), self.sp_sales1
		)
