import uuid

import frappe
from frappe.utils import flt, nowdate

from sfa_mobile.api.v1 import canvass as canvass_api
from sfa_mobile.api.v1 import order as order_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields


class SFATaxTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._default_templates = {}
		for name in frappe.get_all(
			"Sales Taxes and Charges Template",
			filters={"company": cls.company, "is_default": 1},
			pluck="name",
		):
			cls._default_templates[name] = 1
			frappe.db.set_value(
				"Sales Taxes and Charges Template", name, "is_default", 0, update_modified=False
			)
		cls._create_tax_data()
		cls.addClassCleanup(cls._cleanup_tax_data)

	@classmethod
	def _create_tax_data(cls):
		cls.today = nowdate()
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.income_account = frappe.db.get_value("Company", cls.company, "default_income_account")
		cls.expense_account = frappe.db.get_value("Company", cls.company, "default_expense_account")
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.stock_entries = []
		cls.wh_main = cls._create_warehouse("Main", vehicle=False)
		cls.wh_vehicle = cls._create_warehouse("Vehicle", vehicle=True)

		cls.ppn_account = cls._find_tax_account()
		cls.exclude_category = cls._create_tax_category("Exclude")
		cls.include_category = cls._create_tax_category("Include")
		cls.exclude_template = cls._create_tax_template("Exclude", included_in_print_rate=0)
		cls.include_template = cls._create_tax_template("Include", included_in_print_rate=1)
		cls._create_tax_rule(cls.exclude_category, cls.exclude_template)
		cls._create_tax_rule(cls.include_category, cls.include_template)

		cls.item_tax_template = frappe.get_doc(
			{
				"doctype": "Item Tax Template",
				"title": f"_SFA Item PPN {cls.suffix}",
				"company": cls.company,
				"taxes": [{"tax_type": cls.ppn_account, "tax_rate": 11}],
			}
		)
		cls.item_tax_template.insert()
		cls.item_tax_template_name = cls.item_tax_template.name

		cls.item_exclude = cls._create_item("EXCLUDE", 10000)
		cls.item_include = cls._create_item("INCLUDE", 11100)
		cls.item_item_tax = cls._create_item(
			"ITEMTAX", 10000, item_tax_template=cls.item_tax_template_name
		)
		for item_code in (cls.item_exclude, cls.item_include, cls.item_item_tax):
			cls._make_stock_receipt(cls.wh_main, item_code, 50)
		for item_code in (cls.item_exclude, cls.item_include):
			cls._make_stock_receipt(cls.wh_vehicle, item_code, 30)

		cls.user_tax_canvasser = cls._make_user("taxcv", ["Sales User", "Canvasser"])
		cls.emp_tax_canvasser = cls._make_employee("taxcv", cls.user_tax_canvasser)
		cls.sp_tax_canvasser = cls._make_sales_person(
			f"_Test SFA SP taxcv {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_tax_canvasser,
		)
		for allow, value in (
			("Territory", cls.territory_a),
			("Sales Person", cls.sp_tax_canvasser),
			("Warehouse", cls.wh_main),
			("Warehouse", cls.wh_vehicle),
		):
			cls._add_user_permission(cls.user_tax_canvasser, allow, value)
		cls._add_user_permission(cls.user_sales1, "Warehouse", cls.wh_main)
		cls.user_tax_stock = cls._make_user("taxstock", ["Stock User"])
		cls._add_user_permission(cls.user_tax_stock, "Warehouse", cls.wh_main)
		cls._add_user_permission(cls.user_tax_stock, "Warehouse", cls.wh_vehicle)

		cls.customer_exclude = cls._create_customer(
			"TAXEXCL", cls.sp_sales1, tax_category=cls.exclude_category
		)
		cls.customer_include = cls._create_customer(
			"TAXINCL", cls.sp_sales1, tax_category=cls.include_category
		)
		cls.customer_no_tax = cls._create_customer("TAXFREE", cls.sp_sales1)
		cls.customer_credit = cls._create_customer(
			"TAXCREDIT", cls.sp_sales1, tax_category=cls.exclude_category
		)
		cls.customer_split = cls._create_customer(
			"TAXSPLIT", cls.sp_sales1, tax_category=cls.exclude_category
		)
		cls.customer_item_tax = cls._create_customer("TAXITEM", cls.sp_sales1)
		cls.customer_canvass_exclude = cls._create_customer(
			"TAXCVEXCL", cls.sp_tax_canvasser, tax_category=cls.exclude_category
		)
		cls.customer_canvass_include = cls._create_customer(
			"TAXCVINCL", cls.sp_tax_canvasser, tax_category=cls.include_category
		)
		cls.customer_canvass_no_tax = cls._create_customer(
			"TAXCVFREE", cls.sp_tax_canvasser
		)

	@classmethod
	def _find_tax_account(cls):
		rows = frappe.get_all(
			"Sales Taxes and Charges",
			filters={
				"parenttype": "Sales Taxes and Charges Template",
				"account_head": ["like", "%PPN%"],
			},
			fields=["account_head"],
			limit=1,
		)
		if rows:
			return rows[0].account_head
		account = frappe.db.get_value(
			"Account",
			{"company": cls.company, "account_type": "Tax", "is_group": 0},
			"name",
		)
		if not account:
			frappe.throw(f"PPN account not found for company {cls.company}")
		return account

	@classmethod
	def _create_tax_category(cls, label):
		title = f"_SFA TAX {label} {cls.suffix}"
		doc = frappe.get_doc({"doctype": "Tax Category", "title": title})
		doc.insert()
		return doc.name

	@classmethod
	def _create_tax_template(cls, label, included_in_print_rate=0):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Taxes and Charges Template",
				"title": f"_SFA PPN {label} {cls.suffix}",
				"company": cls.company,
				"is_default": 0,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": cls.ppn_account,
						"description": "PPN 11%",
						"rate": 11,
						"included_in_print_rate": included_in_print_rate,
						"cost_center": cls.cost_center,
					}
				],
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _create_tax_rule(cls, tax_category, template):
		doc = frappe.get_doc(
			{
				"doctype": "Tax Rule",
				"tax_type": "Sales",
				"company": cls.company,
				"tax_category": tax_category,
				"sales_tax_template": template,
				"priority": 1,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _create_warehouse(cls, label, vehicle=False):
		payload = {
			"doctype": "Warehouse",
			"warehouse_name": f"_Test SFA TAXWH {label} {cls.suffix}",
			"company": cls.company,
		}
		if vehicle:
			payload["warehouse_type"] = "Vehicle"
		doc = frappe.get_doc(payload)
		doc.insert()
		return doc.name

	@classmethod
	def _create_item(cls, label, rate, item_tax_template=None):
		item_code = f"_TEST-SFA-TAX-{label}-{cls.suffix}"
		payload = {
			"doctype": "Item",
			"item_code": item_code,
			"item_name": f"_Test SFA Tax Item {label} {cls.suffix}",
			"item_group": cls.item_group,
			"stock_uom": "Nos",
			"is_stock_item": 1,
			"is_sales_item": 1,
			"item_defaults": [
				{
					"company": cls.company,
					"income_account": cls.income_account,
					"expense_account": cls.expense_account,
				}
			],
		}
		if item_tax_template:
			payload["taxes"] = [{"item_tax_template": item_tax_template}]
		item = frappe.get_doc(payload)
		item.insert()
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": item_code,
				"price_list": "Standard Selling",
				"price_list_rate": rate,
				"uom": "Nos",
				"currency": cls.company_currency,
				"valid_from": cls.today,
			}
		).insert()
		return item_code

	@classmethod
	def _make_stock_receipt(cls, warehouse, item_code, qty):
		doc = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"purpose": "Material Receipt",
				"company": cls.company,
				"to_warehouse": warehouse,
				"items": [
					{
						"item_code": item_code,
						"qty": qty,
						"uom": "Nos",
						"conversion_factor": 1,
						"t_warehouse": warehouse,
						"basic_rate": 5000,
					}
				],
			}
		)
		doc.insert()
		doc.submit()
		cls.stock_entries.append(doc.name)

	@classmethod
	def _create_customer(cls, tag, sales_person, tax_category=None):
		name = cls._make_customer(
			tag, cls.territory_a, sales_person, lat=-5.1400, lng=119.4300
		)
		if tax_category:
			frappe.db.set_value("Customer", name, "tax_category", tax_category)
		return name

	@classmethod
	def _cleanup_tax_data(cls):
		frappe.set_user("Administrator")
		try:
			customers = [
				cls.customer_exclude,
				cls.customer_include,
				cls.customer_no_tax,
				cls.customer_credit,
				cls.customer_split,
				cls.customer_item_tax,
				cls.customer_canvass_exclude,
				cls.customer_canvass_include,
				cls.customer_canvass_no_tax,
			]
			for doctype in ("Payment Entry", "Sales Invoice", "Sales Order"):
				for name in frappe.get_all(
					doctype, filters={"customer": ["in", customers]}, pluck="name"
				):
					try:
						doc = frappe.get_doc(doctype, name)
						if doc.docstatus == 1:
							doc.cancel()
						frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
					except Exception:
						pass
			for name in frappe.get_all(
				"Canvass Session", filters={"user": cls.user_tax_canvasser}, pluck="name"
			):
				try:
					frappe.delete_doc("Canvass Session", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for name in cls.stock_entries:
				try:
					doc = frappe.get_doc("Stock Entry", name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Stock Entry", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for item_code in (cls.item_exclude, cls.item_include, cls.item_item_tax):
				for name in frappe.get_all(
					"Item Price", filters={"item_code": item_code}, pluck="name"
				):
					try:
						frappe.delete_doc("Item Price", name, ignore_permissions=True, force=True)
					except Exception:
						pass
				if frappe.db.exists("Item", item_code):
					try:
						frappe.delete_doc("Item", item_code, ignore_permissions=True, force=True)
					except Exception:
						pass
			for name in customers:
				if frappe.db.exists("Customer", name):
					try:
						frappe.delete_doc("Customer", name, ignore_permissions=True, force=True)
					except Exception:
						pass
			for doctype, names in (
				("Item Tax Template", [cls.item_tax_template_name]),
				(
					"Tax Rule",
					frappe.get_all(
						"Tax Rule",
						filters={"tax_category": ["in", [cls.exclude_category, cls.include_category]]},
						pluck="name",
					),
				),
				("Tax Category", [cls.exclude_category, cls.include_category]),
				("Sales Taxes and Charges Template", [cls.exclude_template, cls.include_template]),
			):
				for name in names:
					try:
						frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
					except Exception:
						pass
			for warehouse in (cls.wh_main, cls.wh_vehicle):
				if frappe.db.exists("Warehouse", warehouse):
					try:
						frappe.delete_doc("Warehouse", warehouse, ignore_permissions=True, force=True)
					except Exception:
						pass
			for name, is_default in cls._default_templates.items():
				try:
					frappe.db.set_value(
						"Sales Taxes and Charges Template",
						name,
						"is_default",
						is_default,
						update_modified=False,
					)
				except Exception:
					pass
		except Exception:
			pass

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self._savepoint = f"tax_{uuid.uuid4().hex[:8]}"
		frappe.db.savepoint(self._savepoint)

	def tearDown(self):
		frappe.set_user("Administrator")
		try:
			frappe.db.rollback(save_point=self._savepoint)
		except Exception:
			pass
		super().tearDown()

	def _order(self, customer, item_code, qty=2, user=None, **overrides):
		frappe.set_user(user or self.user_sales1)
		payload = {
			"uuid": str(uuid.uuid4()),
			"customer": customer,
			"items": [{"item_code": item_code, "qty": qty, "uom": "Nos"}],
		}
		payload.update(overrides)
		return order_api.create_draft(**payload)

	def _open_session(self):
		frappe.set_user(self.user_tax_canvasser)
		return canvass_api.session_open(
			uuid=str(uuid.uuid4()),
			vehicle_warehouse=self.wh_vehicle,
			opening_cash=0,
			session_date=self.today,
		)["data"]["session"]["name"]

	def _invoice(self, session, customer, item_code, qty=2, **overrides):
		frappe.set_user(self.user_tax_canvasser)
		payload = {
			"uuid": str(uuid.uuid4()),
			"customer": customer,
			"items": [{"item_code": item_code, "qty": qty, "uom": "Nos"}],
			"session": session,
		}
		payload.update(overrides)
		return canvass_api.invoice(**payload)

	def _set_settings(self, **values):
		frappe.set_user("Administrator")
		doc = frappe.get_single("SFA Settings")
		for key, value in values.items():
			doc.set(key, value)
		doc.save()

	def test_sales_order_exclude_include_no_tax_and_ignores_client_tax(self):
		exclude = self._order(self.customer_exclude, self.item_exclude, qty=2)
		self.assertEqual(exclude["status"], "success")
		order = exclude["data"]["order"]
		self.assertAlmostEqual(order["net_total"], 20000.0, places=2)
		self.assertAlmostEqual(order["total_taxes_and_charges"], 2200.0, places=2)
		self.assertAlmostEqual(order["grand_total"], 22200.0, places=2)
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Sales Order", order["name"])
		self.assertEqual(doc.tax_category, self.exclude_category)
		self.assertEqual(doc.taxes_and_charges, self.exclude_template)
		self.assertEqual(len(doc.taxes), 1)
		self.assertEqual(doc.taxes[0].account_head, self.ppn_account)
		self.assertAlmostEqual(flt(doc.taxes[0].rate), 11.0, places=2)
		self.assertEqual(doc.taxes[0].included_in_print_rate, 0)
		self.assertAlmostEqual(flt(doc.taxes[0].tax_amount), 2200.0, places=2)

		include = self._order(self.customer_include, self.item_include, qty=1)
		self.assertEqual(include["status"], "success")
		included = include["data"]["order"]
		self.assertAlmostEqual(included["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(included["total_taxes_and_charges"], 1100.0, places=2)
		self.assertAlmostEqual(included["grand_total"], 11100.0, places=2)
		frappe.set_user("Administrator")
		inc_doc = frappe.get_doc("Sales Order", included["name"])
		self.assertEqual(inc_doc.taxes_and_charges, self.include_template)
		self.assertEqual(inc_doc.taxes[0].included_in_print_rate, 1)
		self.assertAlmostEqual(flt(inc_doc.items[0].rate), 11100.0, places=2)
		self.assertAlmostEqual(flt(inc_doc.items[0].net_rate), 10000.0, places=2)

		no_tax = self._order(self.customer_no_tax, self.item_exclude, qty=1)
		self.assertEqual(no_tax["status"], "success")
		plain = no_tax["data"]["order"]
		self.assertAlmostEqual(plain["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(plain["total_taxes_and_charges"], 0.0, places=2)
		self.assertAlmostEqual(plain["grand_total"], 10000.0, places=2)
		frappe.set_user("Administrator")
		plain_doc = frappe.get_doc("Sales Order", plain["name"])
		self.assertEqual(len(plain_doc.taxes), 0)

		override = self._order(
			self.customer_exclude,
			self.item_exclude,
			qty=1,
			tax_category="TAX-FREE",
			taxes_and_charges="Bogus Template",
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": self.ppn_account,
					"description": "Client override",
					"rate": 50,
				}
			],
			total_taxes_and_charges=999999,
			grand_total=999999,
		)
		self.assertEqual(override["status"], "success")
		overridden = override["data"]["order"]
		self.assertAlmostEqual(overridden["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(overridden["total_taxes_and_charges"], 1100.0, places=2)
		self.assertAlmostEqual(overridden["grand_total"], 11100.0, places=2)
		frappe.set_user("Administrator")
		over_doc = frappe.get_doc("Sales Order", overridden["name"])
		self.assertEqual(over_doc.tax_category, self.exclude_category)
		self.assertEqual(len(over_doc.taxes), 1)
		self.assertAlmostEqual(flt(over_doc.taxes[0].rate), 11.0, places=2)

	def test_sales_order_update_recomputes_tax_and_ignores_client_tax(self):
		created = self._order(self.customer_exclude, self.item_exclude, qty=1)
		name = created["data"]["order"]["name"]
		self.assertAlmostEqual(created["data"]["order"]["grand_total"], 11100.0, places=2)

		frappe.set_user(self.user_sales1)
		updated = order_api.update_draft(
			name=name,
			items=[{"item_code": self.item_exclude, "qty": 2, "uom": "Nos"}],
			taxes_and_charges="Bogus Template",
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": self.ppn_account,
					"description": "Client override",
					"rate": 50,
				}
			],
		)
		self.assertEqual(updated["status"], "success")
		order = updated["data"]["order"]
		self.assertAlmostEqual(order["net_total"], 20000.0, places=2)
		self.assertAlmostEqual(order["total_taxes_and_charges"], 2200.0, places=2)
		self.assertAlmostEqual(order["grand_total"], 22200.0, places=2)

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Sales Order", name)
		self.assertEqual(doc.taxes_and_charges, self.exclude_template)
		self.assertAlmostEqual(flt(doc.total_taxes_and_charges), 2200.0, places=2)

	def test_default_template_and_item_tax_template(self):
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Sales Taxes and Charges Template",
			self.exclude_template,
			"is_default",
			1,
			update_modified=False,
		)
		try:
			default_order = self._order(self.customer_no_tax, self.item_exclude, qty=1)
		finally:
			frappe.db.set_value(
				"Sales Taxes and Charges Template",
				self.exclude_template,
				"is_default",
				0,
				update_modified=False,
			)
		self.assertEqual(default_order["status"], "success")
		order = default_order["data"]["order"]
		self.assertAlmostEqual(order["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(order["total_taxes_and_charges"], 1100.0, places=2)
		self.assertAlmostEqual(order["grand_total"], 11100.0, places=2)

		item_tax_order = self._order(self.customer_item_tax, self.item_item_tax, qty=1)
		self.assertEqual(item_tax_order["status"], "success")
		item_order = item_tax_order["data"]["order"]
		self.assertAlmostEqual(item_order["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(item_order["total_taxes_and_charges"], 1100.0, places=2)
		self.assertAlmostEqual(item_order["grand_total"], 11100.0, places=2)
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Sales Order", item_order["name"])
		self.assertEqual(doc.items[0].item_tax_template, self.item_tax_template_name)
		self.assertEqual(len(doc.taxes), 1)
		self.assertEqual(doc.taxes[0].account_head, self.ppn_account)
		self.assertEqual(doc.taxes[0].set_by_item_tax_template, 1)

	def test_credit_limit_and_split_invoice_use_post_tax_total(self):
		self._set_settings(credit_limit_action="Block", overdue_invoice_action="Warn")
		customer = frappe.get_doc("Customer", self.customer_credit)
		customer.append("credit_limits", {"company": self.company, "credit_limit": 21000})
		customer.save()
		with self.assertRaises(frappe.ValidationError):
			self._order(self.customer_credit, self.item_exclude, qty=2)
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.count(
				"Sales Order",
				{"customer": self.customer_credit, "custom_sfa_uuid": ["is", "set"]},
			),
			0,
		)

		self._set_settings(
			credit_limit_action="Warn",
			overdue_invoice_action="Warn",
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=41000,
		)
		first = self._order(self.customer_split, self.item_exclude, qty=2)
		self.assertEqual(first["status"], "success")
		self.assertAlmostEqual(first["data"]["order"]["grand_total"], 22200.0, places=2)
		second = self._order(self.customer_split, self.item_exclude, qty=2)
		self.assertEqual(second["status"], "success")
		second_order = second["data"]["order"]
		self.assertEqual(second_order["custom_sfa_split_invoice_flag"], 1)
		self.assertEqual(second_order["custom_sfa_split_invoice_count"], 2)
		self.assertAlmostEqual(
			second_order["custom_sfa_split_invoice_total"], 44400.0, places=2
		)
		self.assertAlmostEqual(second_order["grand_total"], 22200.0, places=2)

	def test_canvass_invoice_exclude_include_no_tax_and_ignores_client_tax(self):
		session = self._open_session()
		exclude = self._invoice(
			session,
			self.customer_canvass_exclude,
			self.item_exclude,
			qty=2,
			tax_category="TAX-FREE",
			taxes_and_charges="Bogus Template",
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": self.ppn_account,
					"description": "Client override",
					"rate": 50,
				}
			],
		)
		self.assertEqual(exclude["status"], "success")
		invoice = exclude["data"]["invoice"]
		self.assertAlmostEqual(invoice["net_total"], 20000.0, places=2)
		self.assertAlmostEqual(invoice["total_taxes_and_charges"], 2200.0, places=2)
		self.assertAlmostEqual(invoice["grand_total"], 22200.0, places=2)
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Sales Invoice", invoice["name"])
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.tax_category, self.exclude_category)
		self.assertEqual(doc.taxes_and_charges, self.exclude_template)
		self.assertEqual(len(doc.taxes), 1)
		self.assertAlmostEqual(flt(doc.taxes[0].rate), 11.0, places=2)
		self.assertAlmostEqual(flt(doc.taxes[0].tax_amount), 2200.0, places=2)

		include = self._invoice(
			session, self.customer_canvass_include, self.item_include, qty=1
		)
		self.assertEqual(include["status"], "success")
		inc = include["data"]["invoice"]
		self.assertAlmostEqual(inc["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(inc["total_taxes_and_charges"], 1100.0, places=2)
		self.assertAlmostEqual(inc["grand_total"], 11100.0, places=2)
		frappe.set_user("Administrator")
		inc_doc = frappe.get_doc("Sales Invoice", inc["name"])
		self.assertEqual(inc_doc.taxes[0].included_in_print_rate, 1)
		self.assertAlmostEqual(flt(inc_doc.items[0].rate), 11100.0, places=2)
		self.assertAlmostEqual(flt(inc_doc.items[0].net_rate), 10000.0, places=2)

		no_tax = self._invoice(
			session, self.customer_canvass_no_tax, self.item_exclude, qty=1
		)
		self.assertEqual(no_tax["status"], "success")
		plain = no_tax["data"]["invoice"]
		self.assertAlmostEqual(plain["net_total"], 10000.0, places=2)
		self.assertAlmostEqual(plain["total_taxes_and_charges"], 0.0, places=2)
		self.assertAlmostEqual(plain["grand_total"], 10000.0, places=2)
		frappe.set_user("Administrator")
		plain_doc = frappe.get_doc("Sales Invoice", plain["name"])
		self.assertEqual(len(plain_doc.taxes), 0)

	def test_canvass_return_follows_original_invoice_taxes(self):
		session = self._open_session()
		original = self._invoice(
			session, self.customer_canvass_exclude, self.item_exclude, qty=3
		)["data"]["invoice"]
		self.assertAlmostEqual(original["net_total"], 30000.0, places=2)
		self.assertAlmostEqual(original["total_taxes_and_charges"], 3300.0, places=2)
		self.assertAlmostEqual(original["grand_total"], 33300.0, places=2)

		frappe.set_user("Administrator")
		frappe.db.set_value("Customer", self.customer_canvass_exclude, "tax_category", None)
		original_modified = frappe.db.get_value("Sales Invoice", original["name"], "modified")

		frappe.set_user(self.user_tax_canvasser)
		returned = canvass_api.create_return(
			uuid=str(uuid.uuid4()),
			return_against=original["name"],
			items=[{"item_code": self.item_exclude, "qty": 1, "uom": "Nos"}],
			session=session,
			tax_category="TAX-FREE",
			taxes_and_charges="Bogus Template",
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": self.ppn_account,
					"description": "Client override",
					"rate": 50,
				}
			],
		)
		self.assertEqual(returned["status"], "success")
		ret = returned["data"]["invoice"]
		self.assertEqual(ret["is_return"], 1)
		self.assertAlmostEqual(ret["net_total"], -10000.0, places=2)
		self.assertAlmostEqual(ret["total_taxes_and_charges"], -1100.0, places=2)
		self.assertAlmostEqual(ret["grand_total"], -11100.0, places=2)
		frappe.set_user("Administrator")
		ret_doc = frappe.get_doc("Sales Invoice", ret["name"])
		self.assertEqual(ret_doc.taxes_and_charges, self.exclude_template)
		self.assertEqual(len(ret_doc.taxes), 1)
		self.assertEqual(ret_doc.taxes[0].account_head, self.ppn_account)
		self.assertAlmostEqual(flt(ret_doc.taxes[0].rate), 11.0, places=2)
		self.assertAlmostEqual(flt(ret_doc.taxes[0].tax_amount), -1100.0, places=2)
		orig_doc = frappe.get_doc("Sales Invoice", original["name"])
		self.assertAlmostEqual(flt(orig_doc.net_total), 30000.0, places=2)
		self.assertAlmostEqual(flt(orig_doc.total_taxes_and_charges), 3300.0, places=2)
		self.assertAlmostEqual(flt(orig_doc.grand_total), 33300.0, places=2)
		self.assertEqual(orig_doc.modified, original_modified)

	def test_sync_push_ignores_client_tax_for_order_and_invoice(self):
		frappe.set_user(self.user_sales1)
		order_uuid = str(uuid.uuid4())
		order_result = sync_api.push(
			operations=[
				{
					"op_uuid": order_uuid,
					"type": "sales_order",
					**sync_owner_fields(),
					"payload": {
						"uuid": order_uuid,
						"customer": self.customer_exclude,
						"items": [{"item_code": self.item_exclude, "qty": 2, "uom": "Nos"}],
						"tax_category": "TAX-FREE",
						"taxes_and_charges": "Bogus Template",
						"taxes": [
							{
								"charge_type": "On Net Total",
								"account_head": self.ppn_account,
								"description": "Client override",
								"rate": 50,
							}
						],
					},
				}
			]
		)["data"]["results"][0]
		self.assertEqual(order_result["status"], "success")
		order = order_result["data"]["order"]
		self.assertAlmostEqual(order["net_total"], 20000.0, places=2)
		self.assertAlmostEqual(order["total_taxes_and_charges"], 2200.0, places=2)
		self.assertAlmostEqual(order["grand_total"], 22200.0, places=2)

		session = self._open_session()
		frappe.set_user(self.user_tax_canvasser)
		invoice_uuid = str(uuid.uuid4())
		invoice_result = sync_api.push(
			operations=[
				{
					"op_uuid": invoice_uuid,
					"type": "canvass_invoice",
					**sync_owner_fields(),
					"payload": {
						"uuid": invoice_uuid,
						"customer": self.customer_canvass_exclude,
						"session": session,
						"items": [{"item_code": self.item_exclude, "qty": 2, "uom": "Nos"}],
						"tax_category": "TAX-FREE",
						"taxes_and_charges": "Bogus Template",
						"taxes": [
							{
								"charge_type": "On Net Total",
								"account_head": self.ppn_account,
								"description": "Client override",
								"rate": 50,
							}
						],
					},
				}
			]
		)["data"]["results"][0]
		self.assertEqual(invoice_result["status"], "success")
		invoice = invoice_result["data"]["invoice"]
		self.assertAlmostEqual(invoice["net_total"], 20000.0, places=2)
		self.assertAlmostEqual(invoice["total_taxes_and_charges"], 2200.0, places=2)
		self.assertAlmostEqual(invoice["grand_total"], 22200.0, places=2)
