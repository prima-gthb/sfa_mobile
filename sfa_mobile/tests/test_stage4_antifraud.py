import uuid
from datetime import timedelta

import frappe
from frappe.model.workflow import apply_workflow, get_transitions
from frappe.utils import add_days, flt, getdate, now_datetime, nowdate

from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1 import offboarding as offboarding_api
from sfa_mobile.api.v1 import order as order_api
from sfa_mobile.api.v1 import stock_count as stock_count_api
from sfa_mobile.sfa_mobile.report.sfa_daily_deposit.sfa_daily_deposit import (
	execute as execute_daily_deposit,
)
from sfa_mobile.sfa_mobile.report.sfa_receivable_confirmation.sfa_receivable_confirmation import (
	execute as execute_receivable_confirmation,
)
from sfa_mobile.tasks import ensure_periodic_stock_count_reminders
from sfa_mobile.tests.base import SFATestCase
from sfa_mobile.utils.context import sfa_server_action
from sfa_mobile.utils.security import is_mobile_desk_only_path, is_mobile_generic_rest_path


class SFAStage4GuardTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._settings_backup = {
			"credit_limit_action": frappe.db.get_single_value("SFA Settings", "credit_limit_action"),
			"overdue_invoice_action": frappe.db.get_single_value(
				"SFA Settings", "overdue_invoice_action"
			),
			"split_invoice_window_hours": frappe.db.get_single_value(
				"SFA Settings", "split_invoice_window_hours"
			),
			"split_invoice_threshold_amount": frappe.db.get_single_value(
				"SFA Settings", "split_invoice_threshold_amount"
			),
			"stock_count_interval_days": frappe.db.get_single_value(
				"SFA Settings", "stock_count_interval_days"
			),
		}
		settings = frappe.get_single("SFA Settings")
		settings.credit_limit_action = "Warn"
		settings.overdue_invoice_action = "Warn"
		settings.split_invoice_window_hours = 24
		settings.split_invoice_threshold_amount = 0
		settings.stock_count_interval_days = 30
		settings.save()
		cls._create_stage4_data()
		cls.addClassCleanup(cls._cleanup_stage4_data)
		cls.addClassCleanup(cls._restore_settings)

	@classmethod
	def _restore_settings(cls):
		frappe.set_user("Administrator")
		try:
			settings = frappe.get_single("SFA Settings")
			for field, value in cls._settings_backup.items():
				settings.set(field, value)
			settings.save()
		except Exception:
			pass

	@classmethod
	def _create_stage4_data(cls):
		cls.today = getdate(nowdate())
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.income_account = frappe.db.get_value("Company", cls.company, "default_income_account")
		cls.expense_account = frappe.db.get_value("Company", cls.company, "default_expense_account")
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")

		cls.wh_main = cls._make_warehouse("Main", vehicle=False)
		cls.wh_vehicle = cls._make_warehouse("Vehicle", vehicle=True)
		cls.item_code = f"_TEST-SFA-S4-{cls.suffix}"
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.item_code,
				"item_name": f"_Test SFA Stage4 Item {cls.suffix}",
				"item_group": "Services",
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
		)
		item.insert()
		cls.item_price = frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": cls.item_code,
				"price_list": "Standard Selling",
				"price_list_rate": 10000,
				"uom": "Nos",
				"currency": cls.company_currency,
				"valid_from": add_days(cls.today, -1),
				"valid_upto": add_days(cls.today, 30),
			}
		).insert()
		cls.stock_entry = cls._make_stock_entry(cls.wh_main, 10)

		cls.user_stock = cls._make_user("stock4", ["Stock User"])
		cls.user_stock_manager = cls._make_user("stockmgr4", ["Stock Manager"])
		cls.user_accounts = cls._make_user("accounts4", ["Accounts User"])
		cls._add_user_permission(cls.user_stock, "Warehouse", cls.wh_main)
		cls._add_user_permission(cls.user_stock_manager, "Warehouse", cls.wh_main)

		cls.user_order = cls._make_user("order4", ["Sales User"])
		cls.emp_order = cls._make_employee("order4", cls.user_order)
		cls.sp_order = cls._make_sales_person(
			f"_Test SFA SP order4 {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_order,
		)
		cls._add_user_permission(cls.user_order, "Territory", cls.territory_a)
		cls._add_user_permission(cls.user_order, "Sales Person", cls.sp_order)
		cls._add_user_permission(cls.user_order, "Warehouse", cls.wh_main)
		cls._add_user_permission(cls.user_order, "Warehouse", cls.wh_vehicle)

		# Identitas offboarding dan pengganti
		cls.user_offboard = cls._make_user("offboard4", ["Sales User"])
		cls.emp_offboard = cls._make_employee("offboard4", cls.user_offboard)
		cls.sp_offboard = cls._make_sales_person(
			f"_Test SFA SP offboard4 {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_offboard,
		)
		cls._add_user_permission(cls.user_offboard, "Territory", cls.territory_a)
		cls._add_user_permission(cls.user_offboard, "Sales Person", cls.sp_offboard)

		cls.user_replacement = cls._make_user("replace4", ["Sales User"])
		cls.emp_replacement = cls._make_employee("replace4", cls.user_replacement)
		cls.sp_replacement = cls._make_sales_person(
			f"_Test SFA SP replace4 {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_replacement,
		)
		cls._add_user_permission(cls.user_replacement, "Territory", cls.territory_a)
		cls._add_user_permission(cls.user_replacement, "Sales Person", cls.sp_replacement)

		cls.offboard_customer = cls._make_customer(
			"OFFBOARD",
			cls.territory_a,
			cls.sp_offboard,
			lat=-5.1400,
			lng=119.4350,
		)
		offboard_customer_doc = frappe.get_doc("Customer", cls.offboard_customer)
		if not any(
			row.sales_person == cls.sp_offboard
			for row in (offboard_customer_doc.get("sales_team") or [])
		):
			offboard_customer_doc.append(
				"sales_team",
				{"sales_person": cls.sp_offboard, "allocated_percentage": 100},
			)
			offboard_customer_doc.save()
		cls.offboard_invoice = cls._make_invoice_doc(
			cls.offboard_customer,
			qty=2,
			due_date=add_days(cls.today, 10),
			sales_person=cls.sp_offboard,
		)
		week_start = add_days(cls.today, -cls.today.weekday())
		cls.offboard_route_plan = frappe.get_doc(
			{
				"doctype": "Route Plan",
				"company": cls.company,
				"sales_person": cls.sp_offboard,
				"user": cls.user_offboard,
				"week_start_date": week_start,
				"week_end_date": add_days(week_start, 6),
				"week_of_month": min(4, ((cls.today.day - 1) // 7) + 1),
				"status": "Draft",
				"stops": [
					{
						"visit_date": cls.today,
						"sequence": 1,
						"customer": cls.offboard_customer,
						"customer_name": frappe.db.get_value(
							"Customer", cls.offboard_customer, "customer_name"
						),
						"territory": cls.territory_a,
						"latitude": -5.1400,
						"longitude": 119.4350,
						"visit_frequency": "1x/minggu",
					}
				],
			}
		).insert()
		cls.offboard_device = frappe.get_doc(
			{
				"doctype": "SFA Device",
				"user": cls.user_offboard,
				"device_id": f"offboard-dev-{cls.suffix}",
				"status": "Active",
				"platform": "android",
				"app_version": "1.0.0",
			}
		).insert()
		cls.offboard_token, cls.offboard_token_name = cls._make_token(cls.user_offboard)

		cls.canvass_session = cls._make_closed_canvass_session()

	@classmethod
	def _make_warehouse(cls, label, vehicle=False):
		payload = {
			"doctype": "Warehouse",
			"warehouse_name": f"_Test SFA S4 WH {label} {cls.suffix}",
			"company": cls.company,
		}
		if vehicle:
			payload["warehouse_type"] = "Vehicle"
		doc = frappe.get_doc(payload)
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
		return doc.name

	@classmethod
	def _make_invoice_doc(
		cls, customer, qty=1, due_date=None, sales_person=None, rate=10000, posting_date=None
	):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": customer,
				"company": cls.company,
				"posting_date": posting_date or cls.today,
				"set_posting_time": 1,
				"due_date": due_date or add_days(cls.today, 10),
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"sales_team": [
					{
						"sales_person": sales_person or cls.sp_sales1,
						"allocated_percentage": 100,
					}
				],
				"items": [
					{
						"item_code": cls.item_code,
						"qty": qty,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": rate,
						"income_account": cls.income_account,
						"cost_center": cls.cost_center,
					}
				],
			}
		)
		doc.insert()
		doc.submit()
		return doc.name

	@classmethod
	def _make_token(cls, user):
		access = f"tok-s4-{uuid.uuid4().hex}"
		doc = frappe.get_doc(
			{
				"doctype": "OAuth Bearer Token",
				"user": user,
				"client": "sfa-mobile",
				"access_token": access,
				"refresh_token": f"ref-s4-{uuid.uuid4().hex}",
				"scopes": "all",
				"expires_in": 3600,
				"status": "Active",
			}
		)
		doc.insert(ignore_permissions=True)
		return access, doc.name

	@classmethod
	def _make_closed_canvass_session(cls):
		doc = frappe.get_doc(
			{
				"doctype": "Canvass Session",
				"uuid": str(uuid.uuid4()),
				"session_date": cls.today,
				"sales_person": cls.sp_sales1,
				"employee": cls.emp_sales1,
				"user": cls.user_sales1,
				"company": cls.company,
				"vehicle_warehouse": cls.wh_vehicle,
				"status": "Open",
				"opening_cash": 10000,
			}
		)
		with sfa_server_action("canvass_session", "open"):
			doc.insert()
		doc.reload()
		doc.set("deposits", [])
		doc.append(
			"deposits",
			{
				"deposit_date": cls.today,
				"mode_of_payment": "Cash",
				"amount": 10000,
				"reference_no": "DEP-S4",
			},
		)
		doc.deposited_amount = 10000
		doc.cash_expected = 10000
		doc.status = "Closed"
		doc.closed_at = now_datetime()
		with sfa_server_action("canvass_session", "close"):
			doc.save()
		return doc.name

	@classmethod
	def _cleanup_stage4_data(cls):
		frappe.set_user("Administrator")

		def safe_delete(doctype, name):
			try:
				if not name or not frappe.db.exists(doctype, name):
					return
				doc = frappe.get_doc(doctype, name)
				if getattr(doc, "docstatus", 0) == 1:
					doc.cancel()
				frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
			except Exception:
				pass

		for doctype, field, value in (
			("ToDo", "description", f"%SFA-STOCK-COUNT:%{cls.suffix}%"),
		):
			for name in frappe.get_all(doctype, filters={field: ["like", value]}, pluck="name"):
				safe_delete(doctype, name)
		for name in frappe.get_all(
			"Stock Reconciliation",
			filters={"set_warehouse": ["in", [cls.wh_main, cls.wh_vehicle]]},
			pluck="name",
		):
			safe_delete("Stock Reconciliation", name)
		for name in frappe.get_all(
			"ToDo",
			filters={
				"reference_type": "Warehouse",
				"reference_name": ["in", [cls.wh_main, cls.wh_vehicle]],
			},
			pluck="name",
		):
			safe_delete("ToDo", name)
		safe_delete("Route Plan", getattr(cls, "offboard_route_plan", None) and cls.offboard_route_plan.name)
		safe_delete("Sales Invoice", getattr(cls, "offboard_invoice", None))
		for name in frappe.get_all(
			"Payment Entry",
			filters={
				"custom_sfa_sales_person": [
					"in",
					[cls.sp_sales1, cls.sp_sales2, cls.sp_sales_b, cls.sp_offboard, cls.sp_order],
				]
			},
			pluck="name",
		):
			safe_delete("Payment Entry", name)
		scoped_sales_persons = [
			cls.sp_sales1,
			cls.sp_sales2,
			cls.sp_sales_b,
			cls.sp_offboard,
			cls.sp_order,
		]
		for name in frappe.get_all(
			"Sales Team",
			filters={
				"parenttype": "Sales Invoice",
				"sales_person": ["in", scoped_sales_persons],
			},
			pluck="parent",
		):
			safe_delete("Sales Invoice", name)
		for name in frappe.get_all(
			"Sales Team",
			filters={
				"parenttype": "Sales Order",
				"sales_person": ["in", scoped_sales_persons],
			},
			pluck="parent",
		):
			safe_delete("Sales Order", name)
		safe_delete("Canvass Session", getattr(cls, "canvass_session", None))
		safe_delete("Customer", getattr(cls, "offboard_customer", None))
		safe_delete("Stock Entry", getattr(cls, "stock_entry", None))
		safe_delete("Item Price", getattr(cls, "item_price", None) and cls.item_price.name)
		safe_delete("Item", getattr(cls, "item_code", None))
		for name in frappe.get_all(
			"User Permission",
			filters={
				"allow": "Warehouse",
				"for_value": ["in", [cls.wh_main, cls.wh_vehicle]],
				"user": ["in", [cls.user_sales1, cls.user_order, cls.user_stock, cls.user_stock_manager]],
			},
			pluck="name",
		):
			safe_delete("User Permission", name)
		safe_delete("Warehouse", getattr(cls, "wh_main", None))
		safe_delete("Warehouse", getattr(cls, "wh_vehicle", None))
		safe_delete("OAuth Bearer Token", getattr(cls, "offboard_token_name", None))
		safe_delete("SFA Device", getattr(cls, "offboard_device", None) and cls.offboard_device.name)
		for doctype, name in (
			("Sales Person", getattr(cls, "sp_offboard", None)),
			("Sales Person", getattr(cls, "sp_replacement", None)),
			("Sales Person", getattr(cls, "sp_order", None)),
			("Employee", getattr(cls, "emp_offboard", None)),
			("Employee", getattr(cls, "emp_replacement", None)),
			("Employee", getattr(cls, "emp_order", None)),
			("User", getattr(cls, "user_order", None)),
			("User", getattr(cls, "user_stock", None)),
			("User", getattr(cls, "user_stock_manager", None)),
			("User", getattr(cls, "user_accounts", None)),
			("User", getattr(cls, "user_offboard", None)),
			("User", getattr(cls, "user_replacement", None)),
		):
			safe_delete(doctype, name)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self._savepoint = f"stage4_{uuid.uuid4().hex[:8]}"
		frappe.db.savepoint(self._savepoint)
		self._settings_restore = {}

	def tearDown(self):
		frappe.set_user("Administrator")
		try:
			frappe.db.rollback(save_point=self._savepoint)
		except Exception:
			pass
		if self._settings_restore:
			try:
				doc = frappe.get_single("SFA Settings")
				for key, value in self._settings_restore.items():
					doc.set(key, value)
				doc.save()
			except Exception:
				pass
		frappe.clear_cache(doctype="SFA Settings")
		super().tearDown()

	def _patch_settings(self, **values):
		frappe.set_user("Administrator")
		doc = frappe.get_single("SFA Settings")
		for key, value in values.items():
			if key not in self._settings_restore:
				self._settings_restore[key] = doc.get(key)
			doc.set(key, value)
		doc.save()

	def _new_customer(self, tag, sales_person=None, credit_limit=0):
		frappe.set_user("Administrator")
		customer = self._make_customer(
			f"{tag}{uuid.uuid4().hex[:5]}",
			self.territory_a,
			sales_person or self.sp_order,
			lat=-5.14,
			lng=119.43,
		)
		if credit_limit:
			doc = frappe.get_doc("Customer", customer)
			doc.append("credit_limits", {"company": self.company, "credit_limit": credit_limit})
			doc.save()
		return customer

	def _create_order(self, customer, qty=2, uuid_value=None, warehouse=None, sales_user=None):
		uuid_value = uuid_value or str(uuid.uuid4())
		frappe.set_user(sales_user or self.user_order)
		return order_api.create_draft(
			uuid=uuid_value,
			customer=customer,
			items=[{"item_code": self.item_code, "qty": qty, "uom": "Nos"}],
			warehouse=warehouse or self.wh_main,
		), uuid_value

	def _bin_qty(self, warehouse):
		return flt(
			frappe.db.get_value(
				"Bin", {"item_code": self.item_code, "warehouse": warehouse}, "actual_qty"
			)
		)

	def test_credit_limit_open_order_overdue_block_and_escalation(self):
		customer = self._new_customer("LIM", credit_limit=50000)
		first, _ = self._create_order(customer, qty=3)
		self.assertEqual(first["status"], "success")
		order1 = first["data"]["order"]
		self.assertEqual(flt(order1["custom_sfa_requires_escalation"]), 0)
		frappe.set_user(self.user_order)
		ajukan1 = order_api.workflow_action(name=order1["name"], action="Ajukan")
		self.assertEqual(ajukan1["data"]["order"]["workflow_state"], "Menunggu Persetujuan")
		frappe.set_user(self.user_manager_a)
		submitted1 = order_api.submit(name=order1["name"])
		self.assertEqual(submitted1["data"]["order"]["docstatus"], 1)

		# Order terbuka submitted ikut dihitung outstanding; order kedua memicu eskalasi & pisah nota.
		second, _ = self._create_order(customer, qty=3)
		self.assertEqual(second["status"], "success")
		order2 = second["data"]["order"]
		self.assertEqual(flt(order2["custom_sfa_credit_flag"]), 1)
		self.assertEqual(flt(order2["custom_sfa_split_invoice_flag"]), 1)
		self.assertEqual(flt(order2["custom_sfa_requires_escalation"]), 1)
		self.assertEqual(order2["custom_sfa_split_invoice_count"], 2)
		self.assertGreaterEqual(flt(order2["custom_sfa_split_invoice_total"]), 60000)
		codes = {row["code"] for row in second["data"]["warnings"]}
		self.assertIn("credit_limit_exceeded", codes)
		self.assertIn("split_invoice_detected", codes)
		frappe.set_user(self.user_order)
		ajukan2 = order_api.workflow_action(name=order2["name"], action="Ajukan")
		self.assertEqual(
			ajukan2["data"]["order"]["workflow_state"],
			"Menunggu Persetujuan Eskalasi",
		)
		frappe.set_user(self.user_manager_a)
		approved2 = order_api.submit(name=order2["name"])
		self.assertEqual(approved2["data"]["order"]["docstatus"], 1)

		# Mode Block menolak order berikutnya dan tidak membuat dokumen.
		self._patch_settings(credit_limit_action="Block")
		uid = str(uuid.uuid4())
		frappe.set_user(self.user_order)
		with self.assertRaises(frappe.ValidationError):
			order_api.create_draft(
				uuid=uid,
				customer=customer,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				warehouse=self.wh_main,
			)
		self.assertFalse(frappe.db.exists("Sales Order", {"custom_sfa_uuid": uid}))
		self._patch_settings(credit_limit_action="Warn")

		# Invoice overdue: beri warning + eskalasi, lalu blokir bila dikonfigurasi.
		overdue_customer = self._new_customer("OVD", credit_limit=0)
		frappe.set_user("Administrator")
		self._make_invoice_doc(
			overdue_customer,
			qty=1,
			posting_date=add_days(self.today, -10),
			due_date=add_days(self.today, -5),
			sales_person=self.sp_order,
		)
		warned, _ = self._create_order(overdue_customer, qty=1)
		self.assertEqual(warned["status"], "success")
		warned_order = warned["data"]["order"]
		self.assertEqual(flt(warned_order["custom_sfa_credit_flag"]), 1)
		self.assertEqual(flt(warned_order["custom_sfa_requires_escalation"]), 1)
		self.assertIn("overdue_invoice", warned_order["custom_sfa_escalation_reason"])
		warn_codes = {row["code"] for row in warned["data"]["warnings"]}
		self.assertIn("overdue_invoice", warn_codes)
		self._patch_settings(overdue_invoice_action="Block")
		uid_blocked = str(uuid.uuid4())
		frappe.set_user(self.user_order)
		with self.assertRaises(frappe.ValidationError):
			order_api.create_draft(
				uuid=uid_blocked,
				customer=overdue_customer,
				items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				warehouse=self.wh_main,
			)
		self.assertFalse(frappe.db.exists("Sales Order", {"custom_sfa_uuid": uid_blocked}))
		self._patch_settings(overdue_invoice_action="Warn")

		# Re-check saat approval: invoice overdue baru memblokir persetujuan manager.
		recheck_customer = self._new_customer("RCHK", credit_limit=50000)
		created, _ = self._create_order(recheck_customer, qty=2)
		recheck_order = created["data"]["order"]
		frappe.set_user(self.user_order)
		order_api.workflow_action(name=recheck_order["name"], action="Ajukan")
		frappe.set_user("Administrator")
		self._make_invoice_doc(
			recheck_customer,
			qty=1,
			posting_date=add_days(self.today, -2),
			due_date=add_days(self.today, -1),
			sales_person=self.sp_order,
		)
		self._patch_settings(overdue_invoice_action="Block")
		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.ValidationError):
			order_api.workflow_action(name=recheck_order["name"], action="Setujui")
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Sales Order", recheck_order["name"], "workflow_state"),
			"Menunggu Persetujuan",
		)
		self._patch_settings(overdue_invoice_action="Warn")
		frappe.set_user(self.user_manager_a)
		approved_recheck = order_api.submit(name=recheck_order["name"])
		self.assertEqual(approved_recheck["data"]["order"]["docstatus"], 1)

	def test_payment_receipt_number_and_daily_deposit_report(self):
		customer = self._new_customer("PAY", sales_person=self.sp_sales1)
		frappe.set_user("Administrator")
		invoice1 = self._make_invoice_doc(customer, qty=2, sales_person=self.sp_sales1)
		uid = str(uuid.uuid4())
		frappe.set_user(self.user_sales1)
		payment1 = billing_api.payment_draft(
			uuid=uid,
			sales_invoice=invoice1,
			amount=20000,
			mode_of_payment="Cash",
			reference_no="TRX-PAY-1",
		)
		self.assertEqual(payment1["status"], "success")
		receipt1 = payment1["data"]["payment"]["custom_sfa_receipt_no"]
		self.assertTrue(receipt1 and receipt1.startswith("SFA-RCPT-"))
		repeat = billing_api.payment_draft(
			uuid=uid,
			sales_invoice=invoice1,
			amount=20000,
			mode_of_payment="Cash",
			reference_no="TRX-PAY-1",
		)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["payment"]["custom_sfa_receipt_no"], receipt1)
		detail = billing_api.payment_draft_detail(name=payment1["data"]["payment"]["name"])
		self.assertEqual(detail["data"]["payment"]["custom_sfa_receipt_no"], receipt1)

		frappe.set_user("Administrator")
		invoice2 = self._make_invoice_doc(customer, qty=1, sales_person=self.sp_sales1)
		frappe.set_user(self.user_sales1)
		payment2 = billing_api.payment_draft(
			uuid=str(uuid.uuid4()),
			sales_invoice=invoice2,
			amount=10000,
			mode_of_payment="Cash",
		)
		receipt2 = payment2["data"]["payment"]["custom_sfa_receipt_no"]
		self.assertTrue(receipt2.startswith("SFA-RCPT-"))
		self.assertNotEqual(receipt1, receipt2)

		# Klien tidak bisa memalsukan nomor bukti lewat pembuatan langsung.
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		frappe.set_user("Administrator")
		invoice_forged = self._make_invoice_doc(
			customer, qty=1, sales_person=self.sp_sales1
		)
		cash_account = frappe.db.get_value(
			"Mode of Payment Account",
			{"parent": "Cash", "company": self.company},
			"default_account",
		)
		forged = get_payment_entry("Sales Invoice", invoice_forged, bank_account=cash_account)
		forged.mode_of_payment = "Cash"
		forged.reference_no = "TRX-FORGED"
		forged.reference_date = self.today
		forged.custom_sfa_uuid = str(uuid.uuid4())
		forged.custom_sfa_receipt_no = "FAKE-0001"
		forged.insert()
		self.assertTrue(forged.custom_sfa_receipt_no.startswith("SFA-RCPT-"))
		self.assertNotEqual(forged.custom_sfa_receipt_no, "FAKE-0001")
		stored = forged.custom_sfa_receipt_no
		forged.custom_sfa_receipt_no = "FAKE-EDIT"
		forged.save()
		self.assertEqual(forged.custom_sfa_receipt_no, stored)

		# Laporan setoran harian untuk dicocokkan dengan mutasi bank.
		frappe.set_user(self.user_accounts)
		columns, data, _, _, summary = execute_daily_deposit(
			{"from_date": self.today, "to_date": self.today, "company": self.company}
		)
		self.assertTrue(any(col["fieldname"] == "deposit_details" for col in columns))
		session_rows = [row for row in data if row[1] == self.canvass_session]
		self.assertEqual(len(session_rows), 1)
		self.assertAlmostEqual(session_rows[0][5], 10000.0, places=2)
		self.assertIn("Cash", session_rows[0][7])
		self.assertTrue(any(item["label"] == "Total Setoran" for item in summary))
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			execute_daily_deposit({"from_date": self.today, "to_date": self.today})

	def test_report_scope_blocks_cross_team_and_company_leaks(self):
		today = str(self.today)
		frappe.set_user("Administrator")
		manager_b = self._make_user("reportmgrb", ["Sales Manager"])
		self._add_user_permission(manager_b, "Sales Person", self.sp_manager_b)
		frappe.set_user(manager_b)
		_columns, data, _message, _chart, _summary = execute_daily_deposit(
			{"from_date": today, "to_date": today}
		)
		self.assertNotIn(self.canvass_session, {row[1] for row in data})
		with self.assertRaises(frappe.PermissionError):
			execute_receivable_confirmation(
				{"sales_person": self.sp_offboard, "company": self.company}
			)

		frappe.set_user("Administrator")
		other_company = frappe.get_all(
			"Company",
			filters={"name": ["!=", self.company]},
			pluck="name",
			limit=1,
		)[0]
		user = self._make_user("reportco", ["Sales Manager"])
		self._add_user_permission(user, "Sales Person", self.sp_manager_a)
		self._add_user_permission(user, "Company", other_company)
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			execute_daily_deposit(
				{"from_date": today, "to_date": today, "company": self.company}
			)
		_columns, data, _message, _chart, _summary = execute_daily_deposit(
			{"from_date": today, "to_date": today}
		)
		self.assertNotIn(self.canvass_session, {row[1] for row in data})

	def test_blind_count_stock_reconciliation_workflow(self):
		frappe.set_user(self.user_stock)
		template = stock_count_api.blind_count_template(
			company=self.company, warehouse=self.wh_main, search=self.item_code
		)["data"]
		self.assertTrue(template["system_qty_hidden"])
		self.assertEqual(template["warehouse"], self.wh_main)
		self.assertTrue(template["items"])
		for row in template["items"]:
			self.assertEqual(
				set(row.keys()),
				{"item_code", "item_name", "stock_uom", "item_group"},
			)
			self.assertNotIn("qty", row)
			self.assertNotIn("actual_qty", row)

		uid = str(uuid.uuid4())
		created = stock_count_api.create_blind_count(
			uuid=uid,
			company=self.company,
			warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 7}],
		)
		self.assertEqual(created["status"], "success")
		recon = created["data"]["stock_reconciliation"]
		self.assertEqual(recon["docstatus"], 0)
		self.assertEqual(recon["workflow_state"], "Draft Hitung")
		self.assertEqual(recon["blind_count"], 1)
		self.assertAlmostEqual(recon["items"][0]["qty"], 7.0, places=2)
		self.assertNotIn("current_qty", recon["items"][0])
		self.assertNotIn("valuation_rate", recon["items"][0])
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 10.0, places=2)

		repeat = stock_count_api.create_blind_count(
			uuid=uid,
			company=self.company,
			warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 7}],
		)
		self.assertEqual(repeat["status"], "exists")
		conflict = stock_count_api.create_blind_count(
			uuid=uid,
			company=self.company,
			warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 8}],
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 10.0, places=2)

		# Bypass submit langsung ditolak; wajib lewat workflow approval.
		frappe.set_user(self.user_stock)
		doc = frappe.get_doc("Stock Reconciliation", recon["name"])
		doc.flags.ignore_permissions = True
		with self.assertRaises(frappe.ValidationError):
			doc.submit()

		submitted = stock_count_api.submit_blind_count(name=recon["name"])
		self.assertEqual(submitted["data"]["stock_reconciliation"]["workflow_state"], "Menunggu Persetujuan")
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 10.0, places=2)
		with self.assertRaises(frappe.PermissionError):
			stock_count_api.review_blind_count(name=recon["name"], action="Setujui Hitung")

		frappe.set_user(self.user_stock_manager)
		approved = stock_count_api.review_blind_count(
			name=recon["name"], action="Setujui Hitung"
		)["data"]["stock_reconciliation"]
		self.assertEqual(approved["docstatus"], 1)
		self.assertEqual(approved["workflow_state"], "Disetujui")
		self.assertEqual(approved["approved_by"], self.user_stock_manager)
		self.assertIsNotNone(approved["approved_at"])
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 7.0, places=2)

		# Retur/penolakan hitung tidak mengubah stok.
		frappe.set_user(self.user_stock)
		rejected = stock_count_api.create_blind_count(
			uuid=str(uuid.uuid4()),
			company=self.company,
			warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 9}],
		)["data"]["stock_reconciliation"]
		stock_count_api.submit_blind_count(name=rejected["name"])
		frappe.set_user(self.user_stock_manager)
		rejected_doc = stock_count_api.review_blind_count(
			name=rejected["name"], action="Tolak Hitung"
		)["data"]["stock_reconciliation"]
		self.assertEqual(rejected_doc["docstatus"], 0)
		self.assertEqual(rejected_doc["workflow_state"], "Ditolak")
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 7.0, places=2)

		# Endpoint hitung stok & offboarding hanya untuk Desk, bukan token mobile.
		self.assertTrue(is_mobile_desk_only_path("/api/method/sfa_mobile.api.v1.stock_count.create_blind_count"))
		self.assertTrue(is_mobile_generic_rest_path("/api/resource/Stock Reconciliation", "POST"))

		# Pengingat berkala membuat ToDo untuk gudang yang belum dihitung.
		frappe.set_user("Administrator")
		remind_wh = self._make_warehouse("Remind", vehicle=False)
		remind_wh_doc = frappe.get_doc("Warehouse", remind_wh)
		remind_wh_doc.warehouse_name = f"_Test SFA S4 Remind {self.suffix}"
		# Gudang dibuat setelah savepoint test, jadi ikut di-rollback saat tearDown.
		remind_stock = self._make_stock_entry(remind_wh, 2)
		created_count = ensure_periodic_stock_count_reminders()
		self.assertGreaterEqual(created_count, 1)
		self.assertTrue(
			frappe.db.exists(
				"ToDo",
				{
					"reference_type": "Warehouse",
					"reference_name": remind_wh,
					"status": "Open",
					"description": ["like", f"%SFA-STOCK-COUNT:{remind_wh}%"],
				},
			)
		)
		self.assertTrue(frappe.db.exists("Stock Entry", remind_stock))

	def test_offboarding_disables_user_revokes_tokens_transfers_and_lists_receivables(self):
		frappe.set_user(self.user_manager_a)
		columns, data, _, _, summary = execute_receivable_confirmation(
			{"sales_person": self.sp_offboard, "company": self.company}
		)
		self.assertTrue(any(col["fieldname"] == "outstanding_amount" for col in columns))
		row = next(row for row in data if row[0] == self.offboard_customer)
		self.assertAlmostEqual(row[4], 20000.0, places=2)
		self.assertTrue(any(item["label"] == "Total Piutang" for item in summary))

		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.PermissionError):
			offboarding_api.preview(user=self.user_offboard)

		frappe.set_user("Administrator")
		preview = offboarding_api.preview(user=self.user_offboard)["data"]
		self.assertEqual(preview["sales_person"], self.sp_offboard)
		self.assertEqual(preview["customer_count"], 1)
		self.assertEqual(preview["route_plan_count"], 1)
		self.assertEqual(preview["active_tokens"], 1)
		self.assertEqual(preview["active_devices"], 1)
		self.assertAlmostEqual(preview["receivables_total"], 20000.0, places=2)

		self.assertTrue(is_mobile_desk_only_path("/api/method/sfa_mobile.api.v1.offboarding.execute"))

		frappe.set_user("Administrator")
		result = offboarding_api.execute(
			user=self.user_offboard,
			replacement_user=self.user_replacement,
			reason="resign",
		)["data"]
		self.assertTrue(result["offboarded"])
		self.assertFalse(result["already_done"])
		self.assertEqual(result["customers_transferred"], 1)
		self.assertEqual(result["route_plans_transferred"], 1)
		self.assertEqual(result["tokens_revoked"], 1)
		self.assertEqual(result["devices_revoked"], 1)
		self.assertEqual(len(result["receivables"]), 1)
		self.assertEqual(result["receivables"][0]["customer"], self.offboard_customer)
		self.assertAlmostEqual(result["receivables"][0]["outstanding_amount"], 20000.0, places=2)

		self.assertEqual(frappe.db.get_value("User", self.user_offboard, "enabled"), 0)
		self.assertEqual(
			frappe.db.get_value("OAuth Bearer Token", self.offboard_token_name, "status"),
			"Revoked",
		)
		self.assertEqual(
			frappe.db.get_value("SFA Device", self.offboard_device.name, "status"),
			"Revoked",
		)
		team_rows = frappe.get_all(
			"Sales Team",
			filters={"parent": self.offboard_customer, "parenttype": "Customer"},
			fields=["sales_person", "allocated_percentage"],
		)
		self.assertEqual([row.sales_person for row in team_rows], [self.sp_replacement])
		self.assertEqual(
			frappe.db.get_value("Route Plan", self.offboard_route_plan.name, "sales_person"),
			self.sp_replacement,
		)
		self.assertEqual(
			frappe.db.get_value("Route Plan", self.offboard_route_plan.name, "user"),
			self.user_replacement,
		)

		again = offboarding_api.execute(
			user=self.user_offboard,
			replacement_user=self.user_replacement,
		)["data"]
		self.assertTrue(again["already_done"])
		self.assertEqual(again["customers_transferred"], 0)
		self.assertEqual(again["route_plans_transferred"], 0)

		# Tanpa pengganti harus ditolak dan tidak menonaktifkan user.
		with self.assertRaises(frappe.ValidationError):
			offboarding_api.execute(user=self.user_sales1)
		self.assertEqual(frappe.db.get_value("User", self.user_sales1, "enabled"), 1)
		with self.assertRaises(frappe.ValidationError):
			offboarding_api.execute(user="Administrator")
