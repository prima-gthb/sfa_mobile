import json
import uuid
from datetime import timedelta

import frappe
from frappe.utils import (
	add_days,
	add_months,
	cint,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
	nowdate,
)

from sfa_mobile import setup
from sfa_mobile.api.v1 import attendance as attendance_api
from sfa_mobile.api.v1 import expense as expense_api
from sfa_mobile.api.v1 import monitoring as monitoring_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase
from sfa_mobile.utils import hrms as hrms_utils
from sfa_mobile.utils import monitoring as monitoring_utils
from sfa_mobile.utils import monitoring_setup
from sfa_mobile.utils.context import sfa_server_action
from sfa_mobile.utils.security import is_mobile_desk_only_path, is_mobile_generic_rest_path


class SFAStage6MonitoringTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		setup.apply_role_permissions()
		monitoring_setup.ensure_monitoring_notifications()
		monitoring_setup.ensure_monitoring_assignment_rules()
		hrms_utils.ensure_hrms_setup()
		monitoring_setup.ensure_insights_monitoring()
		cls._create_stage6_data()
		cls.addClassCleanup(cls._cleanup_stage6_data)

	@classmethod
	def _create_stage6_data(cls):
		cls.today = getdate(nowdate())
		cls.prev_month = add_months(cls.today, -1)
		cls.period_from = get_first_day(cls.prev_month)
		cls.period_to = cls.today
		cls.current_month_first = get_first_day(cls.today)
		cls.prev_month_last = get_last_day(cls.prev_month)
		cls.company_currency = frappe.db.get_value(
			"Company", cls.company, "default_currency"
		)
		cls.income_account = frappe.db.get_value(
			"Company", cls.company, "default_income_account"
		)
		cls.expense_account = frappe.db.get_value(
			"Company", cls.company, "default_expense_account"
		)
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.item_code = f"_TEST-SFA-S6-{cls.suffix}"
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.item_code,
				"item_name": f"_Test SFA Stage6 Item {cls.suffix}",
				"item_group": cls.item_group,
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
		).insert()

		cls.created_docs = []
		cls.wh_vehicle = cls._make_vehicle_warehouse()
		cls.created_docs.append(("Warehouse", cls.wh_vehicle))

		cls.original_invoice = cls._make_invoice(
			cls.customer_a1,
			cls.sp_sales1,
			posting_date=cls.period_from,
			due_date=add_days(cls.today, -10),
			rate=15000,
			outstanding=15000,
		)
		cls.return_invoice = cls._make_invoice(
			cls.customer_a1,
			cls.sp_sales1,
			posting_date=cls.current_month_first,
			due_date=cls.current_month_first,
			rate=10000,
			is_return=1,
			return_against=cls.original_invoice,
		)
		cls.month_end_order = cls._make_order(
			cls.customer_a1,
			cls.sp_sales1,
			transaction_date=cls.prev_month_last,
			rate=10000,
		)
		cls.split_order = cls._make_order(
			cls.customer_a1,
			cls.sp_sales1,
			transaction_date=add_days(cls.period_from, 9),
			rate=5000,
			split_flag=1,
			split_total=15000,
			split_count=2,
		)
		cls.outside_visit = cls._make_outside_visit()
		cls.canvass_session = cls._make_closed_canvass_session()

	@classmethod
	def _make_invoice(
		cls,
		customer,
		sales_person,
		posting_date,
		due_date,
		rate,
		is_return=0,
		return_against=None,
		outstanding=0,
	):
		payload = {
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
			"custom_sfa_uuid": str(uuid.uuid4()),
			"sales_team": [
				{
					"sales_person": sales_person,
					"allocated_percentage": 100,
				}
			],
			"items": [
				{
					"item_code": cls.item_code,
					"qty": -1 if is_return else 1,
					"uom": "Nos",
					"conversion_factor": 1,
					"rate": rate,
					"income_account": cls.income_account,
					"cost_center": cls.cost_center,
				}
			],
		}
		if is_return:
			payload["is_return"] = 1
			payload["return_against"] = return_against
		doc = frappe.get_doc(payload)
		doc.insert(ignore_permissions=True)
		frappe.db.set_value(
			"Sales Invoice",
			doc.name,
			{"docstatus": 1, "outstanding_amount": outstanding if not is_return else 0},
			update_modified=False,
		)
		cls.created_docs.append(("Sales Invoice", doc.name))
		doc.reload()
		return doc.name

	@classmethod
	def _make_order(
		cls,
		customer,
		sales_person,
		transaction_date,
		rate,
		split_flag=0,
		split_total=0,
		split_count=0,
	):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": customer,
				"company": cls.company,
				"transaction_date": transaction_date,
				"delivery_date": add_days(transaction_date, 1),
				"currency": cls.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": cls.company_currency,
				"plc_conversion_rate": 1,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"sales_team": [
					{
						"sales_person": sales_person,
						"allocated_percentage": 100,
					}
				],
				"items": [
					{
						"item_code": cls.item_code,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": rate,
						"delivery_date": add_days(transaction_date, 1),
					}
				],
			}
		)
		doc.insert(ignore_permissions=True)
		updates = {
			"docstatus": 1,
			"custom_sfa_split_invoice_flag": split_flag,
			"custom_sfa_split_invoice_total": split_total,
			"custom_sfa_split_invoice_count": split_count,
		}
		frappe.db.set_value(
			"Sales Order", doc.name, updates, update_modified=False
		)
		cls.created_docs.append(("Sales Order", doc.name))
		doc.reload()
		return doc.name

	@classmethod
	def _make_outside_visit(cls):
		doc = frappe.get_doc(
			{
				"doctype": "Store Visit",
				"uuid": str(uuid.uuid4()),
				"sales_person": cls.sp_sales1,
				"employee": cls.emp_sales1,
				"user": cls.user_sales1,
				"company": cls.company,
				"customer": cls.customer_a1,
				"customer_name": frappe.db.get_value(
					"Customer", cls.customer_a1, "customer_name"
				),
				"territory": cls.territory_a,
				"status": "Completed",
				"checkin_time": now_datetime(),
				"checkin_latitude": -6.2,
				"checkin_longitude": 106.8,
				"checkout_latitude": -6.2,
				"checkout_longitude": 106.8,
			}
		)
		with sfa_server_action("store_visit", "fixture"):
			doc.insert(ignore_permissions=True)
		cls.created_docs.append(("Store Visit", doc.name))
		return doc.name

	@classmethod
	def _make_vehicle_warehouse(cls):
		doc = frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": f"_Test SFA S6 Vehicle {cls.suffix}",
				"company": cls.company,
				"warehouse_type": "Vehicle",
			}
		)
		doc.insert()
		return doc.name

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
			doc.insert(ignore_permissions=True)
		frappe.db.set_value(
			"Canvass Session",
			doc.name,
			{
				"status": "Closed",
				"cash_expected": 10000,
				"deposited_amount": 5000,
				"variance_amount": 5000,
				"closed_at": now_datetime(),
			},
			update_modified=False,
		)
		cls.created_docs.append(("Canvass Session", doc.name))
		return doc.name

	@classmethod
	def _cleanup_stage6_data(cls):
		frappe.set_user("Administrator")
		created_references = {
			(doctype, name)
			for doctype, name in getattr(cls, "created_docs", [])
			if doctype in ("Sales Order", "Sales Invoice", "Canvass Session")
		}
		for doctype, name in created_references:
			for todo in frappe.get_all(
				"ToDo",
				filters={"reference_type": doctype, "reference_name": name},
				pluck="name",
			):
				try:
					frappe.delete_doc("ToDo", todo, ignore_permissions=True, force=True)
				except Exception:
					pass
		for name in frappe.get_all(
			"Expense Claim",
			filters={"employee": cls.emp_sales1},
			pluck="name",
		):
			try:
				frappe.delete_doc("Expense Claim", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for name in frappe.get_all(
			"Employee Checkin",
			filters={"employee": ["in", [cls.emp_sales1, cls.emp_sales2]]},
			pluck="name",
		):
			try:
				frappe.delete_doc("Employee Checkin", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for name in frappe.get_all(
			"Shift Assignment",
			filters={"employee": ["in", [cls.emp_sales1, cls.emp_sales2]]},
			pluck="name",
		):
			try:
				doc = frappe.get_doc("Shift Assignment", name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("Shift Assignment", name, ignore_permissions=True, force=True)
			except Exception:
				pass
		for doctype, name in reversed(getattr(cls, "created_docs", [])):
			if not frappe.db.exists(doctype, name):
				continue
			try:
				frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
			except Exception:
				try:
					doc = frappe.get_doc(doctype, name)
					frappe.db.set_value(doctype, name, "docstatus", 0, update_modified=False)
					frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
				except Exception:
					pass
		if getattr(cls, "item_code", None) and frappe.db.exists("Item", cls.item_code):
			try:
				frappe.delete_doc("Item", cls.item_code, ignore_permissions=True, force=True)
			except Exception:
				pass

	def _rows_by(self, rows, field, value):
		return [row for row in rows if row.get(field) == value]

	def test_monitoring_metrics_and_sales_person_scope(self):
		self.assertTrue(
			is_mobile_desk_only_path("/api/method/sfa_mobile.api.v1.monitoring.summary")
		)
		self.assertEqual(len(monitoring_utils.METRIC_KEYS), 7)

		frappe.set_user("Administrator")
		data = monitoring_api.summary(
			period="month",
			from_date=self.period_from,
			to_date=self.period_to,
			company=self.company,
		)["data"]
		metrics = data["metrics"]
		self.assertEqual(len(metrics["returns_by_sales"]), 1)
		self.assertEqual(metrics["returns_by_sales"][0]["sales_person"], self.sp_sales1)
		self.assertAlmostEqual(metrics["returns_by_sales"][0]["return_amount"], 10000.0)
		self.assertEqual(metrics["returns_by_sales"][0]["return_count"], 1)

		self.assertEqual(metrics["visits_outside_radius"][0]["sales_person"], self.sp_sales1)
		self.assertGreaterEqual(metrics["visits_outside_radius"][0]["outside_radius_count"], 1)

		month_row = next(
			row
			for row in metrics["month_end_orders_vs_early_returns"]
			if row["sales_person"] == self.sp_sales1
			and row["period_month"]
			== f"{self.prev_month.year}-{self.prev_month.month:02d}"
		)
		self.assertAlmostEqual(month_row["month_end_order_amount"], 10000.0)
		self.assertAlmostEqual(month_row["early_return_amount"], 10000.0)
		self.assertAlmostEqual(month_row["return_ratio_pct"], 100.0)

		new_customers = {row["customer"] for row in metrics["new_outlets_without_repeat"]}
		self.assertIn(self.customer_a2, new_customers)
		self.assertNotIn(self.customer_a1, new_customers)

		aging_row = self._rows_by(
			metrics["receivable_aging_by_sales"], "sales_person", self.sp_sales1
		)[0]
		self.assertAlmostEqual(aging_row["total_outstanding"], 15000.0)
		self.assertAlmostEqual(aging_row["days_1_30"], 15000.0)

		deposit_row = self._rows_by(
			metrics["deposit_variance"], "sales_person", self.sp_sales1
		)[0]
		self.assertAlmostEqual(deposit_row["variance_amount"], 5000.0)
		self.assertAlmostEqual(deposit_row["abs_variance_amount"], 5000.0)

		split_row = self._rows_by(
			metrics["split_invoice"], "customer", self.customer_a1
		)[0]
		self.assertEqual(split_row["sales_person"], self.sp_sales1)
		self.assertEqual(split_row["flagged_order_count"], 1)
		self.assertAlmostEqual(split_row["flagged_order_amount"], 5000.0)

		# Sales Manager hanya melihat subtree Sales Person miliknya.
		frappe.set_user(self.user_manager_a)
		scoped = monitoring_api.summary(
			period="month",
			from_date=self.period_from,
			to_date=self.period_to,
			company=self.company,
		)["data"]
		scoped_names = {row.get("sales_person") for row in scoped["metrics"]["returns_by_sales"]}
		self.assertIn(self.sp_sales1, scoped_names)
		self.assertNotIn(self.sp_sales_b, scoped_names)
		scoped_customers = {
			row["customer"] for row in scoped["metrics"]["new_outlets_without_repeat"]
		}
		self.assertIn(self.customer_a2, scoped_customers)
		self.assertNotIn(self.customer_b1, scoped_customers)
		with self.assertRaises(frappe.PermissionError):
			monitoring_api.summary(
				period="month",
				from_date=self.period_from,
				to_date=self.period_to,
				sales_person=self.sp_sales_b,
			)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			monitoring_api.summary(period="month")

	def test_notifications_and_assignment_rules_are_idempotent(self):
		first_notifications = monitoring_setup.ensure_monitoring_notifications()
		second_notifications = monitoring_setup.ensure_monitoring_notifications()
		self.assertEqual(first_notifications, second_notifications)
		self.assertEqual(len(first_notifications), len(monitoring_setup.NOTIFICATION_SPECS))
		notification_name = "SFA Notif Sales Order Eskalasi"
		self.assertTrue(frappe.db.exists("Notification", notification_name))
		notification = frappe.get_doc("Notification", notification_name)
		self.assertEqual(notification.channel, "System Notification")
		self.assertEqual(notification.document_type, "Sales Order")
		self.assertEqual(notification.value_changed, "workflow_state")
		self.assertEqual(notification.recipients[0].receiver_by_role, "Sales Manager")

		first_rules = monitoring_setup.ensure_monitoring_assignment_rules()
		second_rules = monitoring_setup.ensure_monitoring_assignment_rules()
		self.assertEqual(first_rules, second_rules)
		self.assertEqual(len(first_rules), len(monitoring_setup.ASSIGNMENT_RULE_SPECS))
		rule = frappe.get_doc("Assignment Rule", "SFA Follow-up Sales Order Eskalasi")
		self.assertEqual(rule.rule, "Round Robin")
		self.assertEqual(len(rule.assignment_days), 7)
		self.assertTrue(rule.users)
		self.assertTrue(rule.users[0].user)

		# Kondisi Notification mengikuti workflow_state Sales Order.
		frappe.db.set_value(
			"Sales Order",
			self.month_end_order,
			"workflow_state",
			"Draf",
			update_modified=False,
		)
		self.assertEqual(
			notification.preview_meets_condition(self.month_end_order), "No"
		)
		frappe.db.set_value(
			"Sales Order",
			self.month_end_order,
			"workflow_state",
			"Menunggu Persetujuan Eskalasi",
			update_modified=False,
		)
		self.assertEqual(
			notification.preview_meets_condition(self.month_end_order), "Yes"
		)
		order_doc = frappe.get_doc("Sales Order", self.month_end_order).as_dict()
		self.assertTrue(rule.safe_eval("assign_condition", order_doc))
		rule.apply_assign(order_doc)
		todos = frappe.get_all(
			"ToDo",
			filters={
				"reference_type": "Sales Order",
				"reference_name": self.month_end_order,
				"status": "Open",
			},
			fields=["allocated_to"],
		)
		self.assertTrue(todos)
		assigned_user = todos[0].allocated_to
		self.assertIn("Sales Manager", frappe.get_roles(assigned_user))

		# Kondisi Canvass Session selisih setoran valid saat evaluasi.
		canvass_notification = frappe.get_doc(
			"Notification", "SFA Notif Selisih Setoran"
		)
		canvass_doc = frappe.get_doc("Canvass Session", self.canvass_session)
		self.assertTrue(
			frappe.safe_eval(
				canvass_notification.condition, None, {"doc": canvass_doc}
			)
		)

	def test_hrms_shift_assignment_used_by_employee_checkin(self):
		self.assertEqual(hrms_utils.ensure_field_shift(), hrms_utils.FIELD_SHIFT_NAME)
		shift = frappe.get_doc("Shift Type", hrms_utils.FIELD_SHIFT_NAME)
		self.assertEqual(
			shift.determine_check_in_and_check_out,
			"Strictly based on Log Type in Employee Checkin",
		)
		self.assertEqual(cint(shift.enable_auto_attendance), 0)
		first_assignment = hrms_utils.ensure_shift_assignment(
			self.emp_sales1, company=self.company
		)
		second_assignment = hrms_utils.ensure_shift_assignment(
			self.emp_sales1, company=self.company
		)
		self.assertEqual(first_assignment, second_assignment)
		active = frappe.get_all(
			"Shift Assignment",
			filters={
				"employee": self.emp_sales1,
				"docstatus": 1,
				"status": "Active",
			},
			pluck="name",
		)
		self.assertEqual(len(active), 1)

		frappe.set_user(self.user_sales1)
		checkin = attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="s6-dev",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "s6-att-in"),
		)["data"]
		self.assertEqual(checkin["shift"], hrms_utils.FIELD_SHIFT_NAME)
		self.assertEqual(checkin["offshift"], 0)
		checkin_doc = frappe.get_doc("Employee Checkin", checkin["name"])
		self.assertEqual(checkin_doc.shift, hrms_utils.FIELD_SHIFT_NAME)
		self.assertEqual(cint(checkin_doc.offshift), 0)
		attendance_api.checkout(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="s6-dev",
			uuid=str(uuid.uuid4()),
			photo=self.make_photo(self.user_sales1, "s6-att-out"),
		)

	def test_expense_claim_offline_idempotent_and_desk_approval(self):
		type_name = hrms_utils.ensure_expense_claim_types()
		self.assertEqual(type_name, hrms_utils.FIELD_EXPENSE_TYPE)
		self.assertEqual(
			hrms_utils.ensure_expense_claim_types(), hrms_utils.FIELD_EXPENSE_TYPE
		)
		type_doc = frappe.get_doc("Expense Claim Type", type_name)
		company_account = next(
			row for row in type_doc.accounts if row.company == self.company
		)
		self.assertEqual(company_account.default_account, self.expense_account)

		frappe.set_user(self.user_sales1)
		options = expense_api.options()["data"]
		self.assertTrue(any(row["name"] == type_name for row in options["expense_types"]))

		claim_uuid = str(uuid.uuid4())
		created = expense_api.create_claim(
			uuid=claim_uuid,
			expense_type=type_name,
			amount=25000,
			expense_date=str(self.today),
			description="Bensin kunjungan",
		)
		self.assertEqual(created["status"], "success")
		claim = created["data"]
		self.assertEqual(claim["employee"], self.emp_sales1)
		self.assertEqual(claim["approval_status"], "Draft")
		self.assertEqual(claim["docstatus"], 0)
		self.assertAlmostEqual(claim["total_claimed_amount"], 25000.0)
		self.assertEqual(len(claim["expenses"]), 1)
		self.assertEqual(claim["expenses"][0]["expense_type"], type_name)
		replay = expense_api.create_claim(
			uuid=claim_uuid,
			expense_type=type_name,
			amount=25000,
			expense_date=str(self.today),
		)
		self.assertEqual(replay["status"], "exists")
		self.assertEqual(replay["data"]["name"], claim["name"])

		with self.assertRaises(frappe.PermissionError):
			frappe.set_user(self.user_sales2)
			expense_api.create_claim(
				uuid=claim_uuid,
				expense_type=type_name,
				amount=25000,
				expense_date=str(self.today),
			)
		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.ValidationError):
			expense_api.create_claim(
				uuid=str(uuid.uuid4()),
				expense_type=type_name,
				amount=-100,
				expense_date=str(self.today),
			)
		with self.assertRaises(frappe.ValidationError):
			expense_api.create_claim(
				uuid=str(uuid.uuid4()),
				expense_type=type_name,
				amount=10000,
				expense_date=str(add_days(self.today, 2)),
			)

		# Operasi antrean offline melalui sync.push.
		sync_uuid = str(uuid.uuid4())
		pushed = sync_api.push(
			operations=json.dumps(
				[
					{
						"op_uuid": sync_uuid,
						"type": "expense_claim",
						"owner_user": self.user_sales1,
						"owner_server": "http://test.local",
						"payload": {
							"uuid": sync_uuid,
							"expense_type": type_name,
							"amount": 12000,
							"expense_date": str(self.today),
							"description": "Parkir",
						},
					}
				]
			),
			sync_uuid=str(uuid.uuid4()),
		)["data"]
		self.assertEqual(pushed["summary"]["success"], 1)
		self.assertEqual(pushed["results"][0]["status"], "success")
		self.assertTrue(pushed["results"][0]["data"]["name"])

		# Sales tidak boleh approve sendiri; approval hanya di Desk.
		frappe.set_user("Administrator")
		claim_doc = frappe.get_doc("Expense Claim", claim["name"])
		frappe.set_user(self.user_sales1)
		claim_doc.approval_status = "Approved"
		with self.assertRaises(frappe.PermissionError):
			claim_doc.save()
		self.assertTrue(
			is_mobile_generic_rest_path(
				f"/api/resource/Expense Claim/{claim['name']}", "PUT"
			)
		)
		frappe.set_user(self.user_manager_a)
		review = frappe.get_doc("Expense Claim", claim["name"])
		review.approval_status = "Approved"
		review.save()
		self.assertEqual(review.approval_status, "Approved")

	def test_insights_monitoring_queries_and_dashboard(self):
		sqls = {key: monitoring_utils.insights_sql(key) for key in monitoring_utils.METRIC_KEYS}
		self.assertEqual(len(sqls), 7)
		for key, sql in sqls.items():
			self.assertIn("`tab", sql, msg=key)
			self.assertIn("curdate()", sql.lower(), msg=key)
		result = monitoring_setup.ensure_insights_monitoring()
		if not frappe.db.exists("DocType", "Insights Workbook"):
			self.assertIsNone(result)
			return
		self.assertTrue(result)
		workbook = result["workbook"]
		queries = frappe.get_all(
			"Insights Query v3",
			filters={"workbook": workbook},
			fields=["name", "title", "is_native_query", "operations"],
		)
		self.assertEqual(len(queries), 7)
		for query in queries:
			self.assertEqual(cint(query.is_native_query), 1)
			operations = frappe.parse_json(query.operations)
			self.assertEqual(operations[0]["type"], "sql")
			self.assertEqual(operations[0]["data_source"], "Site DB")
			self.assertIn("curdate()", operations[0]["raw_sql"].lower())
		charts = frappe.get_all(
			"Insights Chart v3",
			filters={"workbook": workbook},
			pluck="name",
		)
		self.assertEqual(len(charts), 7)
		dashboard = frappe.get_doc("Insights Dashboard v3", result["dashboard"])
		items = frappe.parse_json(dashboard.items)
		self.assertGreaterEqual(len(items), 8)
		again = monitoring_setup.ensure_insights_monitoring()
		self.assertEqual(again["workbook"], workbook)
		self.assertEqual(again["dashboard"], result["dashboard"])
		self.assertEqual(
			frappe.db.count("Insights Query v3", {"workbook": workbook}), 7
		)
		self.assertEqual(
			frappe.db.count("Insights Chart v3", {"workbook": workbook}), 7
		)
