import uuid
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import (
	add_days,
	flt,
	get_datetime,
	get_system_timezone,
	getdate,
	now_datetime,
	nowdate,
)

from sfa_mobile.api.v1 import order as order_api
from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import stock as stock_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.api.v1 import visit as visit_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields


class SFAStage3TestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._create_stage3_data()
		cls.addClassCleanup(cls._cleanup_stage3_data)

	@classmethod
	def _create_stage3_data(cls):
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.wh_a = cls._create_warehouse("A")
		cls.wh_b = cls._create_warehouse("B")
		cls.stock_entries = []
		cls.item_code = f"_TEST-SFA-ITEM-{cls.suffix}"
		cls.barcode = cls._make_ean13("899" + str(int(cls.suffix, 16)).zfill(9))
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.item_code,
				"item_name": f"_Test SFA Item {cls.suffix}",
				"item_group": cls.item_group,
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"is_sales_item": 1,
				"uoms": [{"uom": "Box", "conversion_factor": 12}],
				"barcodes": [
					{"barcode": cls.barcode, "barcode_type": "EAN", "uom": "Nos"}
				],
			}
		)
		item.insert()
		cls.item_name = item.name
		cls._make_stock_entry(cls.wh_a, 10)
		cls._make_stock_entry(cls.wh_b, 3)
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": cls.item_code,
				"price_list": "Standard Selling",
				"price_list_rate": 10000,
				"uom": "Nos",
				"currency": cls.company_currency,
				"valid_from": nowdate(),
			}
		).insert()
		cls.pricing_rule = frappe.get_doc(
			{
				"doctype": "Pricing Rule",
				"title": f"_Test SFA Promo {cls.suffix}",
				"rule_description": "Diskon 10% min 5 Nos",
				"apply_on": "Item Code",
				"items": [{"item_code": cls.item_code}],
				"price_or_product_discount": "Price",
				"rate_or_discount": "Discount Percentage",
				"discount_percentage": 10,
				"min_qty": 5,
				"selling": 1,
				"company": cls.company,
				"currency": cls.company_currency,
				"valid_from": nowdate(),
				"valid_upto": add_days(nowdate(), 30),
			}
		).insert()
		cls.pricing_rule_name = cls.pricing_rule.name
		customer = frappe.get_doc("Customer", cls.customer_a1)
		customer.append(
			"credit_limits",
			{"company": cls.company, "credit_limit": 50000},
		)
		customer.save()
		for user in (cls.user_sales1, cls.user_sales2, cls.user_manager_a):
			cls._add_user_permission(user, "Warehouse", cls.wh_a)
		cls._add_user_permission(cls.user_sales1, "Warehouse", cls.wh_b)
		cls._add_user_permission(cls.user_sales_b, "Warehouse", cls.wh_b)
		cls.user_manager_b = cls._make_user("manager_b", ["Sales Manager"])
		cls._add_user_permission(cls.user_manager_b, "Sales Person", cls.sp_manager_b)

	@classmethod
	def _make_ean13(cls, prefix12):
		total = 0
		for idx, char in enumerate(prefix12):
			digit = int(char)
			total += digit if idx % 2 == 0 else digit * 3
		check = (10 - total % 10) % 10
		return f"{prefix12}{check}"

	@classmethod
	def _create_warehouse(cls, label):
		name = f"_Test SFA WH {label} {cls.suffix} - {frappe.get_cached_value('Company', cls.company, 'abbr')}"
		if frappe.db.exists("Warehouse", name):
			return name
		doc = frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": f"_Test SFA WH {label} {cls.suffix}",
				"company": cls.company,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_stock_entry(cls, warehouse, qty):
		doc = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"purpose": "Material Receipt",
				"company": cls.company,
				"to_warehouse": warehouse,
				"items": [
					{
						"item_code": cls.item_code,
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
		return doc.name

	@classmethod
	def _cleanup_stage3_data(cls):
		frappe.set_user("Administrator")
		try:
			for name in frappe.get_all(
				"Sales Team",
				filters={
					"parenttype": "Sales Order",
					"sales_person": ["in", [cls.sp_sales1, cls.sp_sales2, cls.sp_sales_b]],
				},
				pluck="parent",
			):
				try:
					doc = frappe.get_doc("Sales Order", name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Sales Order", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for doctype, names in (
				("Item Price", frappe.get_all("Item Price", filters={"item_code": cls.item_code}, pluck="name")),
				("Pricing Rule", [cls.pricing_rule_name]),
				("Stock Entry", cls.stock_entries),
			):
				for name in names:
					try:
						doc = frappe.get_doc(doctype, name)
						if doc.docstatus == 1:
							doc.cancel()
						frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
					except Exception:
						pass
			if frappe.db.exists("Item", cls.item_code):
				try:
					frappe.delete_doc("Item", cls.item_code, ignore_permissions=True, force=True)
				except Exception:
					pass
			for wh in (cls.wh_a, cls.wh_b):
				if wh and frappe.db.exists("Warehouse", wh):
					try:
						frappe.delete_doc("Warehouse", wh, ignore_permissions=True, force=True)
					except Exception:
						pass
			for name in frappe.get_all(
				"User Permission",
				filters={"allow": "Warehouse", "user": ["in", [cls.user_sales1, cls.user_sales2, cls.user_sales_b, cls.user_manager_a]]},
				pluck="name",
			):
				try:
					frappe.delete_doc("User Permission", name, ignore_permissions=True, force=True)
				except Exception:
					pass
		except Exception:
			pass

	def _draft_payload(self, **overrides):
		payload = {
			"uuid": str(uuid.uuid4()),
			"customer": self.customer_a1,
			"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
		}
		payload.update(overrides)
		return payload


class TestStockApi(SFAStage3TestCase):
	def test_stock_active_only_and_disabled_flag(self):
		frappe.set_user(self.user_sales1)
		active = stock_api.search_items(
			search=self.item_code.lower(), customer=self.customer_a1
		)["data"]
		self.assertEqual(active["count"], 1)
		self.assertEqual(active["items"][0]["disabled"], 0)

		frappe.set_user("Administrator")
		item = frappe.get_doc("Item", self.item_code)
		item.disabled = 1
		item.save()
		try:
			frappe.set_user(self.user_sales1)
			hidden = stock_api.search_items(
				search=self.item_code, customer=self.customer_a1
			)["data"]
			self.assertEqual(hidden["count"], 0)

			all_items = stock_api.search_items(
				search=self.item_code.lower(),
				customer=self.customer_a1,
				active_only=0,
			)["data"]
			self.assertEqual(all_items["count"], 1)
			self.assertEqual(all_items["items"][0]["disabled"], 1)

			by_name = stock_api.search_items(
				search=f"test sfa item {self.suffix}",
				customer=self.customer_a1,
				active_only=0,
			)["data"]
			self.assertEqual(by_name["count"], 1)

			by_barcode = stock_api.search_items(
				barcode=self.barcode,
				customer=self.customer_a1,
				active_only=0,
			)["data"]
			self.assertEqual(by_barcode["count"], 1)
			self.assertEqual(by_barcode["items"][0]["disabled"], 1)

			with self.assertRaises(frappe.DoesNotExistError):
				stock_api.item_detail(self.item_code, customer=self.customer_a1)
			detail = stock_api.item_detail(
				self.item_code,
				customer=self.customer_a1,
				active_only=0,
			)["data"]["item"]
			self.assertEqual(detail["item_code"], self.item_code)
			self.assertEqual(detail["disabled"], 1)
		finally:
			frappe.set_user("Administrator")
			item.reload()
			item.disabled = 0
			item.save()

	def test_stock_search_matches_bin_and_scope(self):
		frappe.set_user(self.user_sales1)
		res = stock_api.search_items(search=self.item_code, customer=self.customer_a1)
		data = res["data"]
		self.assertEqual(data["count"], 1)
		item = data["items"][0]
		self.assertEqual(item["item_code"], self.item_code)
		wh_names = {row["warehouse"] for row in item["stock"]["by_warehouse"]}
		self.assertEqual(wh_names, {self.wh_a, self.wh_b})
		self.assertAlmostEqual(item["stock"]["actual_qty"], 13.0)
		self.assertAlmostEqual(item["stock"]["available_qty"], 13.0)

		bin_a = frappe.db.get_value(
			"Bin",
			{"item_code": self.item_code, "warehouse": self.wh_a},
			["actual_qty", "reserved_qty", "projected_qty"],
			as_dict=True,
		)
		wh_a = next(row for row in item["stock"]["by_warehouse"] if row["warehouse"] == self.wh_a)
		self.assertAlmostEqual(wh_a["actual_qty"], flt(bin_a.actual_qty))
		self.assertAlmostEqual(wh_a["reserved_qty"], flt(bin_a.reserved_qty))
		self.assertAlmostEqual(
			wh_a["available_qty"], flt(bin_a.actual_qty) - flt(bin_a.reserved_qty)
		)
		self.assertAlmostEqual(wh_a["projected_qty"], flt(bin_a.projected_qty))

		self.assertAlmostEqual(item["price"]["price_list_rate"], 10000.0)
		self.assertAlmostEqual(item["price"]["rate"], 10000.0)
		self.assertEqual(item["price"]["price_list"], "Standard Selling")
		self.assertEqual(item["price"]["currency"], self.company_currency)
		self.assertTrue(
			any(row["uom"] == "Box" and flt(row["conversion_factor"]) == 12 for row in item["uoms"])
		)
		self.assertEqual(item["barcodes"][0]["barcode"], self.barcode)

		by_barcode = stock_api.search_items(barcode=self.barcode, customer=self.customer_a1)["data"]
		self.assertEqual(by_barcode["count"], 1)
		self.assertEqual(by_barcode["items"][0]["item_code"], self.item_code)

		frappe.set_user(self.user_sales2)
		data2 = stock_api.search_items(search=self.item_code, customer=self.customer_sales2)["data"]
		wh_names2 = {row["warehouse"] for row in data2["items"][0]["stock"]["by_warehouse"]}
		self.assertEqual(wh_names2, {self.wh_a})
		with self.assertRaises(frappe.PermissionError):
			stock_api.search_items(
				search=self.item_code, customer=self.customer_sales2, warehouse=self.wh_b
			)

		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.PermissionError):
			stock_api.search_items(search=self.item_code)

	def test_promo_and_uom_conversion(self):
		frappe.set_user(self.user_sales1)
		no_promo = stock_api.search_items(
			search=self.item_code, customer=self.customer_a1, qty=2
		)["data"]["items"][0]
		self.assertAlmostEqual(no_promo["price"]["rate"], 10000.0)
		self.assertFalse(no_promo["promo"]["has_promo"])

		promo = stock_api.search_items(
			search=self.item_code, customer=self.customer_a1, qty=5
		)["data"]["items"][0]
		self.assertAlmostEqual(promo["price"]["discount_percentage"], 10.0)
		self.assertAlmostEqual(promo["price"]["discount_amount"], 1000.0)
		self.assertAlmostEqual(promo["price"]["rate"], 9000.0)
		self.assertTrue(promo["promo"]["has_promo"])
		rule_names = {rule["name"] for rule in promo["promo"]["rules"]}
		self.assertIn(self.pricing_rule_name, rule_names)
		rule = next(r for r in promo["promo"]["rules"] if r["name"] == self.pricing_rule_name)
		self.assertEqual(rule["title"], f"_Test SFA Promo {self.suffix}")
		self.assertEqual(rule["description"], "Diskon 10% min 5 Nos")

		box = stock_api.search_items(
			search=self.item_code, customer=self.customer_a1, qty=2, uom="Box"
		)["data"]["items"][0]
		self.assertEqual(box["price"]["uom"], "Box")
		self.assertAlmostEqual(box["price"]["conversion_factor"], 12.0)
		self.assertAlmostEqual(box["price"]["stock_qty"], 24.0)
		self.assertAlmostEqual(box["stock"]["available_qty"], 13.0)
		self.assertAlmostEqual(box["stock"]["available_in_uom"], 13.0 / 12)

		detail = stock_api.item_detail(
			self.item_code, customer=self.customer_a1, qty=5
		)["data"]
		self.assertEqual(detail["item"]["item_code"], self.item_code)
		self.assertAlmostEqual(detail["item"]["price"]["rate"], 9000.0)
		self.assertEqual(
			stock_api.availability(self.item_code, customer=self.customer_a1)["data"]["item"]["item_code"],
			self.item_code,
		)

	def test_outlet_credit_status(self):
		frappe.set_user(self.user_sales1)
		status = outlet_api.credit_status(self.customer_a1)["data"]
		self.assertAlmostEqual(status["credit_limit"], 50000.0)
		self.assertFalse(status["exceeded"])
		self.assertEqual(status["credit_limit_action"], "Warn")
		with self.assertRaises(frappe.PermissionError):
			outlet_api.credit_status(self.customer_b1)


class TestOrderApi(SFAStage3TestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Sales Team",
			filters={
				"parenttype": "Sales Order",
				"sales_person": [
					"in",
					[self.sp_sales1, self.sp_sales2, self.sp_sales_b],
				],
			},
			pluck="parent",
		):
			try:
				doc = frappe.get_doc("Sales Order", name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Sales Order", name, ignore_permissions=True, force=True)
			except Exception:
				pass

	def test_create_draft_server_pricing_and_warnings(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		res = order_api.create_draft(
			uuid=uid,
			customer=self.customer_a1,
			items=[
				{
					"item_code": self.item_code,
					"qty": 6,
					"uom": "Nos",
					"rate": 1,
					"discount_percentage": 90,
				}
			],
			client_created_at="2026-01-05 08:00:00",
		)
		self.assertEqual(res["status"], "success")
		data = res["data"]
		so = data["order"]
		self.assertEqual(so["docstatus"], 0)
		self.assertEqual(so["status"], "Draft")
		if frappe.get_meta("Sales Order").has_field("workflow_state"):
			self.assertEqual(so["workflow_state"], "Draf")
		self.assertEqual(so["custom_sfa_uuid"], uid)
		self.assertEqual(so["sales_person"], self.sp_sales1)
		self.assertEqual(so["customer"], self.customer_a1)
		self.assertEqual(so["set_warehouse"], self.wh_a)
		self.assertAlmostEqual(so["grand_total"], 54000.0)
		item = so["items"][0]
		self.assertAlmostEqual(item["rate"], 9000.0)
		self.assertAlmostEqual(item["price_list_rate"], 10000.0)
		self.assertAlmostEqual(item["discount_percentage"], 10.0)
		self.assertEqual(item["warehouse"], self.wh_a)
		types = {warning["code"] for warning in data["warnings"]}
		self.assertIn("credit_limit_exceeded", types)
		self.assertNotIn("insufficient_stock", types)
		credit_warning = next(w for w in data["warnings"] if w["code"] == "credit_limit_exceeded")
		self.assertAlmostEqual(credit_warning["credit_limit"], 50000.0)
		self.assertAlmostEqual(credit_warning["order_total"], 54000.0)

		bin_a = frappe.db.get_value(
			"Bin", {"item_code": self.item_code, "warehouse": self.wh_a}, "actual_qty"
		)
		self.assertAlmostEqual(flt(bin_a), 10.0)

		shortage = order_api.create_draft(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
			warehouse=self.wh_b,
		)
		self.assertEqual(shortage["status"], "success")
		codes = {warning["code"] for warning in shortage["data"]["warnings"]}
		self.assertIn("insufficient_stock", codes)
		self.assertAlmostEqual(shortage["data"]["order"]["grand_total"], 45000.0)
		stock_warning = next(
			w for w in shortage["data"]["warnings"] if w["code"] == "insufficient_stock"
		)
		self.assertEqual(stock_warning["warehouse"], self.wh_b)
		self.assertAlmostEqual(stock_warning["available_qty"], 3.0)
		self.assertAlmostEqual(stock_warning["shortage_qty"], 2.0)

	def test_create_draft_accepts_iso_client_created_at_with_timezone(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		res = order_api.create_draft(
			uuid=uid,
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			client_created_at="2026-12-29T21:39:43.150432+00:00",
		)
		self.assertEqual(res["status"], "success")
		expected = (
			get_datetime("2026-12-29T21:39:43.150432+00:00")
			.astimezone(ZoneInfo(get_system_timezone()))
			.replace(tzinfo=None)
		)
		stored = frappe.db.get_value(
			"Sales Order", res["data"]["order"]["name"], "custom_sfa_client_created_at"
		)
		self.assertEqual(stored, expected)

	def test_credit_block_and_store_visit_link(self):
		frappe.set_user("Administrator")
		settings = frappe.get_single("SFA Settings")
		old_action = settings.credit_limit_action
		settings.credit_limit_action = "Block"
		settings.save()
		try:
			frappe.set_user(self.user_sales1)
			uid = str(uuid.uuid4())
			with self.assertRaises(frappe.ValidationError):
				order_api.create_draft(
					uuid=uid,
					customer=self.customer_a1,
					items=[{"item_code": self.item_code, "qty": 6, "uom": "Nos"}],
				)
			self.assertFalse(
				frappe.db.exists("Sales Order", {"custom_sfa_uuid": uid})
			)
		finally:
			frappe.set_user("Administrator")
			settings.reload()
			settings.credit_limit_action = old_action
			settings.save()

		frappe.set_user(self.user_sales1)
		visit = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			accuracy=5,
			checkin_device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "selfie"),
		)["data"]
		created = order_api.create_draft(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			store_visit=visit["name"],
		)
		self.assertEqual(created["status"], "success")
		self.assertEqual(created["data"]["order"]["custom_sfa_store_visit"], visit["name"])

		from_uuid = order_api.create_draft(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			store_visit=visit["uuid"],
		)
		self.assertEqual(from_uuid["status"], "success")
		self.assertEqual(
			from_uuid["data"]["order"]["custom_sfa_store_visit"], visit["name"]
		)

		with self.assertRaises(frappe.ValidationError):
			order_api.create_draft(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a2,
				items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
				store_visit=visit["name"],
			)

	def test_disabled_item_rejected_for_order_and_sync_push(self):
		frappe.set_user(self.user_sales1)
		created = order_api.create_draft(**self._draft_payload())
		self.assertEqual(created["status"], "success")
		order_name = created["data"]["order"]["name"]

		frappe.set_user("Administrator")
		item = frappe.get_doc("Item", self.item_code)
		item.disabled = 1
		item.save()
		try:
			frappe.set_user(self.user_sales1)
			uid = str(uuid.uuid4())
			with self.assertRaises(frappe.ValidationError):
				order_api.create_draft(**self._draft_payload(uuid=uid))
			self.assertFalse(
				frappe.db.exists("Sales Order", {"custom_sfa_uuid": uid})
			)
			with self.assertRaises(frappe.ValidationError):
				order_api.update_draft(
					name=order_name,
					items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				)

			uid_create = str(uuid.uuid4())
			uid_update = str(uuid.uuid4())
			res = sync_api.push(
				operations=[
					{
						"op_uuid": uid_create,
						"type": "sales_order",
						**sync_owner_fields(),
						"payload": self._draft_payload(uuid=uid_create),
					},
					{
						"op_uuid": uid_update,
						"type": "sales_order_update",
						**sync_owner_fields(),
						"payload": {
							"name": order_name,
							"items": [
								{"item_code": self.item_code, "qty": 1, "uom": "Nos"}
							],
						},
					},
				]
			)["data"]
			by_uuid = {row["op_uuid"]: row for row in res["results"]}
			self.assertEqual(by_uuid[uid_create]["status"], "failed")
			self.assertIn("tidak dapat dijual", by_uuid[uid_create]["message"])
			self.assertEqual(by_uuid[uid_update]["status"], "failed")
			self.assertIn("tidak dapat dijual", by_uuid[uid_update]["message"])
		finally:
			frappe.set_user("Administrator")
			item.reload()
			item.disabled = 0
			item.save()

	def test_idempotency_conflict_and_update(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		payload = {
			"uuid": uid,
			"customer": self.customer_a1,
			"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
		}
		first = order_api.create_draft(**payload)
		self.assertEqual(first["status"], "success")
		name = first["data"]["order"]["name"]

		again = order_api.create_draft(**payload)
		self.assertEqual(again["status"], "exists")
		self.assertEqual(again["data"]["order"]["name"], name)
		self.assertEqual(
			frappe.db.count("Sales Order", {"custom_sfa_uuid": uid}), 1
		)

		conflict_res = order_api.create_draft(
			uuid=uid,
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 3, "uom": "Nos"}],
		)
		self.assertEqual(conflict_res["status"], "conflict")
		self.assertTrue(conflict_res["data"]["conflict"])
		self.assertEqual(conflict_res["data"]["order"]["name"], name)

		updated = order_api.update_draft(
			name=name,
			items=[{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
		)
		self.assertEqual(updated["status"], "success")
		self.assertAlmostEqual(updated["data"]["order"]["grand_total"], 45000.0)
		self.assertAlmostEqual(updated["data"]["order"]["items"][0]["rate"], 9000.0)

		stale = order_api.update_draft(
			name=name,
			items=[{"item_code": self.item_code, "qty": 6, "uom": "Nos"}],
			modified="2000-01-01 00:00:00.000000",
		)
		self.assertEqual(stale["status"], "conflict")
		self.assertEqual(stale["data"]["order"]["name"], name)

		frappe.set_user(self.user_sales2)
		with self.assertRaises(frappe.PermissionError):
			order_api.update_draft(
				name=name,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)

	def test_scope_submit_close_flow(self):
		frappe.set_user(self.user_sales1)
		created = order_api.create_draft(**self._draft_payload())
		self.assertEqual(created["status"], "success")
		name = created["data"]["order"]["name"]

		with self.assertRaises(frappe.PermissionError):
			order_api.submit(name)

		frappe.set_user(self.user_sales2)
		with self.assertRaises(frappe.PermissionError):
			order_api.detail(name)
		names2 = {row["name"] for row in order_api.list_orders(limit=100)["data"]}
		self.assertNotIn(name, names2)
		with self.assertRaises(frappe.PermissionError):
			order_api.create_draft(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a2,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)
		with self.assertRaises(frappe.PermissionError):
			order_api.create_draft(
				uuid=str(uuid.uuid4()),
				customer=self.customer_a1,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			order_api.create_draft(
				uuid=str(uuid.uuid4()),
				customer=self.customer_b1,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)
		# gudang di luar izin: user_sales_b hanya punya wh_b
		frappe.set_user(self.user_sales_b)
		with self.assertRaises(frappe.PermissionError):
			order_api.create_draft(
				uuid=str(uuid.uuid4()),
				customer=self.customer_b1,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				warehouse=self.wh_a,
			)

		frappe.set_user(self.user_manager_a)
		rows = order_api.list_orders(limit=100)["data"]
		self.assertIn(name, {row["name"] for row in rows})
		detail = order_api.detail(name)["data"]
		self.assertEqual(detail["order"]["name"], name)

		frappe.set_user(self.user_sales1)
		submitted_attempt = order_api.workflow_action(name=name, action="Ajukan")
		self.assertEqual(submitted_attempt["status"], "success")
		self.assertEqual(submitted_attempt["data"]["order"]["workflow_state"], "Menunggu Persetujuan")

		frappe.set_user(self.user_manager_a)
		submitted = order_api.submit(name)
		self.assertEqual(submitted["status"], "success")
		self.assertEqual(submitted["data"]["order"]["docstatus"], 1)
		if frappe.get_meta("Sales Order").has_field("workflow_state"):
			self.assertEqual(submitted["data"]["order"]["workflow_state"], "Disetujui")

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			order_api.update_draft(
				name=name,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)

		frappe.set_user(self.user_manager_a)
		closed = order_api.close(name)
		self.assertEqual(closed["status"], "success")
		self.assertEqual(closed["data"]["order"]["status"], "Closed")
		again = order_api.close(name)
		self.assertEqual(again["status"], "exists")

		frappe.set_user(self.user_manager_b)
		with self.assertRaises(frappe.PermissionError):
			order_api.detail(name)
		with self.assertRaises(frappe.PermissionError):
			order_api.close(name)


	def test_workflow_edit_comment_and_reject_flow(self):
		frappe.set_user(self.user_sales1)
		created = order_api.create_draft(
			**self._draft_payload(
				delivery_date=getdate(add_days(nowdate(), 5)).isoformat(),
				comment="Catatan awal salesman",
			)
		)
		self.assertEqual(created["status"], "success")
		name = created["data"]["order"]["name"]
		self.assertEqual(created["data"]["order"]["workflow_state"], "Draf")
		self.assertTrue(created["data"]["editable"])
		self.assertIn("Ajukan", {row["action"] for row in created["data"]["actions"]})
		self.assertEqual(
			created["data"]["comments"][-1]["content"], "Catatan awal salesman"
		)

		updated = order_api.update_draft(
			name=name,
			items=[{"item_code": self.item_code, "qty": 3, "uom": "Nos"}],
			delivery_date=getdate(add_days(nowdate(), 7)).isoformat(),
			comment="Ubah jumlah dan tanggal kirim",
		)
		self.assertEqual(updated["status"], "success")
		self.assertEqual(
			getdate(updated["data"]["order"]["delivery_date"]), getdate(add_days(nowdate(), 7))
		)
		self.assertAlmostEqual(updated["data"]["order"]["grand_total"], 30000.0)
		contents = [row["content"] for row in updated["data"]["comments"]]
		self.assertIn("Ubah jumlah dan tanggal kirim", contents)

		ajukan = order_api.workflow_action(name=name, action="Ajukan")
		self.assertEqual(ajukan["data"]["order"]["workflow_state"], "Menunggu Persetujuan")
		self.assertFalse(ajukan["data"]["editable"])
		with self.assertRaises(frappe.ValidationError):
			order_api.update_draft(
				name=name,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			)
		with self.assertRaises(frappe.ValidationError):
			order_api.workflow_action(name=name, action="Setujui")

		frappe.set_user(self.user_manager_a)
		rejected = order_api.workflow_action(name=name, action="Tolak")
		self.assertEqual(rejected["data"]["order"]["workflow_state"], "Ditolak")
		self.assertTrue(rejected["data"]["editable"])

		frappe.set_user(self.user_sales1)
		repaired = order_api.workflow_action(name=name, action="Perbaiki")
		self.assertEqual(repaired["data"]["order"]["workflow_state"], "Draf")
		fixed = order_api.update_draft(
			name=name,
			items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			comment="Perbaikan setelah ditolak",
		)
		self.assertEqual(fixed["status"], "success")

	def test_print_pdf_and_scope(self):
		frappe.set_user(self.user_sales1)
		created = order_api.create_draft(**self._draft_payload())
		name = created["data"]["order"]["name"]
		result = order_api.print_pdf(name)
		self.assertEqual(result["status"], "success")
		file_url = result["data"]["file_url"]
		self.assertTrue(file_url.endswith(".pdf"))
		file_name = frappe.db.get_value("File", {"file_url": file_url}, "name")
		content = frappe.get_doc("File", file_name).get_content()
		if isinstance(content, str):
			content = content.encode("latin-1")
		self.assertTrue(content.startswith(b"%PDF"))

		frappe.set_user(self.user_sales2)
		with self.assertRaises(frappe.PermissionError):
			order_api.print_pdf(name)

	def test_visit_checkout_fills_sales_order_automatically(self):
		frappe.set_user(self.user_sales1)
		visit = visit_api.checkin(
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			latitude=-5.14005,
			longitude=119.43005,
			accuracy=5,
			checkin_device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "selfie"),
		)["data"]
		order = order_api.create_draft(
			**self._draft_payload(store_visit=visit["name"])
		)["data"]["order"]
		checked_out = visit_api.checkout(
			name=visit["name"],
			latitude=-5.14005,
			longitude=119.43005,
			accuracy=5,
			checkout_device_time=now_datetime(),
			photo=self.make_photo(self.user_sales1, "checkout"),
			has_order=0,
		)["data"]
		self.assertEqual(checked_out["sales_order"], order["name"])
		self.assertEqual(checked_out["has_order"], 1)

class TestSyncPushPull(SFAStage3TestCase):
	def test_pull_includes_stock_promo_and_orders(self):
		frappe.set_user(self.user_sales1)
		order = order_api.create_draft(**self._draft_payload())
		order_name = order["data"]["order"]["name"]
		pull = sync_api.pull()["data"]
		wh_names = {row["name"] for row in pull["warehouses"]}
		self.assertEqual(wh_names, {self.wh_a, self.wh_b})
		stock_rows = {
			(row["item_code"], row["warehouse"]): row for row in pull["stock_snapshot"]
		}
		self.assertIn((self.item_code, self.wh_a), stock_rows)
		self.assertIn((self.item_code, self.wh_b), stock_rows)
		self.assertAlmostEqual(stock_rows[(self.item_code, self.wh_a)]["actual_qty"], 10.0)
		self.assertAlmostEqual(stock_rows[(self.item_code, self.wh_a)]["available_qty"], 10.0)
		self.assertIn(
			self.pricing_rule_name, {row["name"] for row in pull["pricing_rules"]}
		)
		self.assertIsNotNone(pull["stock_synced_at"])
		self.assertIn(order_name, {row["name"] for row in pull["sales_orders"]})
		item = next(row for row in pull["items"] if row["name"] == self.item_code)
		self.assertTrue(item["barcodes"])
		self.assertTrue(item["uoms"])

		frappe.set_user(self.user_sales2)
		pull2 = sync_api.pull()["data"]
		wh_names2 = {row["name"] for row in pull2["warehouses"]}
		self.assertEqual(wh_names2, {self.wh_a})
		self.assertTrue(
			all(row["warehouse"] == self.wh_a for row in pull2["stock_snapshot"])
		)

	def test_pull_includes_disabled_items_including_incremental(self):
		frappe.set_user("Administrator")
		item = frappe.get_doc("Item", self.item_code)
		item.disabled = 1
		item.save()
		try:
			frappe.set_user(self.user_sales1)
			pull = sync_api.pull()["data"]
			row = next(row for row in pull["items"] if row["name"] == self.item_code)
			self.assertEqual(row["disabled"], 1)
			self.assertIn(self.item_code, pull["inactive_item_codes"])

			incremental = sync_api.pull(since=add_days(nowdate(), -1))["data"]
			row_inc = next(
				row for row in incremental["items"] if row["name"] == self.item_code
			)
			self.assertEqual(row_inc["disabled"], 1)
			self.assertIn(self.item_code, incremental["inactive_item_codes"])
		finally:
			frappe.set_user("Administrator")
			item.reload()
			item.disabled = 0
			item.save()

	def test_push_idempotent_conflict_and_partial_failure(self):
		frappe.set_user(self.user_sales1)
		uid1 = str(uuid.uuid4())
		uid2 = str(uuid.uuid4())
		op1 = {
			"op_uuid": uid1,
			"type": "sales_order",
			**sync_owner_fields(),
			"payload": {
				"uuid": uid1,
				"customer": self.customer_a1,
				"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			},
		}
		op2 = {
			"op_uuid": uid2,
			"type": "sales_order",
			**sync_owner_fields(),
			"payload": {
				"uuid": uid2,
				"customer": self.customer_a1,
				"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			},
		}
		bad = {
			"op_uuid": str(uuid.uuid4()),
			"type": "sales_order",
			**sync_owner_fields(),
			"payload": {
				"uuid": str(uuid.uuid4()),
				"customer": self.customer_a1,
				"items": [{"item_code": self.item_code, "qty": 0, "uom": "Nos"}],
			},
		}
		unknown = {
			"op_uuid": str(uuid.uuid4()),
			"type": "unknown_op",
			**sync_owner_fields(),
			"payload": {},
		}

		res = sync_api.push(operations=[op1, bad, op2, unknown])["data"]
		results = {row["op_uuid"]: row for row in res["results"]}
		self.assertEqual(results[uid1]["status"], "success")
		self.assertEqual(results[uid2]["status"], "success")
		self.assertEqual(results[bad["op_uuid"]]["status"], "failed")
		self.assertEqual(results[unknown["op_uuid"]]["status"], "failed")
		self.assertEqual(res["summary"], {"total": 4, "success": 2, "exists": 0, "conflict": 0, "failed": 2})
		self.assertEqual(frappe.db.count("Sales Order", {"custom_sfa_uuid": uid1}), 1)
		self.assertEqual(frappe.db.count("Sales Order", {"custom_sfa_uuid": uid2}), 1)

		replay = sync_api.push(operations=[op1, op2])["data"]
		statuses = [row["status"] for row in replay["results"]]
		self.assertEqual(statuses, ["exists", "exists"])
		self.assertEqual(frappe.db.count("Sales Order", {"custom_sfa_uuid": uid1}), 1)
		self.assertEqual(frappe.db.count("Sales Order", {"custom_sfa_uuid": uid2}), 1)

		conflict_op = {
			"op_uuid": uid1,
			"type": "sales_order",
			**sync_owner_fields(),
			"payload": {
				"uuid": uid1,
				"customer": self.customer_a1,
				"items": [{"item_code": self.item_code, "qty": 4, "uom": "Nos"}],
			},
		}
		conflict_res = sync_api.push(operations=[conflict_op])["data"]
		self.assertEqual(conflict_res["results"][0]["status"], "conflict")
		self.assertTrue(conflict_res["results"][0]["data"]["conflict"])
		server_order = conflict_res["results"][0]["data"]["order"]
		self.assertEqual(server_order["custom_sfa_uuid"], uid1)
		self.assertAlmostEqual(server_order["items"][0]["qty"], 2.0)
		self.assertEqual(frappe.db.count("Sales Order", {"custom_sfa_uuid": uid1}), 1)

		frappe.set_user(self.user_sales2)
		owner_mismatch = sync_api.push(operations=[op1])["data"]
		self.assertEqual(owner_mismatch["results"][0]["status"], "failed")
		self.assertIn("pengguna lain", owner_mismatch["results"][0]["message"] or "")
		foreign_op = {**op1, "owner_user": self.user_sales2}
		foreign = sync_api.push(operations=[foreign_op])["data"]
		self.assertEqual(foreign["results"][0]["status"], "failed")
		self.assertIn("Sales Person", foreign["results"][0]["message"] or "")

	def test_push_rejects_missing_or_foreign_owner(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		base_op = {
			"op_uuid": uid,
			"type": "sales_order",
			"payload": self._draft_payload(uuid=uid),
		}
		missing = sync_api.push(operations=[base_op])["data"]
		self.assertEqual(missing["results"][0]["status"], "failed")
		self.assertIn("owner_user", missing["results"][0]["message"] or "")
		foreign = {
			**base_op,
			"owner_user": self.user_sales2,
			"owner_server": "http://test.local",
		}
		foreign_res = sync_api.push(operations=[foreign])["data"]
		self.assertEqual(foreign_res["results"][0]["status"], "failed")
		self.assertIn("pengguna lain", foreign_res["results"][0]["message"] or "")
		self.assertFalse(frappe.db.exists("Sales Order", {"custom_sfa_uuid": uid}))
		own = {**base_op, **sync_owner_fields()}
		own_res = sync_api.push(operations=[own])["data"]
		self.assertEqual(own_res["results"][0]["status"], "success")

	def test_push_visit_checkin_with_photo(self):
		frappe.set_user(self.user_sales1)
		visit_uuid = str(uuid.uuid4())
		selfie_photo = self.make_photo(self.user_sales1, "offline-selfie")
		out_photo = self.make_photo(self.user_sales1, "offline-out")
		op = {
			"op_uuid": visit_uuid,
			"type": "visit_checkin",
			**sync_owner_fields(),
			"payload": {
				"uuid": visit_uuid,
				"customer": self.customer_a1,
				"latitude": -5.14005,
				"longitude": 119.43005,
				"accuracy": 6,
				"checkin_device_time": str(now_datetime()),
				"photo": selfie_photo,
				"device_id": "dev-offline",
				"app_version": "1.0.0",
			},
		}
		res = sync_api.push(operations=[op])["data"]
		self.assertEqual(res["results"][0]["status"], "success")
		visit_name = res["results"][0]["data"]["name"]
		self.assertEqual(res["results"][0]["data"]["status"], "Checked In")
		self.assertEqual(res["results"][0]["data"]["checkin_photo"], selfie_photo)
		replay = sync_api.push(operations=[op])["data"]
		self.assertEqual(replay["results"][0]["status"], "exists")
		self.assertEqual(replay["results"][0]["data"]["name"], visit_name)
		checkout_op = {
			"op_uuid": str(uuid.uuid4()),
			"type": "visit_checkout",
			**sync_owner_fields(),
			"payload": {
				"name": visit_name,
				"latitude": -5.14005,
				"longitude": 119.43005,
				"accuracy": 6,
				"checkout_device_time": str(now_datetime()),
				"photo": out_photo,
				"has_order": 0,
				"no_order_reason": "Toko Tutup",
			},
		}
		checkout_res = sync_api.push(operations=[checkout_op])["data"]
		self.assertEqual(checkout_res["results"][0]["status"], "success")
		self.assertEqual(checkout_res["results"][0]["data"]["status"], "Completed")

	def test_push_update_operation(self):
		frappe.set_user(self.user_sales1)
		uid = str(uuid.uuid4())
		created = order_api.create_draft(
			uuid=uid,
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
		)["data"]["order"]
		update_op = {
			"op_uuid": str(uuid.uuid4()),
			"type": "sales_order_update",
			**sync_owner_fields(),
			"payload": {
				"name": created["name"],
				"items": [{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
			},
		}
		res = sync_api.push(operations=[update_op])["data"]
		self.assertEqual(res["results"][0]["status"], "success")
		self.assertAlmostEqual(res["results"][0]["data"]["order"]["grand_total"], 45000.0)
