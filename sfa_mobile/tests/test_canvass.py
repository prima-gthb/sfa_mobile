import uuid

import frappe
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, flt, getdate, nowdate

from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1 import canvass as canvass_api
from sfa_mobile.api.v1 import order as order_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.utils.canvass_credit import CanvassCreditError
from sfa_mobile.utils.context import sfa_server_action
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields


class SFACanvassTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._settings_backup = {
			"mock_location_action": frappe.db.get_single_value("SFA Settings", "mock_location_action"),
			"require_photo": frappe.db.get_single_value("SFA Settings", "require_photo"),
		}
		cls._create_canvass_data()
		cls.addClassCleanup(cls._cleanup_canvass_data)

	@classmethod
	def _create_canvass_data(cls):
		cls.today = nowdate()
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.income_account = frappe.db.get_value("Company", cls.company, "default_income_account")
		cls.expense_account = frappe.db.get_value("Company", cls.company, "default_expense_account")
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.wh_main = cls._create_warehouse("Main", vehicle=False)
		cls.wh_vehicle = cls._create_warehouse("Vehicle", vehicle=True)
		cls.wh_outside = cls._create_warehouse("Outside", vehicle=False)
		cls.wh_secret_vehicle = cls._create_warehouse("SecretVehicle", vehicle=True)

		cls.item_code = f"_TEST-SFA-CANVASS-{cls.suffix}"
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.item_code,
				"item_name": f"_Test SFA Canvass Item {cls.suffix}",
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
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": cls.item_code,
				"price_list": "Standard Selling",
				"price_list_rate": 10000,
				"uom": "Nos",
				"currency": cls.company_currency,
				"valid_from": cls.today,
			}
		).insert()
		cls.stock_entries = [cls._make_stock_receipt(cls.wh_main, 10)]

		# Canvasser
		cls.user_canvasser = cls._make_user("canvass5", ["Sales User", "Canvasser"])
		cls.emp_canvasser = cls._make_employee("canvass5", cls.user_canvasser)
		cls.sp_canvasser = cls._make_sales_person(
			f"_Test SFA SP canvass5 {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_canvasser,
		)
		for allow, value in (
			("Territory", cls.territory_a),
			("Sales Person", cls.sp_canvasser),
			("Warehouse", cls.wh_main),
			("Warehouse", cls.wh_vehicle),
		):
			cls._add_user_permission(cls.user_canvasser, allow, value)

		# Stock User
		cls.user_stock = cls._make_user("stock5", ["Stock User"])
		for warehouse in (cls.wh_main, cls.wh_vehicle):
			cls._add_user_permission(cls.user_stock, "Warehouse", warehouse)
		# Stock user tambahan untuk warehouse terpisah agar bisa menguji batas izin
		cls.user_stock_outside = cls._make_user("stock5b", ["Stock User"])
		cls._add_user_permission(cls.user_stock_outside, "Warehouse", cls.wh_outside)

		# Accounts User
		cls.user_accounts = cls._make_user("accounts5", ["Accounts User"])

		# Manager B untuk uji isolasi tim
		cls.user_manager_b = cls._make_user("manager5b", ["Sales Manager"])
		cls._add_user_permission(cls.user_manager_b, "Sales Person", cls.sp_manager_b)

		# Customer milik canvasser & customer territory lain
		cls.customer_own = cls._make_customer(
			"CV", cls.territory_a, cls.sp_canvasser, lat=-5.1400, lng=119.4300
		)

	@classmethod
	def _create_warehouse(cls, label, vehicle=False):
		payload = {
			"doctype": "Warehouse",
			"warehouse_name": f"_Test SFA CVWH {label} {cls.suffix}",
			"company": cls.company,
		}
		if vehicle:
			payload["warehouse_type"] = "Vehicle"
		doc = frappe.get_doc(payload)
		doc.insert()
		return doc.name

	@classmethod
	def _make_stock_receipt(cls, warehouse, qty):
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
	def _cleanup_canvass_data(cls):
		frappe.set_user("Administrator")
		try:
			session_names = frappe.get_all(
				"Canvass Session", filters={"user": cls.user_canvasser}, pluck="name"
			) or []
			for name in frappe.get_all(
				"Payment Entry",
				filters={
					"custom_sfa_canvass_session": ["in", session_names]
					if session_names
					else ["in", [""]],
				},
				pluck="name",
			) or []:
				try:
					doc = frappe.get_doc("Payment Entry", name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Payment Entry", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for name in frappe.get_all(
				"Payment Entry",
				filters={"custom_sfa_sales_person": cls.sp_canvasser},
				pluck="name",
			) or []:
				try:
					doc = frappe.get_doc("Payment Entry", name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Payment Entry", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			invoice_names = frappe.get_all(
				"Sales Team",
				filters={
					"parenttype": "Sales Invoice",
					"sales_person": cls.sp_canvasser,
				},
				pluck="parent",
			) or []
			invoices = frappe.get_all(
				"Sales Invoice",
				filters={"name": ["in", invoice_names or [""]]},
				fields=["name", "is_return"],
				order_by="is_return desc",
			) or []
			for row in invoices:
				try:
					doc = frappe.get_doc("Sales Invoice", row.name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Sales Invoice", row.name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for name in session_names:
				try:
					frappe.delete_doc("Canvass Session", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			stock_entry_names = set(cls.stock_entries or [])
			stock_entry_names.update(
				frappe.get_all(
					"Stock Entry",
					filters={"custom_sfa_canvass_session": ["is", "set"]},
					pluck="name",
				)
				or []
			)
			for name in stock_entry_names:
				try:
					doc = frappe.get_doc("Stock Entry", name)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Stock Entry", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for nav in frappe.get_all(
				"Sales Invoice",
				filters={"custom_sfa_canvass_session": ["is", "set"]},
				pluck="name",
			) or []:
				try:
					doc = frappe.get_doc("Sales Invoice", nav)
					if doc.docstatus == 1:
						doc.cancel()
					frappe.delete_doc("Sales Invoice", nav, ignore_permissions=True, force=True)
				except Exception:
					pass
			if frappe.db.exists("Customer", cls.customer_own):
				try:
					frappe.delete_doc("Customer", cls.customer_own, ignore_permissions=True, force=True)
				except Exception:
					pass
			for item_price in frappe.get_all(
				"Item Price", filters={"item_code": cls.item_code}, pluck="name"
			) or []:
				try:
					frappe.delete_doc("Item Price", item_price, ignore_permissions=True, force=True)
				except Exception:
					pass
			if frappe.db.exists("Item", cls.item_code):
				try:
					frappe.delete_doc("Item", cls.item_code, ignore_permissions=True, force=True)
				except Exception:
					pass
			for warehouse in (cls.wh_main, cls.wh_vehicle, cls.wh_outside, cls.wh_secret_vehicle):
				if warehouse and frappe.db.exists("Warehouse", warehouse):
					try:
						frappe.delete_doc("Warehouse", warehouse, ignore_permissions=True, force=True)
					except Exception:
						pass
		except Exception:
			pass

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self._savepoint = f"canvass_{uuid.uuid4().hex[:8]}"
		frappe.db.savepoint(self._savepoint)

	def tearDown(self):
		frappe.set_user("Administrator")
		try:
			frappe.db.rollback(save_point=self._savepoint)
		except Exception:
			pass
		super().tearDown()

	def _open_session(self, opening_cash=50000, vehicle=None, session_date=None):
		frappe.set_user(self.user_canvasser)
		result = canvass_api.session_open(
			uuid=str(uuid.uuid4()),
			vehicle_warehouse=vehicle or self.wh_vehicle,
			opening_cash=opening_cash,
			session_date=session_date,
		)
		return result["data"]["session"]["name"]

	def _load_stock(self, session, qty=5, from_warehouse=None, user=None):
		frappe.set_user(user or self.user_stock)
		result = canvass_api.stock_load(
			uuid=str(uuid.uuid4()),
			session=session,
			from_warehouse=from_warehouse or self.wh_main,
			items=[{"item_code": self.item_code, "qty": qty, "uom": "Nos"}],
		)
		return result

	def _invoice(self, session, qty=2, customer=None):
		frappe.set_user(self.user_canvasser)
		result = canvass_api.invoice(
			uuid=str(uuid.uuid4()),
			customer=customer or self.customer_own,
			items=[{"item_code": self.item_code, "qty": qty, "uom": "Nos"}],
			session=session,
		)
		return result

	def _payment(self, invoice_name, amount=None, mode="Cash"):
		frappe.set_user(self.user_canvasser)
		return canvass_api.payment(
			uuid=str(uuid.uuid4()),
			sales_invoice=invoice_name,
			amount=amount,
			mode_of_payment=mode,
			reference_no="TRX-CV",
		)

	def _submit_payment(self, payment_name):
		frappe.set_user(self.user_accounts)
		return billing_api.submit_payment(name=payment_name)

	def _make_noncash_mode(self):
		frappe.set_user("Administrator")
		mode_name = f"SFA Canvass Transfer {self.suffix}"
		if frappe.db.exists("Mode of Payment", mode_name):
			return mode_name
		bank_account = frappe.db.get_value("Company", self.company, "default_bank_account")
		doc = frappe.get_doc(
			{
				"doctype": "Mode of Payment",
				"mode_of_payment": mode_name,
				"type": "Bank",
				"enabled": 1,
				"accounts": [
					{"company": self.company, "default_account": bank_account}
				],
			}
		)
		doc.insert(ignore_permissions=True)
		self.addCleanup(self._delete_noncash_mode, mode_name)
		return mode_name

	def _delete_noncash_mode(self, mode_name):
		frappe.set_user("Administrator")
		if frappe.db.exists("Mode of Payment", mode_name):
			frappe.delete_doc("Mode of Payment", mode_name, ignore_permissions=True, force=True)

	def _approve_and_receive_return(self, name):
		previous = frappe.session.user
		try:
			frappe.set_user(self.user_manager_a)
			doc = frappe.get_doc("Sales Invoice", name)
			apply_workflow(doc, "Setujui Retur")
			doc.reload()
			self.assertEqual(doc.workflow_state, "Disetujui Supervisor")
			self.assertEqual(doc.docstatus, 0)
			frappe.set_user(self.user_stock)
			doc = frappe.get_doc("Sales Invoice", name)
			received = apply_workflow(doc, "Terima Barang")
			received.reload()
			self.assertEqual(received.workflow_state, "Diterima Gudang")
			self.assertEqual(received.docstatus, 1)
			return received
		finally:
			frappe.set_user(previous)

	def _bin_qty(self, warehouse, item_code=None):
		return flt(
			frappe.db.get_value(
				"Bin",
				{"item_code": item_code or self.item_code, "warehouse": warehouse},
				"actual_qty",
			)
		)

	def test_session_open_idempotent_scope_and_close(self):
		payload = {
			"uuid": str(uuid.uuid4()),
			"vehicle_warehouse": self.wh_vehicle,
			"opening_cash": 50000,
			"session_date": self.today,
		}
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.session_open, **payload)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, canvass_api.session_open, **payload)
		frappe.set_user(self.user_canvasser)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.session_open,
			uuid=str(uuid.uuid4()),
			vehicle_warehouse=self.wh_main,
			opening_cash=0,
		)
		self.assertRaises(
			frappe.PermissionError,
			canvass_api.session_open,
			uuid=str(uuid.uuid4()),
			vehicle_warehouse=self.wh_secret_vehicle,
			opening_cash=0,
		)

		opened = canvass_api.session_open(**payload)
		self.assertEqual(opened["status"], "success")
		session = opened["data"]["session"]
		session_name = session["name"]
		self.assertEqual(session["status"], "Open")
		self.assertEqual(session["sales_person"], self.sp_canvasser)
		self.assertEqual(session["employee"], self.emp_canvasser)
		self.assertEqual(session["user"], self.user_canvasser)
		self.assertEqual(session["vehicle_warehouse"], self.wh_vehicle)
		self.assertAlmostEqual(session["opening_cash"], 50000.0, places=2)
		self.assertAlmostEqual(session["cash_expected"], 50000.0, places=2)

		repeat = canvass_api.session_open(**payload)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["session"]["name"], session_name)
		conflict = canvass_api.session_open(
			uuid=payload["uuid"],
			vehicle_warehouse=self.wh_vehicle,
			opening_cash=1000,
			session_date=self.today,
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertTrue(conflict["data"]["conflict"])
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.session_open,
			uuid=str(uuid.uuid4()),
			vehicle_warehouse=self.wh_vehicle,
			opening_cash=0,
			session_date=self.today,
		)
		current = canvass_api.current()["data"]["session"]
		self.assertEqual(current["name"], session_name)
		self.assertEqual(current["status"], "Open")
		detail = canvass_api.session_detail(session_name)["data"]["session"]
		self.assertEqual(detail["name"], session_name)
		own_list = canvass_api.session_list()["data"]["sessions"]
		self.assertIn(session_name, [row["name"] for row in own_list])

		frappe.set_user(self.user_manager_a)
		manager_list = canvass_api.session_list()["data"]["sessions"]
		self.assertIn(session_name, [row["name"] for row in manager_list])
		self.assertEqual(canvass_api.session_detail(session_name)["data"]["session"]["name"], session_name)
		frappe.set_user(self.user_manager_b)
		manager_b_list = canvass_api.session_list()["data"]["sessions"]
		self.assertNotIn(session_name, [row["name"] for row in manager_b_list])
		self.assertRaises(
			frappe.PermissionError, canvass_api.session_detail, session_name
		)
		frappe.set_user(self.user_accounts)
		self.assertIn(
			session_name, [row["name"] for row in canvass_api.session_list()["data"]["sessions"]]
		)
		frappe.set_user(self.user_stock)
		self.assertIn(
			session_name, [row["name"] for row in canvass_api.session_list()["data"]["sessions"]]
		)
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.session_detail, session_name)
		self.assertRaises(frappe.PermissionError, canvass_api.session_list)

		frappe.set_user(self.user_manager_a)
		self.assertRaises(frappe.PermissionError, canvass_api.session_close, name=session_name)
		frappe.set_user(self.user_accounts)
		self.assertRaises(frappe.PermissionError, canvass_api.session_close, name=session_name)

		frappe.set_user(self.user_canvasser)
		closed = canvass_api.session_close(
			name=session_name,
			deposited_amount=50000,
			deposits=[{"mode_of_payment": "Cash", "amount": 50000, "reference_no": "DEP-1"}],
			notes="tutup sesi",
		)["data"]["session"]
		self.assertEqual(closed["status"], "Closed")
		self.assertAlmostEqual(closed["variance_amount"], 0.0, places=2)
		self.assertEqual(len(closed["deposits"]), 1)
		self.assertIsNone(canvass_api.current()["data"]["session"])
		self.assertRaises(frappe.ValidationError, canvass_api.session_close, name=session_name, deposited_amount=0)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.invoice,
			uuid=str(uuid.uuid4()),
			customer=self.customer_own,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			session=session_name,
		)

	def test_stock_load_return_and_permissions(self):
		session = self._open_session()
		load_payload = {
			"uuid": str(uuid.uuid4()),
			"session": session,
			"from_warehouse": self.wh_main,
			"items": [{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
		}
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.stock_load, **load_payload)
		frappe.set_user(self.user_canvasser)
		self.assertRaises(frappe.PermissionError, canvass_api.stock_load, **load_payload)
		frappe.set_user(self.user_stock)
		loaded = canvass_api.stock_load(**load_payload)
		self.assertEqual(loaded["status"], "success")
		entry = loaded["data"]["stock_entry"]
		self.assertEqual(entry["docstatus"], 1)
		self.assertEqual(entry["purpose"], "Material Transfer")
		self.assertEqual(entry["stock_entry_type"], "SFA Canvass Load")
		self.assertEqual(entry["canvass_purpose"], "Load")
		self.assertEqual(entry["custom_sfa_canvass_session"], session)
		self.assertEqual(entry["from_warehouse"], self.wh_main)
		self.assertEqual(entry["to_warehouse"], self.wh_vehicle)
		self.assertEqual(loaded["data"]["session"]["load_stock_entry"], entry["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 5.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 5.0)

		repeat = canvass_api.stock_load(**load_payload)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["stock_entry"]["name"], entry["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 5.0)
		conflict = canvass_api.stock_load(
			uuid=load_payload["uuid"],
			session=session,
			from_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 3, "uom": "Nos"}],
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 5.0)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.stock_load,
			uuid=str(uuid.uuid4()),
			session=session,
			from_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
		)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.stock_load,
			uuid=str(uuid.uuid4()),
			session=session,
			from_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 10, "uom": "Nos"}],
		)
		self.assertRaises(
			frappe.PermissionError,
			canvass_api.stock_load,
			uuid=str(uuid.uuid4()),
			session=session,
			from_warehouse=self.wh_outside,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
		)
		# Direct resource guard: Stock Entry Return saat sesi masih Open harus ditolak
		frappe.set_user("Administrator")
		bad_entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "SFA Canvass Return",
				"purpose": "Material Transfer",
				"company": self.company,
				"from_warehouse": self.wh_main,
				"to_warehouse": self.wh_vehicle,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"custom_sfa_canvass_session": session,
				"items": [
					{
						"item_code": self.item_code,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"s_warehouse": self.wh_main,
						"t_warehouse": self.wh_vehicle,
						"basic_rate": 5000,
					}
				],
			}
		)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.ValidationError, bad_entry.insert)

		# Return stok hanya setelah sesi Closed
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.stock_return,
			uuid=str(uuid.uuid4()),
			session=session,
			to_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
		)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session, deposited_amount=50000, deposits=[])
		return_payload = {
			"uuid": str(uuid.uuid4()),
			"session": session,
			"to_warehouse": self.wh_main,
			"items": [{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
		}
		frappe.set_user(self.user_stock)
		returned = canvass_api.stock_return(**return_payload)
		self.assertEqual(returned["status"], "success")
		return_entry = returned["data"]["stock_entry"]
		self.assertEqual(return_entry["stock_entry_type"], "SFA Canvass Return")
		self.assertEqual(return_entry["canvass_purpose"], "Return")
		self.assertEqual(return_entry["from_warehouse"], self.wh_vehicle)
		self.assertEqual(return_entry["to_warehouse"], self.wh_main)
		self.assertEqual(returned["data"]["session"]["return_stock_entry"], return_entry["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 0.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 10.0)
		again = canvass_api.stock_return(**return_payload)
		self.assertEqual(again["status"], "exists")
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 10.0)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.stock_return,
			uuid=str(uuid.uuid4()),
			session=session,
			to_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
		)
		self.assertRaises(
			frappe.PermissionError,
			canvass_api.stock_return,
			uuid=str(uuid.uuid4()),
			session=session,
			to_warehouse=self.wh_outside,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
		)

	def test_canvass_invoice_stock_pricing_and_guards(self):
		session = self._open_session()
		self._load_stock(session, qty=5)
		payload = {
			"uuid": str(uuid.uuid4()),
			"customer": self.customer_own,
			"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos", "rate": 1}],
			"session": session,
		}
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice, **payload)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice, **payload)
		frappe.set_user(self.user_accounts)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice, **payload)
		frappe.set_user(self.user_manager_a)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice, **payload)

		frappe.set_user(self.user_canvasser)
		created = canvass_api.invoice(**payload)
		self.assertEqual(created["status"], "success")
		invoice = created["data"]["invoice"]
		self.assertEqual(invoice["docstatus"], 1)
		self.assertEqual(invoice["update_stock"], 1)
		self.assertEqual(invoice["set_warehouse"], self.wh_vehicle)
		self.assertEqual(invoice["custom_sfa_canvass_session"], session)
		self.assertEqual(invoice["sales_person"], self.sp_canvasser)
		self.assertAlmostEqual(invoice["grand_total"], 20000.0, places=2)
		self.assertAlmostEqual(invoice["outstanding_amount"], 20000.0, places=2)
		self.assertAlmostEqual(invoice["items"][0]["rate"], 10000.0, places=2)
		self.assertEqual(invoice["items"][0]["warehouse"], self.wh_vehicle)
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 3.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 5.0)

		repeat = canvass_api.invoice(**payload)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["invoice"]["name"], invoice["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 3.0)
		conflict = canvass_api.invoice(
			uuid=payload["uuid"],
			customer=self.customer_own,
			items=[{"item_code": self.item_code, "qty": 3, "uom": "Nos"}],
			session=session,
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 3.0)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.invoice,
			uuid=str(uuid.uuid4()),
			customer=self.customer_own,
			items=[{"item_code": self.item_code, "qty": 4, "uom": "Nos"}],
			session=session,
		)
		self.assertRaises(
			frappe.PermissionError,
			canvass_api.invoice,
			uuid=str(uuid.uuid4()),
			customer=self.customer_b1,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			session=session,
		)
		self.assertRaises(
			frappe.PermissionError,
			canvass_api.invoice,
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			session=session,
		)

		# Guard direct /api/resource via Document API (doc_events)
		def direct_doc(**overrides):
			doc = frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"customer": self.customer_own,
					"company": self.company,
					"posting_date": self.today,
					"due_date": self.today,
					"currency": self.company_currency,
					"conversion_rate": 1,
					"selling_price_list": "Standard Selling",
					"price_list_currency": self.company_currency,
					"plc_conversion_rate": 1,
					"update_stock": 1,
					"set_warehouse": self.wh_vehicle,
					"ignore_pricing_rule": 0,
					"custom_sfa_uuid": str(uuid.uuid4()),
					"custom_sfa_canvass_session": session,
					"sales_team": [
						{
							"sales_person": self.sp_canvasser,
							"allocated_percentage": 100,
						}
					],
					"items": [
						{
							"item_code": self.item_code,
							"qty": 1,
							"uom": "Nos",
							"conversion_factor": 1,
							"rate": 10000,
							"warehouse": self.wh_vehicle,
							"income_account": self.income_account,
							"cost_center": self.cost_center,
						}
					],
				}
			)
			for key, value in overrides.items():
				doc.set(key, value)
			return doc

		self.assertRaises(
			frappe.ValidationError, direct_doc(update_stock=0).insert
		)
		self.assertRaises(
			frappe.ValidationError, direct_doc(set_warehouse=self.wh_main).insert
		)
		bad_price = direct_doc()
		bad_price.items[0].rate = 1
		self.assertRaises(frappe.ValidationError, bad_price.insert)
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 3.0)

	def test_canvass_invoice_rejects_disabled_item(self):
		session = self._open_session()
		self._load_stock(session, qty=5)
		frappe.set_user("Administrator")
		item = frappe.get_doc("Item", self.item_code)
		item.disabled = 1
		item.save()
		try:
			frappe.set_user(self.user_canvasser)
			with self.assertRaises(frappe.ValidationError):
				canvass_api.invoice(
					uuid=str(uuid.uuid4()),
					customer=self.customer_own,
					items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
					session=session,
				)
			uid = str(uuid.uuid4())
			res = sync_api.push(
				operations=[
					{
						"op_uuid": uid,
						"type": "canvass_invoice",
						**sync_owner_fields(self.user_canvasser),
						"payload": {
							"uuid": uid,
							"customer": self.customer_own,
							"session": session,
							"items": [
								{"item_code": self.item_code, "qty": 1, "uom": "Nos"}
							],
						},
					}
				]
			)["data"]
			self.assertEqual(res["results"][0]["status"], "failed")
			self.assertIn("tidak dapat dijual", res["results"][0]["message"])
		finally:
			frappe.set_user("Administrator")
			item.reload()
			item.disabled = 0
			item.save()

	def test_payment_close_reconcile_and_cash_match(self):
		session = self._open_session(opening_cash=50000)
		self._load_stock(session, qty=5)
		invoice = self._invoice(session, qty=2)["data"]["invoice"]
		payment_payload = {
			"uuid": str(uuid.uuid4()),
			"customer": self.customer_own,
			"sales_invoice": invoice["name"],
			"amount": 20000,
			"mode_of_payment": "Cash",
			"reference_no": "TRX-CV",
		}
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.payment, **payment_payload)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, canvass_api.payment, **payment_payload)
		frappe.set_user(self.user_manager_a)
		self.assertRaises(frappe.PermissionError, canvass_api.payment, **payment_payload)

		frappe.set_user(self.user_canvasser)
		created = canvass_api.payment(**payment_payload)
		self.assertEqual(created["status"], "success")
		payment = created["data"]["payment"]
		self.assertEqual(payment["docstatus"], 0)
		self.assertTrue(payment["custom_sfa_receipt_no"].startswith("SFA-RCPT-"))
		self.assertEqual(payment["custom_sfa_canvass_session"], session)
		self.assertEqual(payment["custom_sfa_sales_person"], self.sp_canvasser)
		self.assertEqual(payment["party"], self.customer_own)
		self.assertAlmostEqual(payment["received_amount"], 20000.0, places=2)
		self.assertEqual(payment["references"][0]["reference_name"], invoice["name"])
		repeat = canvass_api.payment(**payment_payload)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["payment"]["name"], payment["name"])
		conflict = canvass_api.payment(
			uuid=payment_payload["uuid"],
			sales_invoice=invoice["name"],
			amount=10000,
			mode_of_payment="Cash",
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertEqual(frappe.db.count("Payment Entry", {"custom_sfa_uuid": payment_payload["uuid"]}), 1)
		self.assertRaises(frappe.PermissionError, billing_api.submit_payment, name=payment["name"])

		frappe.set_user(self.user_accounts)
		submitted = billing_api.submit_payment(name=payment["name"])
		self.assertEqual(submitted["status"], "success")
		self.assertEqual(submitted["data"]["payment"]["docstatus"], 1)
		self.assertAlmostEqual(
			flt(frappe.db.get_value("Sales Invoice", invoice["name"], "outstanding_amount")), 0.0
		)

		frappe.set_user(self.user_canvasser)
		detail = canvass_api.session_detail(session)["data"]["session"]
		self.assertAlmostEqual(detail["total_invoiced"], 20000.0, places=2)
		self.assertAlmostEqual(detail["total_collected"], 20000.0, places=2)
		self.assertAlmostEqual(detail["total_returns"], 0.0, places=2)
		self.assertAlmostEqual(detail["cash_expected"], 70000.0, places=2)
		self.assertEqual(detail["payment_count"], 1)

		frappe.set_user(self.user_canvasser)
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.session_close,
			name=session,
			deposited_amount=70000,
			deposits=[{"mode_of_payment": "Cash", "amount": 60000}],
		)
		closed = canvass_api.session_close(
			name=session,
			deposited_amount=70000,
			deposits=[{"mode_of_payment": "Cash", "amount": 70000, "reference_no": "DEP-1"}],
		)["data"]["session"]
		self.assertEqual(closed["status"], "Closed")
		self.assertAlmostEqual(closed["cash_expected"], 70000.0, places=2)
		self.assertAlmostEqual(closed["variance_amount"], 0.0, places=2)

		frappe.set_user(self.user_accounts)
		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertAlmostEqual(preview["cash_expected"], 70000.0, places=2)
		self.assertAlmostEqual(preview["deposited_amount"], 70000.0, places=2)
		self.assertAlmostEqual(preview["variance_amount"], 0.0, places=2)
		self.assertFalse(preview["ready"])
		self.assertTrue(preview["vehicle_has_stock"])
		self.assertTrue(preview["vehicle_stock"])
		self.assertEqual(preview["draft_invoices"], [])
		self.assertEqual(preview["draft_returns"], [])
		self.assertEqual(preview["draft_payments"], [])
		self.assertEqual(
			frappe.db.get_value("Canvass Session", session, "status"),
			"Closed",
		)
		frappe.set_user(self.user_canvasser)
		self.assertRaises(frappe.PermissionError, canvass_api.session_reconcile_preview, name=session)

		self.assertRaises(frappe.PermissionError, canvass_api.session_reconcile, name=session)
		frappe.set_user(self.user_manager_a)
		self.assertRaises(frappe.PermissionError, canvass_api.session_reconcile, name=session)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, canvass_api.session_reconcile, name=session)
		frappe.set_user(self.user_accounts)
		self.assertRaises(frappe.ValidationError, canvass_api.session_reconcile, name=session)

		self._load_stock_after_close = None
		returned = self._stock_return(session, 3)
		self.assertEqual(returned["status"], "success")
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 0.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 8.0)
		frappe.set_user(self.user_accounts)
		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertTrue(preview["ready"])
		self.assertFalse(preview["vehicle_has_stock"])
		self.assertEqual(preview["vehicle_stock"], [])
		reconciled = canvass_api.session_reconcile(name=session, notes="cocok")["data"]["session"]
		self.assertEqual(reconciled["status"], "Reconciled")
		self.assertEqual(reconciled["reconciled_by"], self.user_accounts)
		self.assertIsNotNone(reconciled["reconciled_at"])
		self.assertEqual(reconciled["reconcile_notes"], "cocok")
		self.assertRaises(frappe.ValidationError, canvass_api.session_reconcile, name=session)

		# Sesi kedua: selisih setoran harus ditolak saat rekonsiliasi
		session2 = self._open_session(opening_cash=10000)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session2, deposited_amount=9000, deposits=[])
		frappe.set_user(self.user_accounts)
		self.assertRaises(frappe.ValidationError, canvass_api.session_reconcile, name=session2)

	def test_session_reconcile_preview_reports_drafts_and_blocks(self):
		session = self._open_session(opening_cash=10000)
		self._load_stock(session, qty=2)
		invoice = self._invoice(session, qty=1)["data"]["invoice"]
		payment = self._payment(invoice["name"], amount=10000, mode="Cash")["data"]["payment"]
		return_payload = {
			"uuid": str(uuid.uuid4()),
			"return_against": invoice["name"],
			"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			"session": session,
		}
		frappe.set_user(self.user_canvasser)
		returned = canvass_api.create_return(**return_payload)["data"]["invoice"]
		self.assertEqual(returned["docstatus"], 0)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session, deposited_amount=10000, deposits=[])
		frappe.set_user(self.user_accounts)
		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertFalse(preview["ready"])
		self.assertTrue(preview["has_draft_payment"])
		self.assertTrue(preview["has_draft_invoice"])
		self.assertFalse(preview["has_variance"])
		self.assertTrue(preview["vehicle_has_stock"])
		self.assertEqual(
			[row["name"] for row in preview["draft_payments"]],
			[payment["name"]],
		)
		self.assertEqual(
			[row["name"] for row in preview["draft_returns"]],
			[returned["name"]],
		)
		self.assertEqual(preview["draft_invoices"], [])
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_reconcile(name=session)
		self.assertEqual(
			frappe.db.get_value("Canvass Session", session, "status"),
			"Closed",
		)

	def _closed_empty_session(self):
		session = self._open_session(opening_cash=0)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session, deposited_amount=0, deposits=[])
		return session

	def _decide_review_log(self, transaction_uuid, decision, reference, reason):
		frappe.set_user("Administrator")
		log_name = frappe.db.get_value(
			"Queue Action Log",
			{"transaction_uuid": transaction_uuid, "action_type": "Review"},
			"name",
		)
		self.assertTrue(log_name)
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", log_name)
		doc.decision = decision
		doc.decision_reference = reference
		doc.decision_reason = reason
		doc.save()
		return log_name

	def test_push_skips_decided_transaction_and_returns_decision(self):
		closed = self._closed_empty_session()
		first_uuid = str(uuid.uuid4())
		first_op = {
			"op_uuid": first_uuid,
			"type": "canvass_invoice",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": first_uuid,
				"customer": self.customer_own,
				"session": closed,
				"payment_type": "Cash",
				"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			},
		}
		frappe.set_user(self.user_canvasser)
		first = sync_api.push(operations=[first_op])["data"]["results"][0]
		self.assertEqual(first["status"], "failed")
		self._decide_review_log(
			first_uuid, "Ditolak", "REF-DITOLAK", "Sesi sudah ditutup"
		)

		session2 = self._open_session(opening_cash=0)
		self._load_stock(session2, qty=4)
		fixed_op = {
			**first_op,
			"payload": {**first_op["payload"], "session": session2},
		}
		frappe.set_user(self.user_canvasser)
		retry = sync_api.push(operations=[fixed_op])["data"]["results"][0]
		self.assertEqual(retry["status"], "failed")
		self.assertEqual(retry.get("error_code"), "queue_decision_final")
		self.assertEqual(retry["data"]["queue_decision"]["decision"], "Ditolak")
		self.assertEqual(
			retry["data"]["queue_decision"]["decision_reference"], "REF-DITOLAK"
		)
		self.assertIn("REF-DITOLAK", retry["message"])
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": first_uuid})
		)

		second_uuid = str(uuid.uuid4())
		second_op = {
			**first_op,
			"op_uuid": second_uuid,
			"payload": {
				**first_op["payload"],
				"uuid": second_uuid,
				"session": closed,
			},
		}
		frappe.set_user(self.user_canvasser)
		second = sync_api.push(operations=[second_op])["data"]["results"][0]
		self.assertEqual(second["status"], "failed")
		self._decide_review_log(
			second_uuid, "Sudah Dicatat", "ACC-SINV-MANUAL", "Dicatat manual"
		)
		fixed_second = {
			**second_op,
			"payload": {**second_op["payload"], "session": session2},
		}
		frappe.set_user(self.user_canvasser)
		retry2 = sync_api.push(operations=[fixed_second])["data"]["results"][0]
		self.assertEqual(retry2["status"], "failed")
		self.assertEqual(retry2.get("error_code"), "queue_decision_final")
		self.assertEqual(
			retry2["data"]["queue_decision"]["decision"], "Sudah Dicatat"
		)
		self.assertEqual(
			retry2["data"]["queue_decision"]["decision_reference"],
			"ACC-SINV-MANUAL",
		)
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": second_uuid})
		)

	def test_push_success_closes_review_log_and_prevents_decision(self):
		closed = self._closed_empty_session()
		invoice_uuid = str(uuid.uuid4())
		operation = {
			"op_uuid": invoice_uuid,
			"type": "canvass_invoice",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": invoice_uuid,
				"customer": self.customer_own,
				"session": closed,
				"payment_type": "Cash",
				"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			},
		}
		frappe.set_user(self.user_canvasser)
		failed = sync_api.push(operations=[operation])["data"]["results"][0]
		self.assertEqual(failed["status"], "failed")
		session2 = self._open_session(opening_cash=0)
		self._load_stock(session2, qty=2)
		fixed = {
			**operation,
			"payload": {**operation["payload"], "session": session2},
		}
		frappe.set_user(self.user_canvasser)
		success = sync_api.push(operations=[fixed])["data"]["results"][0]
		self.assertEqual(success["status"], "success")
		frappe.set_user("Administrator")
		self.assertTrue(
			frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": invoice_uuid})
		)
		log_name = frappe.db.get_value(
			"Queue Action Log",
			{"transaction_uuid": invoice_uuid, "action_type": "Review"},
			"name",
		)
		self.assertEqual(
			frappe.db.get_value("Queue Action Log", log_name, "review_closed"), 1
		)
		self.assertIsNotNone(
			frappe.db.get_value("Queue Action Log", log_name, "review_closed_at")
		)
		frappe.set_user(self.user_manager_a)
		doc = frappe.get_doc("Queue Action Log", log_name)
		doc.decision = "Ditolak"
		doc.decision_reference = "REF-LATE"
		doc.decision_reason = "Tidak boleh diputuskan"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_online_endpoints_follow_queue_decision(self):
		closed = self._closed_empty_session()
		invoice_uuid = str(uuid.uuid4())
		invoice_op = {
			"op_uuid": invoice_uuid,
			"type": "canvass_invoice",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": invoice_uuid,
				"customer": self.customer_own,
				"session": closed,
				"payment_type": "Cash",
				"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			},
		}
		frappe.set_user(self.user_canvasser)
		sync_api.push(operations=[invoice_op])
		self._decide_review_log(
			invoice_uuid, "Ditolak", "REF-ONLINE", "Ditolak online"
		)
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError) as ctx:
			canvass_api.invoice(uuid=invoice_uuid)
		self.assertIn("Ditolak", str(ctx.exception))
		self.assertIn("REF-ONLINE", str(ctx.exception))
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": invoice_uuid})
		)

		pay_uuid = str(uuid.uuid4())
		pay_op = {
			"op_uuid": pay_uuid,
			"type": "canvass_payment",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": pay_uuid,
				"customer": self.customer_own,
				"session": closed,
				"amount": 1000,
				"mode_of_payment": "Cash",
			},
		}
		frappe.set_user(self.user_canvasser)
		sync_api.push(operations=[pay_op])
		self._decide_review_log(
			pay_uuid, "Sudah Dicatat", "ACC-PAY-REF", "Dicatat manual"
		)
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError) as ctx_pay:
			canvass_api.payment(uuid=pay_uuid)
		self.assertIn("Sudah Dicatat", str(ctx_pay.exception))
		self.assertIn("ACC-PAY-REF", str(ctx_pay.exception))

		entry_uuid = str(uuid.uuid4())
		entry_op = {
			"op_uuid": entry_uuid,
			"type": "payment_entry_draft",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": entry_uuid,
				"customer": self.customer_own,
				"canvass_session": closed,
				"amount": 1000,
				"mode_of_payment": "Cash",
			},
		}
		frappe.set_user(self.user_canvasser)
		sync_api.push(operations=[entry_op])
		self._decide_review_log(
			entry_uuid, "Ditolak", "REF-PAY", "Ditolak online"
		)
		frappe.set_user(self.user_canvasser)
		from sfa_mobile.api.v1 import billing as billing_api

		with self.assertRaises(frappe.ValidationError) as ctx_entry:
			billing_api.payment_draft(uuid=entry_uuid)
		self.assertIn("Ditolak", str(ctx_entry.exception))
		frappe.set_user("Administrator")
		self.assertFalse(
			frappe.db.exists("Payment Entry", {"custom_sfa_uuid": entry_uuid})
		)

	def test_late_deposit_on_closed_session_recalculates_and_reconciles(self):
		session = self._open_session(opening_cash=10000)
		frappe.set_user(self.user_canvasser)
		closed = canvass_api.session_close(
			name=session,
			deposited_amount=9000,
			deposits=[
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 9000,
					"reference_no": "DEP-1",
				}
			],
		)["data"]["session"]
		self.assertAlmostEqual(closed["variance_amount"], 1000.0, places=2)

		frappe.set_user(self.user_accounts)
		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertTrue(preview["has_variance"])
		self.assertFalse(preview["ready"])
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_reconcile(name=session)
		payment_before = frappe.db.count("Payment Entry")
		journal_before = frappe.db.count("Journal Entry")

		late_uuid = str(uuid.uuid4())
		payload = {
			"uuid": late_uuid,
			"reason": "Setoran kurang, diselesaikan susulan",
			"deposits": [
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 1000,
					"reference_no": "DEP-2",
				}
			],
		}
		result = canvass_api.session_late_deposit(name=session, **payload)
		self.assertEqual(result["status"], "success")
		data = result["data"]
		self.assertAlmostEqual(data["deposited_amount"], 10000.0, places=2)
		self.assertAlmostEqual(data["variance_amount"], 0.0, places=2)
		self.assertFalse(data["overpaid"])
		self.assertFalse(data["requires_decision"])
		deposits = data["session"]["deposits"]
		self.assertEqual(len(deposits), 2)
		old_row, new_row = deposits
		self.assertAlmostEqual(old_row["amount"], 9000.0, places=2)
		self.assertEqual(old_row["reference_no"], "DEP-1")
		self.assertFalse(old_row["recorded_by"])
		self.assertFalse(old_row["reason"])
		self.assertAlmostEqual(new_row["amount"], 1000.0, places=2)
		self.assertEqual(new_row["reference_no"], "DEP-2")
		self.assertEqual(new_row["recorded_by"], self.user_accounts)
		self.assertEqual(new_row["reason"], "Setoran kurang, diselesaikan susulan")
		self.assertEqual(new_row["late_deposit_uuid"], late_uuid)
		self.assertEqual(str(getdate(new_row["deposit_date"])), str(getdate(self.today)))
		self.assertEqual(frappe.db.count("Payment Entry"), payment_before)
		self.assertEqual(frappe.db.count("Journal Entry"), journal_before)

		replay = canvass_api.session_late_deposit(name=session, **payload)
		self.assertEqual(replay["status"], "exists")
		self.assertEqual(len(replay["data"]["session"]["deposits"]), 2)
		self.assertAlmostEqual(replay["data"]["deposited_amount"], 10000.0, places=2)

		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertTrue(preview["ready"])
		reconciled = canvass_api.session_reconcile(name=session)["data"]["session"]
		self.assertEqual(reconciled["status"], "Reconciled")
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_late_deposit(
				name=session,
				uuid=str(uuid.uuid4()),
				reason="Terlambat",
				deposits=[
					{
						"deposit_date": self.today,
						"mode_of_payment": "Cash",
						"amount": 100,
						"reference_no": "DEP-X",
					}
				],
			)

	def test_late_deposit_permissions_and_old_rows_immutable(self):
		session = self._open_session(opening_cash=10000)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(
			name=session,
			deposited_amount=9000,
			deposits=[
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 9000,
					"reference_no": "DEP-1",
				}
			],
		)
		kwargs = {
			"name": session,
			"uuid": str(uuid.uuid4()),
			"reason": "Koreksi setoran",
			"deposits": [
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 1000,
					"reference_no": "DEP-2",
				}
			],
		}
		with self.assertRaises(frappe.PermissionError):
			canvass_api.session_late_deposit(**kwargs)
		frappe.set_user(self.user_manager_a)
		with self.assertRaises(frappe.PermissionError):
			canvass_api.session_late_deposit(**kwargs)
		frappe.set_user(self.user_stock)
		with self.assertRaises(frappe.PermissionError):
			canvass_api.session_late_deposit(**kwargs)

		frappe.set_user("Administrator")
		user_doc = frappe.get_doc("User", self.user_canvasser)
		user_doc.add_roles("Accounts User")
		try:
			frappe.set_user(self.user_canvasser)
			with self.assertRaises(frappe.PermissionError):
				canvass_api.session_late_deposit(**kwargs)
		finally:
			frappe.set_user("Administrator")
			user_doc.reload()
			user_doc.remove_roles("Accounts User")

		frappe.set_user(self.user_accounts)
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_late_deposit(
				name=session,
				uuid=str(uuid.uuid4()),
				reason="Tanpa referensi",
				deposits=[
					{
						"deposit_date": self.today,
						"mode_of_payment": "Cash",
						"amount": 1000,
					}
				],
			)
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_late_deposit(
				name=session,
				uuid=str(uuid.uuid4()),
				reason="",
				deposits=[
					{
						"deposit_date": self.today,
						"mode_of_payment": "Cash",
						"amount": 1000,
						"reference_no": "DEP-2",
					}
				],
			)
		canvass_api.session_late_deposit(**kwargs)

		doc = frappe.get_doc("Canvass Session", session)
		doc.deposits[0].amount = 5000
		doc.deposited_amount = 6000
		with sfa_server_action("canvass_session", "late_deposit"):
			with self.assertRaises(frappe.ValidationError):
				doc.save()

		doc = frappe.get_doc("Canvass Session", session)
		doc.remove(doc.deposits[0])
		doc.deposited_amount = 1000
		with sfa_server_action("canvass_session", "late_deposit"):
			with self.assertRaises(frappe.ValidationError):
				doc.save()

		open_session = self._open_session(opening_cash=5000)
		frappe.set_user(self.user_accounts)
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_late_deposit(
				name=open_session,
				uuid=str(uuid.uuid4()),
				reason="Sesi masih Open",
				deposits=[
					{
						"deposit_date": self.today,
						"mode_of_payment": "Cash",
						"amount": 1000,
						"reference_no": "DEP-OPEN",
					}
				],
			)

	def test_late_deposit_overpayment_reported_not_auto_resolved(self):
		session = self._open_session(opening_cash=10000)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(
			name=session,
			deposited_amount=9000,
			deposits=[
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 9000,
					"reference_no": "DEP-1",
				}
			],
		)
		frappe.set_user(self.user_accounts)
		payment_before = frappe.db.count("Payment Entry")
		journal_before = frappe.db.count("Journal Entry")
		result = canvass_api.session_late_deposit(
			name=session,
			uuid=str(uuid.uuid4()),
			reason="Setoran berlebih belum diputuskan",
			deposits=[
				{
					"deposit_date": self.today,
					"mode_of_payment": "Cash",
					"amount": 3000,
					"reference_no": "DEP-OVER",
				}
			],
		)
		self.assertEqual(result["status"], "success")
		data = result["data"]
		self.assertAlmostEqual(data["deposited_amount"], 12000.0, places=2)
		self.assertAlmostEqual(data["variance_amount"], -2000.0, places=2)
		self.assertTrue(data["overpaid"])
		self.assertTrue(data["requires_decision"])
		self.assertAlmostEqual(data["overpayment_amount"], 2000.0, places=2)
		self.assertEqual(data["session"]["status"], "Closed")
		self.assertEqual(frappe.db.count("Payment Entry"), payment_before)
		self.assertEqual(frappe.db.count("Journal Entry"), journal_before)
		preview = canvass_api.session_reconcile_preview(name=session)["data"]["preview"]
		self.assertTrue(preview["has_variance"])
		self.assertFalse(preview["ready"])
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_reconcile(name=session)

	def _stock_return(self, session, qty):
		frappe.set_user(self.user_stock)
		return canvass_api.stock_return(
			uuid=str(uuid.uuid4()),
			session=session,
			to_warehouse=self.wh_main,
			items=[{"item_code": self.item_code, "qty": qty, "uom": "Nos"}],
		)

	def test_return_totals_and_stock(self):
		session = self._open_session(opening_cash=50000)
		self._load_stock(session, qty=5)
		invoice = self._invoice(session, qty=3)["data"]["invoice"]
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 2.0)
		return_payload = {
			"uuid": str(uuid.uuid4()),
			"return_against": invoice["name"],
			"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			"session": session,
		}
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.create_return, **return_payload)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, canvass_api.create_return, **return_payload)
		frappe.set_user(self.user_manager_a)
		self.assertRaises(frappe.PermissionError, canvass_api.create_return, **return_payload)

		frappe.set_user(self.user_canvasser)
		created = canvass_api.create_return(**return_payload)
		self.assertEqual(created["status"], "success")
		return_invoice = created["data"]["invoice"]
		self.assertTrue(return_invoice["is_return"])
		self.assertEqual(return_invoice["docstatus"], 0)
		self.assertEqual(return_invoice["workflow_state"], "Menunggu Supervisor")
		self.assertEqual(return_invoice["return_against"], invoice["name"])
		self.assertEqual(return_invoice["update_stock"], 1)
		self.assertEqual(return_invoice["set_warehouse"], self.wh_vehicle)
		self.assertEqual(return_invoice["custom_sfa_canvass_session"], session)
		self.assertEqual(return_invoice["sales_person"], self.sp_canvasser)
		self.assertAlmostEqual(return_invoice["items"][0]["qty"], -1.0, places=2)
		self.assertAlmostEqual(return_invoice["items"][0]["rate"], 10000.0, places=2)
		# Barang belum diterima gudang sampai supervisor setuju dan gudang menerima.
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 2.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 5.0)

		repeat = canvass_api.create_return(**return_payload)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["invoice"]["name"], return_invoice["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 2.0)
		conflict = canvass_api.create_return(
			uuid=return_payload["uuid"],
			return_against=invoice["name"],
			items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			session=session,
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.create_return,
			uuid=str(uuid.uuid4()),
			return_against=invoice["name"],
			items=[{"item_code": self.item_code, "qty": 5, "uom": "Nos"}],
			session=session,
		)

		pending = canvass_api.session_detail(session)["data"]["session"]
		self.assertAlmostEqual(pending["total_returns"], 0.0, places=2)
		self.assertEqual(len(pending["pending_returns"]), 1)
		self.assertEqual(pending["pending_returns"][0]["name"], return_invoice["name"])

		# Bypass server: gudang tidak boleh submit sebelum aksi Terima Barang.
		frappe.set_user(self.user_stock)
		draft_return = frappe.get_doc("Sales Invoice", return_invoice["name"])
		draft_return.flags.ignore_permissions = True
		with self.assertRaises(frappe.ValidationError):
			draft_return.submit()
		# Pembuat retur tidak boleh menyetujui sendiri.
		frappe.set_user(self.user_canvasser)
		draft_return = frappe.get_doc("Sales Invoice", return_invoice["name"])
		with self.assertRaises(frappe.ValidationError):
			apply_workflow(draft_return, "Setujui Retur")
		frappe.set_user(self.user_canvasser)

		self._approve_and_receive_return(return_invoice["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 3.0)
		self.assertAlmostEqual(self._bin_qty(self.wh_main), 5.0)

		detail = canvass_api.session_detail(session)["data"]["session"]
		self.assertAlmostEqual(detail["total_invoiced"], 30000.0, places=2)
		self.assertAlmostEqual(detail["total_returns"], 10000.0, places=2)
		# Nota kredit tidak mengurangi kas; hanya pengembalian uang nyata (Payment Entry Pay).
		self.assertAlmostEqual(detail["cash_expected"], 50000.0, places=2)
		self.assertEqual(detail["return_count"], 1)
		self.assertEqual(len(detail["invoices"]), 1)
		self.assertEqual(len(detail["returns"]), 1)
		self.assertEqual(len(detail["pending_returns"]), 0)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session, deposited_amount=50000, deposits=[])
		self.assertRaises(
			frappe.ValidationError,
			canvass_api.create_return,
			uuid=str(uuid.uuid4()),
			return_against=invoice["name"],
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			session=session,
		)

	def test_refund_pay_payment_entry_reduces_cash_only_with_real_refund(self):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		from sfa_mobile.utils.canvass import validate_canvass_payment_entry

		session = self._open_session(opening_cash=50000)
		self._load_stock(session, qty=5)
		invoice = self._invoice(session, qty=3)["data"]["invoice"]
		return_invoice = canvass_api.create_return(
			uuid=str(uuid.uuid4()),
			return_against=invoice["name"],
			items=[{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
			session=session,
		)["data"]["invoice"]
		self._approve_and_receive_return(return_invoice["name"])

		frappe.set_user(self.user_canvasser)
		detail = canvass_api.session_detail(session)["data"]["session"]
		self.assertAlmostEqual(detail["total_returns"], 10000.0, places=2)
		self.assertAlmostEqual(detail["cash_expected"], 50000.0, places=2)

		cash_account = frappe.db.get_value(
			"Mode of Payment Account",
			{"parent": "Cash", "company": self.company},
			"default_account",
		)
		frappe.set_user(self.user_accounts)
		pay = get_payment_entry(
			"Sales Invoice",
			return_invoice["name"],
			bank_account=cash_account,
		)
		self.assertEqual(pay.payment_type, "Pay")
		pay.mode_of_payment = "Cash"
		pay.custom_sfa_canvass_session = session
		pay.custom_sfa_sales_person = self.sp_canvasser
		pay.custom_sfa_uuid = str(uuid.uuid4())
		pay.insert()
		pay.submit()

		frappe.set_user(self.user_canvasser)
		detail = canvass_api.session_detail(session)["data"]["session"]
		self.assertAlmostEqual(detail["total_returns"], 10000.0, places=2)
		self.assertAlmostEqual(detail["cash_collected"], -10000.0, places=2)
		self.assertAlmostEqual(detail["cash_expected"], 40000.0, places=2)
		self.assertEqual(detail["payment_count"], 1)

		# Receive atas nota kredit ditolak.
		frappe.set_user(self.user_accounts)
		bad_receive = get_payment_entry(
			"Sales Invoice",
			return_invoice["name"],
			bank_account=cash_account,
		)
		bad_receive.payment_type = "Receive"
		bad_receive.custom_sfa_canvass_session = session
		bad_receive.custom_sfa_sales_person = self.sp_canvasser
		bad_receive.custom_sfa_uuid = str(uuid.uuid4())
		with self.assertRaises(frappe.ValidationError):
			validate_canvass_payment_entry(bad_receive)
		# Pay atas invoice penjualan biasa ditolak.
		bad_pay = get_payment_entry(
			"Sales Invoice",
			invoice["name"],
			bank_account=cash_account,
		)
		bad_pay.payment_type = "Pay"
		bad_pay.custom_sfa_canvass_session = session
		bad_pay.custom_sfa_sales_person = self.sp_canvasser
		bad_pay.custom_sfa_uuid = str(uuid.uuid4())
		with self.assertRaises(frappe.ValidationError):
			validate_canvass_payment_entry(bad_pay)

		# Retur tidak bisa dibayar lewat API payment canvass.
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError):
			canvass_api.payment(
				uuid=str(uuid.uuid4()),
				sales_invoice=return_invoice["name"],
				amount=10000,
				mode_of_payment="Cash",
			)
		canvass_api.session_close(name=session, deposited_amount=40000, deposits=[])

	def test_session_direct_rest_mutations_blocked(self):
		from frappe.client import set_value

		session = self._open_session(opening_cash=50000)
		frappe.set_user(self.user_canvasser)
		direct = frappe.get_doc(
			{
				"doctype": "Canvass Session",
				"uuid": str(uuid.uuid4()),
				"session_date": self.today,
				"sales_person": self.sp_canvasser,
				"employee": self.emp_canvasser,
				"user": self.user_canvasser,
				"company": self.company,
				"vehicle_warehouse": self.wh_vehicle,
				"status": "Open",
				"opening_cash": 1000,
			}
		)
		with self.assertRaises(frappe.PermissionError):
			direct.insert()
		with self.assertRaises(frappe.PermissionError):
			set_value("Canvass Session", session, "status", "Closed")
		with self.assertRaises(frappe.PermissionError):
			set_value("Canvass Session", session, "opening_cash", 999999)

		frappe.set_user(self.user_accounts)
		doc = frappe.get_doc("Canvass Session", session)
		doc.status = "Reconciled"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

		frappe.set_user(self.user_accounts)
		with self.assertRaises(frappe.PermissionError):
			canvass_api.session_close(name=session, deposited_amount=50000, deposits=[])

		# Pembuat sesi yang diberi role Accounts User tetap tidak boleh merekonsiliasi sendiri.
		frappe.set_user("Administrator")
		user_doc = frappe.get_doc("User", self.user_canvasser)
		user_doc.add_roles("Accounts User")
		try:
			frappe.set_user(self.user_canvasser)
			canvass_api.session_close(name=session, deposited_amount=50000, deposits=[])
			with self.assertRaises(frappe.PermissionError):
				canvass_api.session_reconcile(name=session)
		finally:
			frappe.set_user("Administrator")
			user_doc.reload()
			user_doc.remove_roles("Accounts User")

	def test_sync_push_history_and_vehicle_stock(self):
		session = self._open_session()
		self._load_stock(session, qty=8)
		invoice_uuid = str(uuid.uuid4())
		operation = {
			"op_uuid": str(uuid.uuid4()),
			"type": "canvass_invoice",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": invoice_uuid,
				"session": session,
				"customer": self.customer_own,
				"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			},
		}
		frappe.set_user(self.user_canvasser)
		pushed = sync_api.push(operations=[operation])["data"]
		self.assertEqual(pushed["results"][0]["status"], "success")
		invoice = pushed["results"][0]["data"]["invoice"]
		self.assertEqual(invoice["custom_sfa_canvass_session"], session)
		repeat = sync_api.push(operations=[operation])["data"]
		self.assertEqual(repeat["results"][0]["status"], "exists")
		self.assertEqual(repeat["results"][0]["data"]["invoice"]["name"], invoice["name"])
		self.assertEqual(frappe.db.count("Sales Invoice", {"custom_sfa_uuid": invoice_uuid}), 1)
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 6.0)

		return_operation = {
			"op_uuid": str(uuid.uuid4()),
			"type": "canvass_return",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": str(uuid.uuid4()),
				"return_against": invoice["name"],
				"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				"session": session,
			},
		}
		returned = sync_api.push(operations=[return_operation])["data"]
		self.assertEqual(returned["results"][0]["status"], "success")
		returned_invoice = returned["results"][0]["data"]["invoice"]
		self.assertEqual(returned_invoice["return_against"], invoice["name"])
		self.assertEqual(returned_invoice["docstatus"], 0)
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 6.0)
		self._approve_and_receive_return(returned_invoice["name"])
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), 7.0)

		payment_operation = {
			"op_uuid": str(uuid.uuid4()),
			"type": "canvass_payment",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": str(uuid.uuid4()),
				"sales_invoice": invoice["name"],
				"amount": 20000,
				"mode_of_payment": "Cash",
				"reference_no": "SYNC-CV",
			},
		}
		paid = sync_api.push(operations=[payment_operation])["data"]
		self.assertEqual(paid["results"][0]["status"], "success")
		payment = paid["results"][0]["data"]["payment"]
		self.assertEqual(payment["custom_sfa_canvass_session"], session)
		self.assertEqual(payment["docstatus"], 0)
		paid_repeat = sync_api.push(operations=[payment_operation])["data"]
		self.assertEqual(paid_repeat["results"][0]["status"], "exists")
		self.assertEqual(paid_repeat["results"][0]["data"]["payment"]["name"], payment["name"])

		history = canvass_api.history()["data"]
		self.assertIn(session, [row["name"] for row in history["sessions"]])
		self.assertIn(invoice["name"], [row["name"] for row in history["invoices"]])
		self.assertIn(returned["results"][0]["data"]["invoice"]["name"], [row["name"] for row in history["invoices"]])
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.history)

		frappe.set_user(self.user_canvasser)
		warehouses = canvass_api.vehicle_warehouses()["data"]
		vehicle_names = [row["name"] for row in warehouses["vehicle_warehouses"]]
		self.assertIn(self.wh_vehicle, vehicle_names)
		self.assertNotIn(self.wh_secret_vehicle, vehicle_names)
		self.assertIn(self.wh_main, [row["name"] for row in warehouses["warehouses"]])
		stock = canvass_api.vehicle_stock()["data"]
		self.assertEqual(stock["warehouse"], self.wh_vehicle)
		self.assertAlmostEqual(stock["items"][0]["actual_qty"], 7.0)

		detail = canvass_api.invoice_detail(invoice["name"])["data"]["invoice"]
		self.assertEqual(detail["name"], invoice["name"])
		self.assertEqual(len(detail["items"]), 1)
		self.assertEqual(detail["items"][0]["warehouse"], self.wh_vehicle)
		self.assertAlmostEqual(detail["grand_total"], 20000.0, places=2)
		self.assertIn("payments", detail)
		frappe.set_user(self.user_manager_a)
		self.assertEqual(
			canvass_api.invoice_detail(invoice["name"])["data"]["invoice"]["name"], invoice["name"]
		)
		frappe.set_user(self.user_manager_b)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice_detail, invoice["name"])
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, canvass_api.invoice_detail, invoice["name"])
		frappe.set_user(self.user_stock)
		stock_view = canvass_api.vehicle_stock(session=session)["data"]
		self.assertAlmostEqual(stock_view["items"][0]["actual_qty"], 7.0)
		self.assertRaises(
			frappe.PermissionError, canvass_api.vehicle_stock, warehouse=self.wh_outside
		)

	def _credit_customer(self, credit_limit=0, payment_terms=None, tag="CR"):
		frappe.set_user("Administrator")
		customer = self._make_customer(
			tag, self.territory_a, self.sp_canvasser, lat=-5.1400, lng=119.4300
		)
		if credit_limit or payment_terms:
			doc = frappe.get_doc("Customer", customer)
			if credit_limit:
				doc.append("credit_limits", {"company": self.company, "credit_limit": credit_limit})
			if payment_terms:
				doc.payment_terms = payment_terms
			doc.save()
		return customer

	def _make_payment_terms_template(self, days=30):
		frappe.set_user("Administrator")
		unique = uuid.uuid4().hex[:8]
		term = frappe.get_doc(
			{
				"doctype": "Payment Term",
				"payment_term_name": f"_Test CV Term {unique}",
				"invoice_portion": 100,
				"due_date_based_on": "Day(s) after invoice date",
				"credit_days": days,
			}
		).insert()
		template = frappe.get_doc(
			{
				"doctype": "Payment Terms Template",
				"template_name": f"_Test CV Template {unique}",
				"terms": [
					{
						"payment_term": term.name,
						"invoice_portion": 100,
						"due_date_based_on": "Day(s) after invoice date",
						"credit_days": days,
					}
				],
			}
		).insert()
		return template.name

	def _set_credit_settings(self, **values):
		frappe.set_user("Administrator")
		doc = frappe.get_single("SFA Settings")
		for key, value in values.items():
			doc.set(key, value)
		doc.save()

	def _invoice_with_type(self, session, customer, qty, payment_type):
		frappe.set_user(self.user_canvasser)
		return canvass_api.invoice(
			uuid=str(uuid.uuid4()),
			customer=customer,
			items=[{"item_code": self.item_code, "qty": qty, "uom": "Nos"}],
			session=session,
			payment_type=payment_type,
		)

	def test_canvass_credit_limit_and_due_date_rules(self):
		template = self._make_payment_terms_template(30)
		customer = self._credit_customer(credit_limit=15000, payment_terms=template, tag="LIM")
		self._set_credit_settings(
			credit_limit_action="Block",
			overdue_invoice_action="Warn",
			canvass_cash_exempt_from_credit=0,
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=50000,
		)
		session = self._open_session()
		self._load_stock(session, qty=5)
		vehicle_before = self._bin_qty(self.wh_vehicle)
		uid = str(uuid.uuid4())
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(CanvassCreditError) as blocked:
			canvass_api.invoice(
				uuid=uid,
				customer=customer,
				items=[{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
				session=session,
				payment_type="Credit",
			)
		self.assertEqual(getattr(blocked.exception, "error_code", None), "canvass_credit_blocked")
		self.assertIn("Limit piutang canvass", str(blocked.exception))
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": uid}))
		self.assertAlmostEqual(self._bin_qty(self.wh_vehicle), vehicle_before)

		free_customer = self._credit_customer(payment_terms=template, tag="DUE")
		created = self._invoice_with_type(session, free_customer, 2, "Credit")
		self.assertEqual(created["status"], "success")
		invoice = created["data"]["invoice"]
		self.assertEqual(invoice["custom_sfa_canvass_payment_type"], "Credit")
		self.assertEqual(getdate(invoice["due_date"]), getdate(add_days(self.today, 30)))
		self.assertEqual(invoice["custom_sfa_credit_flag"], 0)
		self.assertEqual(invoice["custom_sfa_requires_escalation"], 0)

	def test_canvass_cash_requires_recorded_cash_before_close(self):
		customer = self._credit_customer(credit_limit=25000, tag="CASH")
		self._set_credit_settings(
			credit_limit_action="Block",
			overdue_invoice_action="Warn",
			canvass_cash_exempt_from_credit=0,
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=50000,
		)
		session = self._open_session(opening_cash=0)
		self._load_stock(session, qty=5)
		created = self._invoice_with_type(session, customer, 2, "Cash")
		self.assertEqual(created["status"], "success")
		invoice = created["data"]["invoice"]
		self.assertEqual(invoice["custom_sfa_canvass_payment_type"], "Cash")
		self.assertEqual(getdate(invoice["due_date"]), getdate(self.today))

		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError) as unsettled:
			canvass_api.session_close(name=session, deposited_amount=0, deposits=[])
		self.assertIn("belum lunas dengan Payment Entry tunai", str(unsettled.exception))
		self.assertIn(invoice["name"], str(unsettled.exception))

		draft = self._payment(invoice["name"], amount=20000, mode="Cash")["data"]["payment"]
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError):
			canvass_api.session_close(name=session, deposited_amount=20000, deposits=[])
		self._submit_payment(draft["name"])
		frappe.set_user(self.user_canvasser)
		closed = canvass_api.session_close(
			name=session,
			deposited_amount=20000,
			deposits=[{"mode_of_payment": "Cash", "amount": 20000, "reference_no": "CASH-CV"}],
		)["data"]["session"]
		self.assertEqual(closed["status"], "Closed")
		self.assertAlmostEqual(closed["cash_expected"], 20000.0, places=2)
		frappe.set_user("Administrator")
		self.assertAlmostEqual(
			flt(frappe.db.get_value("Sales Invoice", invoice["name"], "outstanding_amount")),
			0.0,
			places=2,
		)

	def test_canvass_paid_cash_excluded_from_split_only_when_setting_enabled(self):
		self._set_credit_settings(
			credit_limit_action="Warn",
			overdue_invoice_action="Warn",
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=25000,
		)
		for enabled, expect_flag in ((0, 1), (1, 0)):
			customer = self._credit_customer(tag=f"EX{enabled}")
			self._set_credit_settings(canvass_cash_exempt_from_credit=enabled)
			session = self._open_session(opening_cash=0)
			self._load_stock(session, qty=5)
			cash_invoice = self._invoice_with_type(session, customer, 2, "Cash")["data"]["invoice"]
			draft = self._payment(cash_invoice["name"], amount=20000, mode="Cash")["data"]["payment"]
			self._submit_payment(draft["name"])
			credit_invoice = self._invoice_with_type(session, customer, 2, "Credit")["data"]["invoice"]
			self.assertEqual(
				credit_invoice["custom_sfa_split_invoice_flag"], expect_flag
			)
			if expect_flag:
				self.assertEqual(credit_invoice["custom_sfa_split_invoice_count"], 2)
				self.assertAlmostEqual(
					credit_invoice["custom_sfa_split_invoice_total"], 40000.0, places=2
				)
			frappe.set_user(self.user_canvasser)
			canvass_api.session_close(name=session, deposited_amount=20000, deposits=[])

	def test_canvass_credit_split_combined_orders_and_invoices(self):
		self._set_credit_settings(
			credit_limit_action="Warn",
			overdue_invoice_action="Warn",
			canvass_cash_exempt_from_credit=0,
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=50000,
		)
		customer = self._credit_customer(tag="SPL")
		frappe.set_user(self.user_canvasser)
		order = order_api.create_draft(
			uuid=str(uuid.uuid4()),
			customer=customer,
			items=[{"item_code": self.item_code, "qty": 3, "uom": "Nos"}],
			warehouse=self.wh_main,
		)
		self.assertEqual(order["status"], "success")
		self.assertAlmostEqual(order["data"]["order"]["grand_total"], 30000.0, places=2)
		session = self._open_session(opening_cash=0)
		self._load_stock(session, qty=5)
		first = self._invoice_with_type(session, customer, 1, "Credit")["data"]["invoice"]
		self.assertEqual(first["custom_sfa_split_invoice_flag"], 0)
		second = self._invoice_with_type(session, customer, 2, "Credit")["data"]["invoice"]
		self.assertEqual(second["custom_sfa_split_invoice_flag"], 1)
		self.assertEqual(second["custom_sfa_split_invoice_count"], 3)
		self.assertAlmostEqual(second["custom_sfa_split_invoice_total"], 60000.0, places=2)
		self.assertEqual(second["custom_sfa_requires_escalation"], 1)
		self.assertIn("split_invoice", second["custom_sfa_escalation_reason"])

	def test_rejected_offline_canvass_invoice_logged_for_supervisor_review(self):
		customer = self._credit_customer(credit_limit=15000, tag="OFF")
		self._set_credit_settings(
			credit_limit_action="Block",
			overdue_invoice_action="Warn",
			canvass_cash_exempt_from_credit=0,
			split_invoice_window_hours=24,
			split_invoice_threshold_amount=50000,
		)
		session = self._open_session()
		self._load_stock(session, qty=5)
		op_uuid = str(uuid.uuid4())
		operation = {
			"op_uuid": op_uuid,
			"type": "canvass_invoice",
			**sync_owner_fields(self.user_canvasser),
			"payload": {
				"uuid": op_uuid,
				"customer": customer,
				"session": session,
				"payment_type": "Credit",
				"items": [{"item_code": self.item_code, "qty": 2, "uom": "Nos"}],
			},
		}
		frappe.set_user(self.user_canvasser)
		result = sync_api.push(operations=[operation])["data"]["results"][0]
		self.assertEqual(result["status"], "failed")
		self.assertEqual(result.get("error_code"), "canvass_credit_blocked")
		self.assertIn("Limit piutang canvass", result.get("message") or "")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Sales Invoice", {"custom_sfa_uuid": op_uuid}))
		logs = frappe.get_all(
			"Queue Action Log",
			filters={"transaction_uuid": op_uuid},
			fields=["name", "action_type", "transaction_type", "user", "reason", "local_payload"],
		)
		self.assertEqual(len(logs), 1)
		self.assertEqual(logs[0].action_type, "Review")
		self.assertEqual(logs[0].transaction_type, "canvass_invoice")
		self.assertEqual(logs[0].user, self.user_canvasser)
		self.assertIn("Limit piutang canvass", logs[0].reason)
		self.assertIn(customer, logs[0].local_payload)

		frappe.set_user(self.user_canvasser)
		replay = sync_api.push(operations=[operation])["data"]["results"][0]
		self.assertEqual(replay["status"], "failed")
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.count("Queue Action Log", {"transaction_uuid": op_uuid}), 1
		)

	def test_closed_session_rejections_logged_for_supervisor_review(self):
		session = self._open_session(opening_cash=10000)
		frappe.set_user(self.user_canvasser)
		canvass_api.session_close(name=session, deposited_amount=10000, deposits=[])
		invoice_uuid = str(uuid.uuid4())
		payment_uuid = str(uuid.uuid4())
		entry_payment_uuid = str(uuid.uuid4())
		operations = [
			{
				"op_uuid": invoice_uuid,
				"type": "canvass_invoice",
				**sync_owner_fields(self.user_canvasser),
				"payload": {
					"uuid": invoice_uuid,
					"customer": self.customer_own,
					"session": session,
					"payment_type": "Cash",
					"items": [{"item_code": self.item_code, "qty": 1, "uom": "Nos"}],
				},
			},
			{
				"op_uuid": payment_uuid,
				"type": "canvass_payment",
				**sync_owner_fields(self.user_canvasser),
				"payload": {
					"uuid": payment_uuid,
					"customer": self.customer_own,
					"session": session,
					"amount": 1000,
					"mode_of_payment": "Cash",
				},
			},
			{
				"op_uuid": entry_payment_uuid,
				"type": "payment_entry_draft",
				**sync_owner_fields(self.user_canvasser),
				"payload": {
					"uuid": entry_payment_uuid,
					"customer": self.customer_own,
					"canvass_session": session,
					"amount": 1000,
					"mode_of_payment": "Cash",
				},
			},
		]
		results = sync_api.push(operations=operations)["data"]["results"]
		self.assertEqual([row["status"] for row in results], ["failed", "failed", "failed"])
		for row in results:
			self.assertIn("Open", row["message"])
		frappe.set_user("Administrator")
		for uuid_value, op_type in (
			(invoice_uuid, "canvass_invoice"),
			(payment_uuid, "canvass_payment"),
			(entry_payment_uuid, "payment_entry_draft"),
		):
			logs = frappe.get_all(
				"Queue Action Log",
				filters={"transaction_uuid": uuid_value},
				fields=[
					"action_type",
					"transaction_type",
					"reason",
					"local_payload",
					"user",
				],
			)
			self.assertEqual(len(logs), 1, op_type)
			self.assertEqual(logs[0].action_type, "Review", op_type)
			self.assertEqual(logs[0].transaction_type, op_type)
			self.assertEqual(logs[0].user, self.user_canvasser)
			self.assertIn("Open", logs[0].reason)
			self.assertIn(uuid_value, logs[0].local_payload)
			if op_type != "payment_entry_draft":
				self.assertIn(session, logs[0].local_payload)

	def test_canvass_noncash_payment_requires_transfer_proof(self):
		session = self._open_session()
		self._load_stock(session, qty=5)
		invoice = self._invoice(session, qty=2)["data"]["invoice"]
		mode = self._make_noncash_mode()
		frappe.set_user(self.user_canvasser)
		with self.assertRaises(frappe.ValidationError) as missing:
			canvass_api.payment(
				uuid=str(uuid.uuid4()),
				sales_invoice=invoice["name"],
				amount=20000,
				mode_of_payment=mode,
				reference_no="TRX-CV-NOPROOF",
				reference_date=self.today,
			)
		self.assertIn("Foto bukti transfer wajib diisi", str(missing.exception))

		photo = self.make_photo(self.user_canvasser, "cv-proof")
		paid = canvass_api.payment(
			uuid=str(uuid.uuid4()),
			sales_invoice=invoice["name"],
			amount=20000,
			mode_of_payment=mode,
			reference_no="TRX-CV-PROOF",
			reference_date=self.today,
			transfer_proof=photo,
		)
		self.assertEqual(paid["status"], "success")
		payment = paid["data"]["payment"]
		self.assertEqual(payment["custom_sfa_transfer_proof"], photo)
		file_row = frappe.db.get_value(
			"File",
			{"file_url": photo},
			["is_private", "attached_to_doctype", "attached_to_name"],
			as_dict=True,
		)
		self.assertEqual(file_row.is_private, 1)
		self.assertEqual(file_row.attached_to_doctype, "Payment Entry")
		self.assertEqual(file_row.attached_to_name, payment["name"])
		submitted = self._submit_payment(payment["name"])
		self.assertEqual(submitted["status"], "success")

		# Pembayaran canvass offline dengan foto lewat sync.push.
		second_invoice = self._invoice(session, qty=1)["data"]["invoice"]
		frappe.set_user(self.user_canvasser)
		sync_photo = self.make_photo(self.user_canvasser, "cv-proof-sync")
		sync_uuid = str(uuid.uuid4())
		op = {
			"op_uuid": sync_uuid,
			"type": "canvass_payment",
			**sync_owner_fields(),
			"payload": {
				"uuid": sync_uuid,
				"session": session,
				"sales_invoice": second_invoice["name"],
				"amount": 10000,
				"mode_of_payment": mode,
				"reference_no": "TRX-CV-SYNC",
				"reference_date": self.today,
				"photo": sync_photo,
			},
		}
		pushed = sync_api.push(operations=[op])["data"]
		self.assertEqual(pushed["results"][0]["status"], "success")
		self.assertEqual(
			pushed["results"][0]["data"]["payment"]["custom_sfa_transfer_proof"],
			sync_photo,
		)
