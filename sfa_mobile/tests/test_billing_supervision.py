import uuid
from datetime import timedelta

import frappe
from frappe.utils import add_days, flt, get_datetime, getdate, now_datetime, nowdate

from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1 import dashboard as dashboard_api
from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import supervision as supervision_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.context import sfa_server_action
from sfa_mobile.utils.supervision import get_target_amount

DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
MONTHS = [
	"January",
	"February",
	"March",
	"April",
	"May",
	"June",
	"July",
	"August",
	"September",
	"October",
	"November",
	"December",
]


class SFAStage4TestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._settings_backup = {
			"mock_location_action": frappe.db.get_single_value("SFA Settings", "mock_location_action"),
			"require_photo": frappe.db.get_single_value("SFA Settings", "require_photo"),
		}
		settings = frappe.get_single("SFA Settings")
		settings.mock_location_action = "Warn"
		settings.require_photo = 0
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
		cls.now_dt = now_datetime()
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.income_account = frappe.db.get_value("Company", cls.company, "default_income_account")
		cls.expense_account = frappe.db.get_value("Company", cls.company, "default_expense_account")
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.fiscal_year = frappe.db.get_value(
			"Fiscal Year",
			{"year_start_date": ["<=", str(cls.today)], "year_end_date": [">=", str(cls.today)]},
			"name",
		)

		# Tim manager B untuk uji isolasi tim
		cls.user_manager_b = cls._make_user("manager4b", ["Sales Manager"])
		cls._add_user_permission(cls.user_manager_b, "Sales Person", cls.sp_manager_b)

		# Akun Accounts User dan Stock User
		cls.user_accounts = cls._make_user("accounts4", ["Accounts User"])
		cls.user_stock = cls._make_user("stock4", ["Stock User"])

		# Canvasser dengan Sales Person sendiri di tim A
		cls.user_canvasser4 = cls._make_user("canvasser4", ["Sales User", "Canvasser"])
		cls.emp_canvasser4 = cls._make_employee("canvasser4", cls.user_canvasser4)
		cls.sp_canvasser4 = cls._make_sales_person(
			f"_Test SFA SP canvasser4 {cls.suffix}",
			parent=cls.sp_manager_a,
			is_group=0,
			employee=cls.emp_canvasser4,
		)
		cls._add_user_permission(cls.user_canvasser4, "Territory", cls.territory_a)
		cls._add_user_permission(cls.user_canvasser4, "Sales Person", cls.sp_canvasser4)

		# Item non-stok untuk billing dan order
		cls.bill_item = f"_TEST-SFA-BILL-{cls.suffix}"
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.bill_item,
				"item_name": f"_Test SFA Billing Item {cls.suffix}",
				"item_group": "Services",
				"stock_uom": "Nos",
				"is_stock_item": 0,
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
				"item_code": cls.bill_item,
				"price_list": "Standard Selling",
				"price_list_rate": 50000,
				"uom": "Nos",
				"currency": cls.company_currency,
				"valid_from": add_days(cls.today, -40),
				"valid_upto": add_days(cls.today, 40),
			}
		).insert()

		# Target Sales Person sales1 (Desember penuh = 31 hari)
		cls.distribution = f"_Test SFA Dist {cls.suffix}"
		percentages = []
		current_month = cls.today.strftime("%B").title()
		for month in MONTHS:
			percentages.append(
				{
					"month": month,
					"percentage_allocation": 100.0 if month == current_month else 0.0,
				}
			)
		frappe.get_doc(
			{
				"doctype": "Monthly Distribution",
				"distribution_id": cls.distribution,
				"fiscal_year": cls.fiscal_year,
				"percentages": percentages,
			}
		).insert()
		sp_doc = frappe.get_doc("Sales Person", cls.sp_sales1)
		sp_doc.append(
			"targets",
			{
				"fiscal_year": cls.fiscal_year,
				"distribution_id": cls.distribution,
				"target_amount": 310000,
				"target_qty": 0,
			},
		)
		sp_doc.save()
		cls.sp_sales1_doc = sp_doc

		# Faktur penjualan submitted
		cls.invoices = []
		cls.inv_overdue = cls._make_invoice(
			"customer_a1",
			cls.sp_sales1,
			posting_date=add_days(cls.today, -20),
			due_date=add_days(cls.today, -5),
			qty=2,
			custom_sales_person=cls.sp_sales1,
		)
		cls.inv_pay = cls._make_invoice(
			"customer_a1",
			cls.sp_sales1,
			posting_date=cls.today,
			due_date=add_days(cls.today, 10),
			qty=3,
			custom_sales_person=cls.sp_sales1,
		)
		cls.inv_sync = cls._make_invoice(
			"customer_a1",
			cls.sp_sales1,
			posting_date=cls.today,
			due_date=add_days(cls.today, 10),
			qty=1,
			custom_sales_person=cls.sp_sales1,
		)
		# Faktur tanpa Sales Team -> atribusi dari Customer (fallback)
		cls.inv_fallback = cls._make_invoice(
			"customer_a2",
			cls.sp_sales1,
			posting_date=cls.today,
			due_date=add_days(cls.today, 10),
			qty=1,
			custom_sales_person=None,
		)
		cls.inv_sales2 = cls._make_invoice(
			"customer_sales2",
			cls.sp_sales2,
			posting_date=cls.today,
			due_date=add_days(cls.today, 10),
			qty=2,
			custom_sales_person=cls.sp_sales2,
		)
		cls.inv_b = cls._make_invoice(
			"customer_b1",
			cls.sp_sales_b,
			posting_date=cls.today,
			due_date=add_days(cls.today, 10),
			qty=2,
			custom_sales_person=cls.sp_sales_b,
		)

		# Kunjungan (Store Visit) today
		cls.visit1 = cls._make_visit(
			cls.customer_a1,
			cls.sp_sales1,
			cls.emp_sales1,
			cls.user_sales1,
			checkin_time=f"{cls.today} 09:00:00",
			checkout_time=f"{cls.today} 10:00:00",
			lat=-5.20,
			lng=119.50,
			has_order=1,
			is_mock=1,
			gps_status="Off",
		)
		cls.visit2 = cls._make_visit(
			cls.customer_a2,
			cls.sp_sales1,
			cls.emp_sales1,
			cls.user_sales1,
			checkin_time=f"{cls.today} 11:00:00",
			checkout_time=f"{cls.today} 11:30:00",
			lat=-5.1400,
			lng=119.4400,
			has_order=0,
			no_order_reason="Toko Tutup",
		)
		cls.visit_b = cls._make_visit(
			cls.customer_b1,
			cls.sp_sales_b,
			cls.emp_sales_b,
			cls.user_sales_b,
			checkin_time=f"{cls.today} 10:00:00",
			checkout_time=f"{cls.today} 10:30:00",
			lat=-5.1400,
			lng=119.5000,
			has_order=0,
			no_order_reason="Stok Masih Ada",
		)

		# Route Plan dengan 1 stop hari ini untuk sales1 customer_a1
		week_start = add_days(cls.today, -cls.today.weekday())
		cls.route_plan = frappe.get_doc(
			{
				"doctype": "Route Plan",
				"company": cls.company,
				"sales_person": cls.sp_sales1,
				"user": cls.user_sales1,
				"week_start_date": week_start,
				"week_end_date": add_days(week_start, 6),
				"week_of_month": min(4, ((cls.today.day - 1) // 7) + 1),
				"status": "Published",
				"stops": [
					{
						"visit_date": cls.today,
						"sequence": 1,
						"customer": cls.customer_a1,
						"customer_name": frappe.db.get_value("Customer", cls.customer_a1, "customer_name"),
						"territory": cls.territory_a,
						"latitude": -5.1400,
						"longitude": 119.4300,
						"visit_frequency": "1x/minggu",
					}
				],
			}
		).insert()

		# Sales Order submitted belum ditagih, tertaut ke visit1 untuk effective call
		cls.sales_order = cls._make_sales_order(
			cls.customer_a1,
			cls.sp_sales1,
			store_visit=cls.visit1,
		)

		# Absensi
		cls.checkin_sales1 = cls._make_checkin(
			cls.emp_sales1,
			"IN",
			f"{cls.today} 08:00:00",
			cls.sp_sales1,
			is_mock=0,
		)
		cls.checkout_sales1 = cls._make_checkin(
			cls.emp_sales1,
			"OUT",
			f"{cls.today} 17:00:00",
			cls.sp_sales1,
			is_mock=0,
		)
		cls.checkin_sales2 = cls._make_checkin(
			cls.emp_sales2,
			"IN",
			f"{cls.today} 08:05:00",
			cls.sp_sales2,
			is_mock=1,
		)

		# Consent dan lokasi
		cls.consent_sales1 = frappe.get_doc(
			{
				"doctype": "Location Consent",
				"user": cls.user_sales1,
				"employee": cls.emp_sales1,
				"sales_person": cls.sp_sales1,
				"consent_given": 1,
				"consent_version": "v1",
				"consented_at": cls.now_dt,
			}
		).insert()
		cls.location_before_checkin = cls._make_location(
			cls.emp_sales1,
			cls.user_sales1,
			cls.sp_sales1,
			f"{cls.today} 07:00:00",
			-5.1401,
			119.4301,
			bypass_validate=True,
		)
		cls.location_inside_window = cls._make_location(
			cls.emp_sales1,
			cls.user_sales1,
			cls.sp_sales1,
			f"{cls.today} 09:30:00",
			-5.1415,
			119.4315,
		)
		# Lokasi sales2 tanpa consent
		cls.location_no_consent = cls._make_location(
			cls.emp_sales2,
			cls.user_sales2,
			cls.sp_sales2,
			f"{cls.today} 09:00:00",
			-5.1410,
			119.4310,
			bypass_validate=True,
		)

		# Sync Log
		cls.sync_log = frappe.get_doc(
			{
				"doctype": "Sync Log",
				"sync_uuid": str(uuid.uuid4()),
				"user": cls.user_sales1,
				"device_id": "test-device",
				"app_version": "1.0.0",
				"sync_type": "Push",
				"started_at": cls.now_dt,
				"finished_at": cls.now_dt,
				"status": "Success",
				"total_records": 1,
				"success_records": 1,
				"failed_records": 0,
				"conflicts": 0,
			}
		).insert()

	@classmethod
	def _make_invoice(cls, customer_attr, sales_person, posting_date, due_date, qty, custom_sales_person):
		customer = getattr(cls, customer_attr)
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": customer,
				"company": cls.company,
				"posting_date": posting_date,
				"set_posting_time": 1,
				"due_date": due_date,
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"items": [
					{
						"item_code": cls.bill_item,
						"qty": qty,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": 50000,
						"income_account": cls.income_account,
						"cost_center": cls.cost_center,
					}
				],
			}
		)
		if custom_sales_person:
			doc.append(
				"sales_team",
				{
					"sales_person": custom_sales_person,
					"allocated_percentage": 100,
				},
			)
		doc.insert()
		doc.submit()
		cls.invoices.append(
			{
				"name": doc.name,
				"customer": customer,
				"sales_person": custom_sales_person or sales_person,
				"posting_date": str(getdate(posting_date)),
				"due_date": str(getdate(doc.due_date)),
				"grand_total": flt(doc.base_grand_total),
			}
		)
		return doc.name

	@classmethod
	def _make_visit(
		cls,
		customer,
		sales_person,
		employee,
		user,
		checkin_time,
		checkout_time,
		lat,
		lng,
		has_order,
		no_order_reason=None,
		is_mock=0,
		gps_status="On",
	):
		customer_doc = frappe.get_doc("Customer", customer)
		doc = frappe.get_doc(
			{
				"doctype": "Store Visit",
				"uuid": str(uuid.uuid4()),
				"sales_person": sales_person,
				"employee": employee,
				"user": user,
				"company": cls.company,
				"customer": customer,
				"customer_name": customer_doc.customer_name,
				"territory": customer_doc.territory,
				"status": "Completed",
				"checkin_time": checkin_time,
				"checkout_time": checkout_time,
				"checkin_latitude": lat,
				"checkin_longitude": lng,
				"checkin_accuracy": 10,
				"checkout_latitude": lat,
				"checkout_longitude": lng,
				"checkout_accuracy": 10,
				"checkin_is_mock": is_mock,
				"gps_status": gps_status,
				"has_order": has_order,
				"no_order_reason": no_order_reason,
			}
		)
		with sfa_server_action("store_visit", "fixture"):
			doc.insert()
		return doc.name

	@classmethod
	def _make_sales_order(cls, customer, sales_person, store_visit=None):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": customer,
				"company": cls.company,
				"transaction_date": cls.today,
				"delivery_date": add_days(cls.today, 1),
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"custom_sfa_store_visit": store_visit,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"sales_team": [
					{"sales_person": sales_person, "allocated_percentage": 100}
				],
				"items": [
					{
						"item_code": cls.bill_item,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": 50000,
						"delivery_date": add_days(cls.today, 1),
					}
				],
			}
		)
		doc.insert()
		doc.submit()
		return doc.name

	@classmethod
	def _make_checkin(cls, employee, log_type, time_value, sales_person, is_mock=0):
		doc = frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"log_type": log_type,
				"time": time_value,
				"device_id": "test-device",
				"custom_sfa_sales_person": sales_person,
				"custom_sfa_is_mock_location": is_mock,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_location(cls, employee, user, sales_person, recorded_at, lat, lng, bypass_validate=False):
		doc = frappe.get_doc(
			{
				"doctype": "Location Log",
				"point_uuid": str(uuid.uuid4()),
				"user": user,
				"employee": employee,
				"sales_person": sales_person,
				"recorded_at": recorded_at,
				"latitude": lat,
				"longitude": lng,
				"accuracy": 8,
				"speed": 0,
				"is_mock_location": 0,
				"device_id": "test-device",
			}
		)
		if bypass_validate:
			doc.flags.ignore_validate = True
		doc.insert()
		return doc.name

	@classmethod
	def _cleanup_stage4_data(cls):
		frappe.set_user("Administrator")
		payment_names = frappe.get_all(
			"Payment Entry",
			filters={
				"custom_sfa_uuid": ["is", "set"],
				"custom_sfa_sales_person": [
					"in",
					[cls.sp_sales1, cls.sp_sales2, cls.sp_sales_b, cls.sp_canvasser4],
				],
			},
			pluck="name",
		)
		for name in payment_names or []:
			try:
				doc = frappe.get_doc("Payment Entry", name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Payment Entry", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		scoped_sales_persons = [
			cls.sp_sales1,
			cls.sp_sales2,
			cls.sp_sales_b,
			cls.sp_canvasser4,
		]
		for name in set(
			frappe.get_all(
				"Sales Team",
				filters={
					"parenttype": "Sales Invoice",
					"sales_person": ["in", scoped_sales_persons],
				},
				pluck="parent",
			)
			or []
		):
			try:
				doc = frappe.get_doc("Sales Invoice", name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Sales Invoice", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for invoice in getattr(cls, "invoices", []):
			if not frappe.db.exists("Sales Invoice", invoice["name"]):
				continue
			try:
				doc = frappe.get_doc("Sales Invoice", invoice["name"])
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Sales Invoice", doc.name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for name in frappe.get_all(
			"Sales Team",
			filters={
				"parenttype": "Sales Order",
				"sales_person": ["in", scoped_sales_persons],
			},
			pluck="parent",
		) or []:
			try:
				doc = frappe.get_doc("Sales Order", name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Sales Order", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for doctype in (
			"Store Visit",
			"Route Plan",
			"Location Log",
			"Location Consent",
		):
			names = frappe.get_all(
				doctype,
				filters={
					"sales_person": [
						"in",
						[cls.sp_sales1, cls.sp_sales2, cls.sp_sales_b, cls.sp_canvasser4],
					]
				},
				pluck="name",
			) or []
			for name in names:
				try:
					frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
				except Exception:
					pass
		if getattr(cls, "sync_log", None):
			for name in frappe.get_all("Sync Log", filters={"user": cls.user_sales1}, pluck="name") or []:
				try:
					frappe.delete_doc("Sync Log", name, ignore_permissions=True, force=True)
				except Exception:
					pass
		for employee in (cls.emp_sales1, cls.emp_sales2, cls.emp_sales_b, getattr(cls, "emp_canvasser4", None)):
			if not employee:
				continue
			for name in frappe.get_all("Employee Checkin", filters={"employee": employee}, pluck="name") or []:
				try:
					frappe.delete_doc("Employee Checkin", name, ignore_permissions=True, force=True)
				except Exception:
					pass
		for item_price in frappe.get_all(
			"Item Price", filters={"item_code": getattr(cls, "bill_item", "")}, pluck="name"
		) or []:
			try:
				frappe.delete_doc("Item Price", item_price, ignore_permissions=True, force=True)
			except Exception:
				pass
		if getattr(cls, "bill_item", None) and frappe.db.exists("Item", cls.bill_item):
			try:
				frappe.delete_doc("Item", cls.bill_item, ignore_permissions=True, force=True)
			except Exception:
				pass
		if getattr(cls, "distribution", None) and frappe.db.exists("Monthly Distribution", cls.distribution):
			try:
				frappe.delete_doc(
					"Monthly Distribution", cls.distribution, ignore_permissions=True, force=True
				)
			except Exception:
				pass

	def _all_sales1_totals(self):
		total = sum(
			row["grand_total"]
			for row in self.invoices
			if row["sales_person"] == self.sp_sales1 and row["posting_date"] == str(self.today)
		)
		return round(total, 2)

	def _month_sales1_totals(self):
		month_start = getdate(self.today).replace(day=1)
		return round(
			sum(
				row["grand_total"]
				for row in self.invoices
				if row["sales_person"] == self.sp_sales1
				and getdate(row["posting_date"]).replace(day=1) == month_start
			),
			2,
		)

	def test_outlet_history_orders_and_invoices(self):
		frappe.set_user(self.user_sales1)
		res = outlet_api.history(self.customer_a1, limit=50)["data"]
		order_names = {row["name"] for row in res["orders"]}
		self.assertIn(self.sales_order, order_names)
		invoice_names = {row["name"] for row in res["invoices"]}
		for name in (self.inv_overdue, self.inv_pay, self.inv_sync):
			self.assertIn(name, invoice_names)
		self.assertNotIn(self.inv_sales2, invoice_names)
		self.assertNotIn(self.inv_b, invoice_names)
		overdue_row = next(row for row in res["invoices"] if row["name"] == self.inv_overdue)
		self.assertAlmostEqual(overdue_row["outstanding_amount"], flt(
			frappe.db.get_value("Sales Invoice", self.inv_overdue, "outstanding_amount")
		))

		frappe.set_user(self.user_sales2)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.history(self.customer_a1, limit=50)

		frappe.set_user(self.user_manager_a)
		team = outlet_api.history(self.customer_a1, limit=50)["data"]
		self.assertIn(self.inv_overdue, {row["name"] for row in team["invoices"]})

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			outlet_api.history(self.customer_b1)

	def test_billing_outstanding_scope_and_overdue(self):
		frappe.set_user(self.user_sales1)
		result = billing_api.outstanding()["data"]
		names = [row["name"] for row in result["invoices"]]
		self.assertIn(self.inv_overdue, names)
		self.assertIn(self.inv_fallback, names)
		self.assertNotIn(self.inv_sales2, names)
		self.assertNotIn(self.inv_b, names)
		self.assertTrue(all(row["sales_person"] == self.sp_sales1 for row in result["invoices"]))
		overdue_row = next(row for row in result["invoices"] if row["name"] == self.inv_overdue)
		self.assertTrue(overdue_row["is_overdue"])
		self.assertGreaterEqual(overdue_row["days_overdue"], 1)
		only_overdue = billing_api.outstanding(only_overdue=1)["data"]
		self.assertIn(self.inv_overdue, [row["name"] for row in only_overdue["invoices"]])
		self.assertNotIn(self.inv_pay, [row["name"] for row in only_overdue["invoices"]])
		self.assertGreaterEqual(only_overdue["summary"]["overdue_outstanding"], overdue_row["outstanding_amount"])

		frappe.set_user(self.user_sales2)
		sales2_names = [row["name"] for row in billing_api.outstanding()["data"]["invoices"]]
		self.assertEqual(sales2_names, [self.inv_sales2])

		frappe.set_user(self.user_manager_a)
		team_names = [row["name"] for row in billing_api.outstanding()["data"]["invoices"]]
		self.assertIn(self.inv_overdue, team_names)
		self.assertIn(self.inv_sales2, team_names)
		self.assertNotIn(self.inv_b, team_names)
		filtered = billing_api.outstanding(sales_person=self.sp_sales2)["data"]["invoices"]
		self.assertEqual([row["name"] for row in filtered], [self.inv_sales2])

		frappe.set_user(self.user_manager_b)
		team_b_names = [row["name"] for row in billing_api.outstanding()["data"]["invoices"]]
		self.assertEqual(team_b_names, [self.inv_b])

		frappe.set_user(self.user_accounts)
		accounts_names = [row["name"] for row in billing_api.outstanding()["data"]["invoices"]]
		self.assertIn(self.inv_overdue, accounts_names)
		self.assertIn(self.inv_sales2, accounts_names)
		self.assertIn(self.inv_b, accounts_names)

		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, billing_api.outstanding)

		frappe.set_user(self.user_canvasser4)
		self.assertEqual(billing_api.outstanding()["data"]["invoices"], [])
		frappe.set_user(self.user_sales1)
		self.assertRaises(
			frappe.PermissionError,
			billing_api.outstanding,
			sales_person=self.sp_sales2,
		)

	def test_billing_payment_modes(self):
		frappe.set_user(self.user_sales1)
		result = billing_api.payment_modes()["data"]
		self.assertEqual(result["company"], self.company)
		modes = {row["mode_of_payment"]: row for row in result["modes_of_payment"]}
		self.assertIn("Cash", modes)
		self.assertTrue(modes["Cash"]["default_account"])
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, billing_api.payment_modes)

	def test_billing_payment_draft_idempotency_and_submit(self):
		payment_uuid = str(uuid.uuid4())
		frappe.set_user(self.user_sales1)
		created = billing_api.payment_draft(
			uuid=payment_uuid,
			customer=self.customer_a1,
			sales_invoice=self.inv_pay,
			mode_of_payment="Cash",
			reference_no="TRX-TEST",
			remarks="uji tahap 4",
		)
		self.assertEqual(created["status"], "success")
		payment = created["data"]["payment"]
		payment_name = payment["name"]
		self.assertEqual(payment["docstatus"], 0)
		self.assertEqual(payment["custom_sfa_sales_person"], self.sp_sales1)
		self.assertEqual(payment["party"], self.customer_a1)
		self.assertAlmostEqual(payment["received_amount"], flt(self.inv_pay_total()), places=2)
		self.assertEqual(payment["mode_of_payment"], "Cash")
		self.assertEqual(len(payment["references"]), 1)
		self.assertEqual(payment["references"][0]["reference_name"], self.inv_pay)

		repeat = billing_api.payment_draft(
			uuid=payment_uuid,
			customer=self.customer_a1,
			sales_invoice=self.inv_pay,
			mode_of_payment="Cash",
			reference_no="TRX-TEST",
			remarks="uji tahap 4",
		)
		self.assertEqual(repeat["status"], "exists")
		self.assertEqual(repeat["data"]["payment"]["name"], payment_name)
		self.assertEqual(
			frappe.db.count("Payment Entry", {"custom_sfa_uuid": payment_uuid}), 1
		)

		conflict = billing_api.payment_draft(
			uuid=payment_uuid,
			customer=self.customer_a1,
			sales_invoice=self.inv_pay,
			amount=1000,
			mode_of_payment="Cash",
		)
		self.assertEqual(conflict["status"], "conflict")
		self.assertTrue(conflict["data"]["conflict"])

		frappe.set_user(self.user_sales2)
		self.assertRaises(
			frappe.PermissionError,
			billing_api.payment_draft,
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			sales_invoice=self.inv_pay,
			mode_of_payment="Cash",
		)
		frappe.set_user(self.user_manager_a)
		self.assertRaises(
			frappe.PermissionError,
			billing_api.payment_draft,
			uuid=str(uuid.uuid4()),
			customer=self.customer_a1,
			sales_invoice=self.inv_pay,
			mode_of_payment="Cash",
		)
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, billing_api.submit_payment, name=payment_name)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, billing_api.payment_draft_list)
		self.assertRaises(frappe.PermissionError, billing_api.submit_payment, name=payment_name)

		frappe.set_user(self.user_accounts)
		drafts = billing_api.payment_draft_list(status="draft")["data"]["payments"]
		self.assertIn(payment_name, [row["name"] for row in drafts])
		detail = billing_api.payment_draft_detail(name=payment_name)["data"]["payment"]
		self.assertEqual(detail["name"], payment_name)
		submitted = billing_api.submit_payment(name=payment_name)
		self.assertEqual(submitted["status"], "success")
		self.assertEqual(submitted["data"]["payment"]["docstatus"], 1)
		again = billing_api.submit_payment(name=payment_name)
		self.assertEqual(again["status"], "exists")
		invoice_doc = frappe.get_doc("Sales Invoice", self.inv_pay)
		self.assertEqual(flt(invoice_doc.outstanding_amount), 0.0)
		submitted_list = billing_api.payment_draft_list(status="submitted")["data"]["payments"]
		self.assertIn(payment_name, [row["name"] for row in submitted_list])

		frappe.set_user(self.user_sales1)
		own_list = billing_api.payment_draft_list()["data"]["payments"]
		self.assertIn(payment_name, [row["name"] for row in own_list])
		frappe.set_user(self.user_sales2)
		other_list = billing_api.payment_draft_list()["data"]["payments"]
		self.assertNotIn(payment_name, [row["name"] for row in other_list])

	def inv_pay_total(self):
		return next(row["grand_total"] for row in self.invoices if row["name"] == self.inv_pay)

	def test_billing_sync_push_payment_draft(self):
		payment_uuid = str(uuid.uuid4())
		operation = {
			"op_uuid": str(uuid.uuid4()),
			"type": "payment_entry_draft",
			**sync_owner_fields(self.user_sales1),
			"payload": {
				"uuid": payment_uuid,
				"customer": self.customer_a1,
				"sales_invoice": self.inv_sync,
				"mode_of_payment": "Cash",
				"reference_no": "SYNC-TEST",
			},
		}
		frappe.set_user(self.user_sales1)
		result = sync_api.push(operations=[operation])["data"]
		self.assertEqual(result["results"][0]["status"], "success")
		payment_name = result["results"][0]["data"]["payment"]["name"]
		self.assertTrue(payment_name)
		repeat = sync_api.push(operations=[operation])["data"]
		self.assertEqual(repeat["results"][0]["status"], "exists")
		self.assertEqual(repeat["results"][0]["data"]["payment"]["name"], payment_name)
		self.assertEqual(frappe.db.count("Payment Entry", {"custom_sfa_uuid": payment_uuid}), 1)

	def test_supervision_permission_and_scope(self):
		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, supervision_api.summary)
		frappe.set_user(self.user_accounts)
		self.assertRaises(frappe.PermissionError, supervision_api.summary)
		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, supervision_api.summary)

		frappe.set_user(self.user_manager_a)
		result = supervision_api.summary(period="today")["data"]
		rows = {row["sales_person"]: row for row in result["rows"]}
		self.assertEqual(set(rows), {self.sp_sales1, self.sp_sales2, self.sp_canvasser4})
		self.assertNotIn(self.sp_sales_b, rows)
		self.assertRaises(
			frappe.PermissionError, supervision_api.summary, sales_person=self.sp_sales_b
		)
		filtered = supervision_api.summary(period="today", sales_person=self.sp_sales2)["data"]
		self.assertEqual([row["sales_person"] for row in filtered["rows"]], [self.sp_sales2])

		frappe.set_user(self.user_manager_b)
		result_b = supervision_api.summary(period="today")["data"]
		self.assertEqual([row["sales_person"] for row in result_b["rows"]], [self.sp_sales_b])

	def test_supervision_summary_metrics(self):
		frappe.set_user(self.user_manager_a)
		result = supervision_api.summary(period="today")["data"]
		rows = {row["sales_person"]: row for row in result["rows"]}
		sales1 = rows[self.sp_sales1]
		expected_so_amount = flt(frappe.db.get_value("Sales Order", self.sales_order, "base_grand_total"))
		expected_today = round(self._all_sales1_totals() + expected_so_amount, 2)
		self.assertAlmostEqual(sales1["target_amount"], 10000.0, places=2)
		self.assertAlmostEqual(sales1["achievement_pct"], round(expected_today * 100.0 / 10000.0, 1), places=1)
		self.assertAlmostEqual(sales1["sales_invoice_amount"], self._all_sales1_totals(), places=2)
		self.assertAlmostEqual(sales1["order_unbilled_amount"], expected_so_amount, places=2)
		self.assertAlmostEqual(sales1["actual_amount"], expected_today, places=2)
		self.assertEqual(sales1["target_calls"], 1)
		self.assertEqual(sales1["total_calls"], 2)
		self.assertEqual(sales1["additional_calls"], 1)
		self.assertEqual(sales1["effective_calls"], 1)
		self.assertEqual(sales1["strike_rate"], 50.0)
		self.assertEqual(sales1["completed_visits"], 2)
		self.assertTrue(sales1["consent_given"])
		self.assertIsNotNone(sales1["last_location"])
		self.assertAlmostEqual(flt(sales1["last_location"]["accuracy"]), 8.0)
		self.assertEqual(
			str(sales1["last_location"]["name"]), str(self.location_inside_window)
		)
		self.assertIsNotNone(sales1["last_sync"])
		self.assertEqual(sales1["last_sync"]["name"], self.sync_log.name)
		self.assertFalse(sales1["clocked_in"])
		self.assertEqual(sales1["clocked_in_label"], "Belum absen")
		self.assertAlmostEqual(
			sales1["outstanding_amount"],
			sum(
				flt(frappe.db.get_value("Sales Invoice", row["name"], "outstanding_amount"))
				for row in self.invoices
				if row["sales_person"] == self.sp_sales1
			),
			places=2,
		)

		sales2 = rows[self.sp_sales2]
		self.assertTrue(sales2["clocked_in"])
		self.assertTrue(sales2["attendance"]["mock_today"])
		self.assertFalse(sales2["consent_given"])
		self.assertIsNone(sales2["last_location"])
		self.assertEqual(sales2["total_calls"], 0)
		self.assertEqual(sales2["effective_calls"], 0)

		expected_month = round(self._month_sales1_totals() + expected_so_amount, 2)
		month_result = supervision_api.summary(period="month")["data"]
		month_row = {row["sales_person"]: row for row in month_result["rows"]}[self.sp_sales1]
		self.assertAlmostEqual(month_row["target_amount"], 310000.0, places=2)
		self.assertAlmostEqual(month_row["actual_amount"], expected_month, places=2)
		self.assertAlmostEqual(result["totals"]["target_amount"], 10000.0, places=2)

		frappe.set_user(self.user_manager_b)
		result_b = supervision_api.summary(period="today")["data"]
		salesb = result_b["rows"][0]
		self.assertEqual(salesb["completed_visits"], 1)
		self.assertEqual(salesb["target_amount"], 0.0)

	def test_supervision_calls_routes_and_visits(self):
		frappe.set_user(self.user_manager_a)
		calls = supervision_api.calls(period="today")["data"]["rows"]
		call_map = {row["sales_person"]: row for row in calls}
		self.assertEqual(call_map[self.sp_sales1]["target_calls"], 1)
		self.assertEqual(call_map[self.sp_sales1]["total_calls"], 2)
		self.assertEqual(call_map[self.sp_sales1]["additional_calls"], 1)
		self.assertEqual(call_map[self.sp_sales1]["effective_calls"], 1)
		self.assertEqual(call_map[self.sp_sales1]["strike_rate"], 50.0)
		self.assertEqual(call_map[self.sp_sales2]["total_calls"], 0)

		visits = supervision_api.visits(period="today")["data"]["visits"]
		visit_names = [row["name"] for row in visits]
		self.assertIn(self.visit1, visit_names)
		self.assertIn(self.visit2, visit_names)
		self.assertNotIn(self.visit_b, visit_names)
		self.assertTrue(all(row["sales_person"] != self.sp_sales_b for row in visits))

		routes = supervision_api.routes(period="today")["data"]["routes"]
		self.assertTrue(routes)
		route = next(
			row
			for row in routes
			if row["sales_person"] == self.sp_sales1 and row["route_plan"] == self.route_plan.name
		)
		self.assertEqual(route["summary"]["planned"], 1)
		self.assertEqual(route["summary"]["visited"], 1)
		self.assertEqual(route["summary"]["completed"], 1)
		self.assertEqual(route["summary"]["missed"], 0)
		self.assertEqual(route["summary"]["additional"], 1)
		self.assertEqual(route["stops"][0]["customer"], self.customer_a1)
		self.assertEqual(route["stops"][0]["actual_status"], "Completed")
		self.assertEqual(route["stops"][0]["visit"]["name"], self.visit1)
		self.assertEqual(route["additional_visits"][0]["customer"], self.customer_a2)
		self.assertTrue(all(row["sales_person"] != self.sp_sales_b for row in routes))

		frappe.set_user(self.user_manager_b)
		routes_b = supervision_api.routes(period="today")["data"]["routes"]
		self.assertTrue(all(row["sales_person"] == self.sp_sales_b for row in routes_b))
		self.assertTrue(any(row["additional_visits"] for row in routes_b))

	def test_supervision_alerts(self):
		frappe.set_user(self.user_manager_a)
		result = supervision_api.alerts(period="today")["data"]
		codes = [alert["code"] for alert in result["alerts"]]
		self.assertIn("outside_radius", codes)
		self.assertIn("mock_location", codes)
		self.assertIn("gps_off", codes)
		self.assertIn("mock_attendance", codes)
		self.assertIn("stale_outlet", codes)
		self.assertGreaterEqual(result["counts"]["outside_radius"], 1)
		self.assertGreaterEqual(result["counts"]["mock_location"], 1)
		self.assertGreaterEqual(result["counts"]["gps_off"], 1)
		self.assertGreaterEqual(result["counts"]["mock_attendance"], 1)
		self.assertGreaterEqual(result["counts"]["stale_outlet"], 1)
		outside = next(alert for alert in result["alerts"] if alert["code"] == "outside_radius")
		self.assertEqual(outside["visit"], self.visit1)
		stale = [
			alert
			for alert in result["alerts"]
			if alert["code"] == "stale_outlet" and alert["customer"] == self.customer_a3
		]
		self.assertTrue(stale)
		self.assertTrue(stale[0]["never_visited"])
		self.assertTrue(
			all(alert.get("sales_person") != self.sp_sales_b for alert in result["alerts"])
		)

		frappe.set_user(self.user_manager_b)
		result_b = supervision_api.alerts(period="today")["data"]
		self.assertEqual(result_b["counts"]["outside_radius"], 0)
		self.assertEqual(result_b["counts"]["mock_location"], 0)
		self.assertEqual(result_b["counts"]["gps_off"], 0)
		self.assertEqual(result_b["counts"]["mock_attendance"], 0)
		self.assertTrue(
			all(alert.get("sales_person") == self.sp_sales_b for alert in result_b["alerts"])
		)

	def test_supervision_team_and_location_privacy(self):
		frappe.set_user(self.user_manager_a)
		team = supervision_api.team()["data"]["members"]
		member_map = {row["sales_person"]: row for row in team}
		self.assertEqual(set(member_map), {self.sp_sales1, self.sp_sales2, self.sp_canvasser4})
		sales1 = member_map[self.sp_sales1]
		self.assertFalse(sales1["clocked_in"])
		self.assertEqual(sales1["today_visits_count"], 2)
		self.assertEqual(sales1["last_visit"]["name"], self.visit2)
		self.assertTrue(sales1["consent_given"])
		self.assertIsNotNone(sales1["last_location"])
		self.assertEqual(sales1["last_location"]["name"], self.location_inside_window)
		self.assertEqual(sales1["last_sync"]["name"], self.sync_log.name)
		sales2 = member_map[self.sp_sales2]
		self.assertTrue(sales2["clocked_in"])
		self.assertTrue(sales2["attendance"]["mock_today"])
		self.assertFalse(sales2["consent_given"])
		self.assertIsNone(sales2["last_location"])

		location = supervision_api.location()["data"]
		loc_map = {row["sales_person"]: row for row in location["members"]}
		self.assertEqual(location["retention_days"], 30)
		sales1_points = loc_map[self.sp_sales1]["points"]
		self.assertEqual([row["name"] for row in sales1_points], [self.location_inside_window])
		self.assertEqual(loc_map[self.sp_sales1]["point_count"], 1)
		self.assertTrue(loc_map[self.sp_sales1]["consent_given"])
		self.assertEqual(loc_map[self.sp_sales2]["points"], [])
		self.assertFalse(loc_map[self.sp_sales2]["consent_given"])
		old_date = add_days(self.today, -60)
		old = supervision_api.location(date=str(old_date))["data"]
		self.assertTrue(all(member["points"] == [] for member in old["members"]))

		frappe.set_user(self.user_sales1)
		self.assertRaises(frappe.PermissionError, supervision_api.location)
		self.assertRaises(frappe.PermissionError, supervision_api.team)

	def test_supervision_reports_enforce_company_scope(self):
		from sfa_mobile.sfa_mobile.report.sfa_sales_performance.sfa_sales_performance import (
			execute as execute_sales,
		)
		from sfa_mobile.sfa_mobile.report.sfa_supervision_alerts.sfa_supervision_alerts import (
			execute as execute_alerts,
		)

		frappe.set_user("Administrator")
		other_company = frappe.get_all(
			"Company",
			filters={"name": ["!=", self.company]},
			pluck="name",
			limit=1,
		)[0]
		manager = self._make_user("suprptco", ["Sales Manager"])
		self._add_user_permission(manager, "Sales Person", self.sp_manager_a)
		self._add_user_permission(manager, "Company", other_company)
		frappe.set_user(manager)
		with self.assertRaises(frappe.PermissionError):
			execute_sales(
				{"from_date": str(self.today), "to_date": str(self.today), "company": self.company}
			)
		_columns, data, _message, _chart, _summary = execute_sales(
			{"from_date": str(self.today), "to_date": str(self.today)}
		)
		self.assertEqual(data, [])
		_columns, alerts, _message, _chart, _summary = execute_alerts(
			{"from_date": str(self.today), "to_date": str(self.today)}
		)
		self.assertEqual(alerts, [])

	def test_supervision_dashboard_personal(self):
		frappe.set_user(self.user_sales1)
		result = dashboard_api.me(period="today")["data"]
		summary = result["summary"]
		self.assertEqual(summary["sales_person"], self.sp_sales1)
		today_total = self._all_sales1_totals()
		trend_total = round(sum(row["amount"] for row in result["trend"]), 2)
		self.assertAlmostEqual(trend_total, summary["actual_amount"], places=2)
		self.assertAlmostEqual(today_total, summary["sales_invoice_amount"], places=2)
		self.assertEqual(len(result["trend"]), 1)
		self.assertEqual(result["attendance"]["clocked_in"], False)
		self.assertGreaterEqual(len(result["recent_visits"]), 2)
		self.assertEqual(result["recent_visits"][0]["name"], self.visit2)
		self.assertIn(self.sales_order, [row["name"] for row in result["recent_orders"]])
		self.assertGreater(result["outstanding"]["amount"], 0)
		self.assertEqual(result["calls"]["total_calls"], 2)

		month = dashboard_api.me(period="month")["data"]
		self.assertEqual(len(month["trend"]), 31)
		self.assertAlmostEqual(
			round(sum(row["amount"] for row in month["trend"]), 2),
			month["summary"]["actual_amount"],
			places=2,
		)

		frappe.set_user(self.user_stock)
		self.assertRaises(frappe.PermissionError, dashboard_api.me)

	def test_supervision_reports_use_same_service(self):
		from sfa_mobile.sfa_mobile.report.sfa_sales_performance.sfa_sales_performance import (
			execute as execute_sales,
		)
		from sfa_mobile.sfa_mobile.report.sfa_supervision_alerts.sfa_supervision_alerts import (
			execute as execute_alerts,
		)

		frappe.set_user(self.user_manager_a)
		api_summary = supervision_api.summary(period="today")["data"]
		api_row = next(row for row in api_summary["rows"] if row["sales_person"] == self.sp_sales1)
		columns, data, _message, chart, report_summary = execute_sales(
			{"from_date": str(self.today), "to_date": str(self.today)}
		)
		fieldnames = [column["fieldname"] for column in columns]
		report_rows = {row[0]: dict(zip(fieldnames, row)) for row in data}
		self.assertIn(self.sp_sales1, report_rows)
		self.assertNotIn(self.sp_sales_b, report_rows)
		report_row = report_rows[self.sp_sales1]
		self.assertAlmostEqual(report_row["target_amount"], api_row["target_amount"], places=2)
		self.assertAlmostEqual(report_row["actual_amount"], api_row["actual_amount"], places=2)
		self.assertAlmostEqual(report_row["achievement_pct"], api_row["achievement_pct"], places=1)
		self.assertEqual(report_row["total_calls"], api_row["total_calls"])
		self.assertEqual(report_row["effective_calls"], api_row["effective_calls"])
		self.assertEqual(report_row["strike_rate"], api_row["strike_rate"])
		self.assertAlmostEqual(report_row["outstanding_amount"], api_row["outstanding_amount"], places=2)
		self.assertTrue(chart["data"]["labels"])
		self.assertTrue(any(item["label"] == "Total Target" for item in report_summary))

		alert_api = supervision_api.alerts(period="today")["data"]
		alert_columns, alert_data, _m, _c, alert_summary = execute_alerts(
			{"from_date": str(self.today), "to_date": str(self.today)}
		)
		self.assertEqual(len(alert_columns), 8)
		self.assertEqual(len(alert_data), len(alert_api["alerts"]))
		self.assertTrue(any(item["label"] == "Total Alert" for item in alert_summary))
		codes = {row[2] for row in alert_data}
		self.assertIn("outside_radius", codes)

		frappe.set_user(self.user_sales1)
		self.assertRaises(
			frappe.PermissionError,
			execute_sales,
			{"from_date": str(self.today), "to_date": str(self.today)},
		)
		self.assertRaises(
			frappe.PermissionError,
			execute_alerts,
			{"from_date": str(self.today), "to_date": str(self.today)},
		)
