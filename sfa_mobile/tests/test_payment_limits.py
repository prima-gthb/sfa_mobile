import uuid

import frappe
from frappe.utils import add_days, flt, getdate, nowdate

from sfa_mobile.api.v1 import billing as billing_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.sfa_mobile.report.sfa_sales_to_daily_deposit.sfa_sales_to_daily_deposit import (
	execute as execute_to_daily_deposit,
)
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.payment_limits import PaymentExceedsAvailableError
from sfa_mobile.utils.sales_cash import ensure_sales_cash_account


class SFAPaymentLimitTestCase(SFATestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._create_payment_data()
		cls.addClassCleanup(cls._cleanup_payment_data)

	@classmethod
	def _create_payment_data(cls):
		cls.today = getdate(nowdate())
		cls.company_currency = frappe.db.get_value("Company", cls.company, "default_currency")
		cls.income_account = frappe.db.get_value("Company", cls.company, "default_income_account")
		cls.expense_account = frappe.db.get_value("Company", cls.company, "default_expense_account")
		cls.cost_center = frappe.db.get_value("Company", cls.company, "cost_center")
		cls.bill_item = f"_TEST-SFA-PAYLIMIT-{cls.suffix}"
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.bill_item,
				"item_name": f"_Test SFA Payment Item {cls.suffix}",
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
		cls.customer = cls._make_customer(
			"PAYLIMIT", cls.territory_a, cls.sp_sales1, lat=-5.1400, lng=119.4300
		)
		cls.user_accounts = cls._make_user("payacc", ["Accounts User"])

	@classmethod
	def _cleanup_payment_data(cls):
		frappe.set_user("Administrator")
		try:
			for doctype in ("Payment Entry", "Sales Invoice"):
				name_field = "party" if doctype == "Payment Entry" else "customer"
				for name in frappe.get_all(
					doctype, filters={name_field: cls.customer}, pluck="name"
				):
					try:
						doc = frappe.get_doc(doctype, name)
						if doc.docstatus == 1:
							doc.cancel()
						frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
					except Exception:
						pass
			for name in frappe.get_all(
				"Account",
				filters={
					"company": cls.company,
					"custom_sfa_sales_person": cls.sp_sales1,
					"is_group": 0,
				},
				pluck="name",
			):
				try:
					frappe.delete_doc("Account", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			for name in frappe.get_all(
				"Item Price", filters={"item_code": cls.bill_item}, pluck="name"
			):
				try:
					frappe.delete_doc("Item Price", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			if frappe.db.exists("Item", cls.bill_item):
				try:
					frappe.delete_doc("Item", cls.bill_item, ignore_permissions=True, force=True)
				except Exception:
					pass
			if frappe.db.exists("Customer", cls.customer):
				try:
					frappe.delete_doc("Customer", cls.customer, ignore_permissions=True, force=True)
				except Exception:
					pass
		except Exception:
			pass

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self._savepoint = f"paylimit_{uuid.uuid4().hex[:8]}"
		frappe.db.savepoint(self._savepoint)

	def tearDown(self):
		frappe.set_user("Administrator")
		try:
			frappe.db.rollback(save_point=self._savepoint)
		except Exception:
			pass
		super().tearDown()

	def _make_invoice(self, amount=100000, posting_date=None, due_date=None):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": self.customer,
				"company": self.company,
				"posting_date": posting_date or self.today,
				"set_posting_time": 1,
				"due_date": due_date or add_days(self.today, 10),
				"currency": self.company_currency,
				"conversion_rate": 1,
				"selling_price_list": "Standard Selling",
				"price_list_currency": self.company_currency,
				"plc_conversion_rate": 1,
				"sales_team": [
					{"sales_person": self.sp_sales1, "allocated_percentage": 100}
				],
				"items": [
					{
						"item_code": self.bill_item,
						"qty": 1,
						"uom": "Nos",
						"conversion_factor": 1,
						"rate": amount,
						"income_account": self.income_account,
						"cost_center": self.cost_center,
					}
				],
			}
		)
		doc.insert()
		doc.submit()
		return doc.name

	def _payment_draft(
		self,
		invoice,
		amount,
		uuid_value=None,
		mode="Cash",
		user=None,
		transfer_proof=None,
		reference_date=None,
	):
		frappe.set_user(user or self.user_sales1)
		return billing_api.payment_draft(
			uuid=uuid_value or str(uuid.uuid4()),
			sales_invoice=invoice,
			amount=amount,
			mode_of_payment=mode,
			reference_no="TRX-PAYLIMIT",
			reference_date=reference_date,
			transfer_proof=transfer_proof,
		)

	def _make_noncash_mode(self):
		frappe.set_user("Administrator")
		mode_name = f"SFA Bank Transfer {self.suffix}"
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

	def _submit_payment(self, name):
		frappe.set_user(self.user_accounts)
		return billing_api.submit_payment(name=name)

	def _outstanding_row(self, invoice):
		frappe.set_user(self.user_sales1)
		rows = billing_api.outstanding(customer=self.customer, limit=100)["data"]["invoices"]
		return next(row for row in rows if row["name"] == invoice)

	def _set_payment_posting_date(self, payment_name, posting_date):
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Payment Entry", payment_name)
		doc.posting_date = posting_date
		doc.save()
		return doc.name

	def _make_internal_transfer(self, amount, posting_date, paid_from, paid_to=None):
		frappe.set_user("Administrator")
		paid_to = (
			paid_to
			or frappe.db.get_value("Company", self.company, "default_bank_account")
			or frappe.db.get_value("Company", self.company, "default_cash_account")
		)
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Internal Transfer",
				"company": self.company,
				"posting_date": posting_date,
				"paid_from": paid_from,
				"paid_to": paid_to,
				"paid_amount": amount,
				"received_amount": amount,
				"source_exchange_rate": 1,
				"target_exchange_rate": 1,
				"cost_center": self.cost_center,
				"reference_no": "DEP-PAYLIMIT",
			}
		)
		doc.insert()
		doc.submit()
		return doc.name

	def _standard_payment_draft(self, invoice, amount, ignore_limit=False):
		frappe.set_user("Administrator")
		invoice_doc = frappe.get_doc("Sales Invoice", invoice)
		cash_account = frappe.db.get_value(
			"Mode of Payment Account",
			{"parent": "Cash", "company": self.company},
			"default_account",
		)
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": self.company,
				"posting_date": self.today,
				"mode_of_payment": "Cash",
				"party_type": "Customer",
				"party": self.customer,
				"paid_from": invoice_doc.debit_to,
				"paid_to": cash_account,
				"paid_amount": amount,
				"received_amount": amount,
				"source_exchange_rate": 1,
				"target_exchange_rate": 1,
				"cost_center": self.cost_center,
				"custom_sfa_uuid": str(uuid.uuid4()),
				"references": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": invoice,
						"due_date": invoice_doc.due_date,
						"total_amount": invoice_doc.base_grand_total,
						"outstanding_amount": invoice_doc.outstanding_amount,
						"allocated_amount": amount,
						"exchange_rate": 1,
					}
				],
			}
		)
		if ignore_limit:
			doc.flags.ignore_sfa_payment_limit = True
		doc.insert()
		return doc.name

	def test_invoice_limits_pending_confirmation_draft_limit_and_exists(self):
		invoice = self._make_invoice(100000)
		row = self._outstanding_row(invoice)
		self.assertAlmostEqual(row["outstanding_amount"], 100000.0, places=2)
		self.assertAlmostEqual(row["pending_confirmation_amount"], 0.0, places=2)
		self.assertAlmostEqual(row["available_amount"], 100000.0, places=2)

		uid_a = str(uuid.uuid4())
		draft_a = self._payment_draft(invoice, 40000, uuid_value=uid_a)
		self.assertEqual(draft_a["status"], "success")
		payment_a = draft_a["data"]["payment"]
		self.assertEqual(payment_a["mode_of_payment"], "Cash")
		sales_account = ensure_sales_cash_account(self.company, self.sp_sales1)
		self.assertEqual(payment_a["paid_to"], sales_account)

		row = self._outstanding_row(invoice)
		self.assertAlmostEqual(row["pending_confirmation_amount"], 40000.0, places=2)
		self.assertAlmostEqual(row["available_amount"], 60000.0, places=2)

		retry_a = self._payment_draft(invoice, 40000, uuid_value=uid_a)
		self.assertEqual(retry_a["status"], "exists")
		self.assertEqual(retry_a["data"]["payment"]["name"], payment_a["name"])
		self.assertAlmostEqual(self._outstanding_row(invoice)["pending_confirmation_amount"], 40000.0, places=2)

		draft_b = self._payment_draft(invoice, 60000)
		self.assertEqual(draft_b["status"], "success")
		row = self._outstanding_row(invoice)
		self.assertAlmostEqual(row["pending_confirmation_amount"], 100000.0, places=2)
		self.assertAlmostEqual(row["available_amount"], 0.0, places=2)

		uid_c = str(uuid.uuid4())
		with self.assertRaises(PaymentExceedsAvailableError) as ctx:
			self._payment_draft(invoice, 1000, uuid_value=uid_c)
		self.assertIn("sisa 0.0", str(ctx.exception))
		self.assertEqual(getattr(ctx.exception, "error_code", None), "payment_exceeds_available")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Payment Entry", {"custom_sfa_uuid": uid_c}))

		frappe.set_user(self.user_sales1)
		uid_d = str(uuid.uuid4())
		result = sync_api.push(
			operations=[
				{
					"op_uuid": uid_d,
					"type": "payment_entry_draft",
					**sync_owner_fields(),
					"payload": {
						"uuid": uid_d,
						"sales_invoice": invoice,
						"amount": 1000,
						"mode_of_payment": "Cash",
					},
				}
			]
		)["data"]["results"][0]
		self.assertEqual(result["status"], "failed")
		self.assertEqual(result.get("error_code"), "payment_exceeds_available")
		self.assertIn("sisa 0.0", result.get("message") or "")

	def test_submit_rejects_over_limit_and_allows_valid_sequence(self):
		invoice = self._make_invoice(100000)
		draft_a = self._payment_draft(invoice, 40000)["data"]["payment"]["name"]
		manual_b = self._standard_payment_draft(invoice, 70000, ignore_limit=True)
		with self.assertRaises(PaymentExceedsAvailableError):
			self._submit_payment(manual_b)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Payment Entry", manual_b, "docstatus"), 0)
		frappe.delete_doc("Payment Entry", manual_b, ignore_permissions=True, force=True)
		submitted_a = self._submit_payment(draft_a)
		self.assertEqual(submitted_a["data"]["payment"]["docstatus"], 1)
		frappe.set_user("Administrator")
		invoice_doc = frappe.get_doc("Sales Invoice", invoice)
		self.assertAlmostEqual(flt(invoice_doc.outstanding_amount), 60000.0, places=2)

		invoice2 = self._make_invoice(50000)
		draft_1 = self._payment_draft(invoice2, 20000)["data"]["payment"]["name"]
		draft_2 = self._payment_draft(invoice2, 30000)["data"]["payment"]["name"]
		first = self._submit_payment(draft_1)
		second = self._submit_payment(draft_2)
		self.assertEqual(first["data"]["payment"]["docstatus"], 1)
		self.assertEqual(second["data"]["payment"]["docstatus"], 1)
		frappe.set_user("Administrator")
		self.assertAlmostEqual(
			flt(frappe.db.get_value("Sales Invoice", invoice2, "outstanding_amount")), 0.0, places=2
		)

	def test_payment_entry_hook_blocks_desk_draft_over_available(self):
		invoice = self._make_invoice(100000)
		first = self._standard_payment_draft(invoice, 60000)
		self.assertTrue(first)
		with self.assertRaises(PaymentExceedsAvailableError):
			self._standard_payment_draft(invoice, 50000)
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.count(
				"Payment Entry Reference",
				{
					"reference_doctype": "Sales Invoice",
					"reference_name": invoice,
					"parent": ["!=", first],
				},
			),
			0,
		)

	def test_sales_to_cash_account_and_daily_deposit_report(self):
		sales_account = ensure_sales_cash_account(self.company, self.sp_sales1)
		self.assertEqual(
			frappe.db.get_value("Account", sales_account, "custom_sfa_sales_person"),
			self.sp_sales1,
		)
		self.assertEqual(
			frappe.db.get_value("Account", sales_account, "is_group"),
			0,
		)

		invoice1 = self._make_invoice(50000, posting_date=add_days(self.today, -5))
		payment1 = self._payment_draft(invoice1, 50000)["data"]["payment"]["name"]
		self._set_payment_posting_date(payment1, add_days(self.today, -2))
		self._submit_payment(payment1)

		invoice2 = self._make_invoice(20000)
		payment2 = self._payment_draft(invoice2, 20000)["data"]["payment"]["name"]
		self._submit_payment(payment2)

		deposit = self._make_internal_transfer(
			30000, add_days(self.today, -1), sales_account
		)
		self.assertTrue(deposit)

		frappe.set_user(self.user_accounts)
		columns, data, _, _, summary = execute_to_daily_deposit(
			{
				"company": self.company,
				"from_date": add_days(self.today, -7),
				"to_date": self.today,
				"sales_person": self.sp_sales1,
			}
		)
		fields = {row["fieldname"]: idx for idx, row in enumerate(columns)}
		self.assertIn("cash_received", fields)
		self.assertIn("deposited", fields)
		self.assertIn("not_deposited", fields)
		self.assertIn("age_days", fields)
		by_date = {getdate(row[fields["date"]]): row for row in data}
		day1 = by_date[add_days(self.today, -2)]
		self.assertAlmostEqual(flt(day1[fields["cash_received"]]), 50000.0, places=2)
		self.assertAlmostEqual(flt(day1[fields["deposited"]]), 0.0, places=2)
		self.assertAlmostEqual(flt(day1[fields["not_deposited"]]), 50000.0, places=2)
		self.assertEqual(day1[fields["age_days"]], 0)

		day2 = by_date[add_days(self.today, -1)]
		self.assertAlmostEqual(flt(day2[fields["cash_received"]]), 0.0, places=2)
		self.assertAlmostEqual(flt(day2[fields["deposited"]]), 30000.0, places=2)
		self.assertAlmostEqual(flt(day2[fields["not_deposited"]]), 20000.0, places=2)
		self.assertEqual(getdate(day2[fields["oldest_receipt_date"]]), add_days(self.today, -2))
		self.assertEqual(day2[fields["age_days"]], 1)

		day3 = by_date[self.today]
		self.assertAlmostEqual(flt(day3[fields["cash_received"]]), 20000.0, places=2)
		self.assertAlmostEqual(flt(day3[fields["deposited"]]), 0.0, places=2)
		self.assertAlmostEqual(flt(day3[fields["not_deposited"]]), 40000.0, places=2)
		self.assertEqual(getdate(day3[fields["oldest_receipt_date"]]), add_days(self.today, -2))
		self.assertEqual(day3[fields["age_days"]], 2)

		summary_map = {row["label"]: row["value"] for row in summary}
		self.assertAlmostEqual(flt(summary_map["Total Tunai Diterima"]), 70000.0, places=2)
		self.assertAlmostEqual(flt(summary_map["Total Sudah Disetor"]), 30000.0, places=2)
		self.assertAlmostEqual(flt(summary_map["Total Belum Disetor"]), 40000.0, places=2)

		frappe.set_user(self.user_sales1)
		with self.assertRaises(frappe.PermissionError):
			execute_to_daily_deposit(
				{"company": self.company, "from_date": self.today, "to_date": self.today}
			)

	def test_report_scope_blocks_cross_team_and_company_leaks(self):
		frappe.set_user("Administrator")
		manager = self._make_user("paymgrco", ["Sales Manager"])
		self._add_user_permission(manager, "Sales Person", self.sp_manager_b)
		frappe.set_user(manager)
		with self.assertRaises(frappe.PermissionError):
			execute_to_daily_deposit(
				{
					"company": self.company,
					"from_date": self.today,
					"to_date": self.today,
					"sales_person": self.sp_sales1,
				}
			)

		frappe.set_user("Administrator")
		other_company = frappe.get_all(
			"Company",
			filters={"name": ["!=", self.company]},
			pluck="name",
			limit=1,
		)[0]
		accounts = self._make_user("payaccco", ["Accounts User"])
		self._add_user_permission(accounts, "Company", other_company)
		frappe.set_user(accounts)
		with self.assertRaises(frappe.PermissionError):
			execute_to_daily_deposit(
				{
					"company": self.company,
					"from_date": self.today,
					"to_date": self.today,
					"sales_person": self.sp_sales1,
				}
			)
		_columns, data, _message, _chart, _summary = execute_to_daily_deposit(
			{
				"from_date": self.today,
				"to_date": self.today,
				"sales_person": self.sp_sales1,
			}
		)
		self.assertEqual(data, [])

	def test_cash_payment_does_not_require_transfer_proof(self):
		invoice = self._make_invoice(100000)
		res = self._payment_draft(invoice, 30000, mode="Cash")
		self.assertEqual(res["status"], "success")
		self.assertFalse(res["data"]["payment"].get("custom_sfa_transfer_proof"))

	def test_noncash_payment_requires_private_transfer_proof_and_attaches_file(self):
		invoice = self._make_invoice(100000)
		mode = self._make_noncash_mode()

		with self.assertRaises(frappe.ValidationError) as missing:
			self._payment_draft(
				invoice, 50000, mode=mode, reference_date=str(self.today)
			)
		self.assertIn("Foto bukti transfer wajib diisi", str(missing.exception))

		public_photo = self.make_photo(
			self.user_sales1, "proof-public", is_private=0
		)
		with self.assertRaises(frappe.ValidationError) as public:
			self._payment_draft(
				invoice,
				50000,
				mode=mode,
				transfer_proof=public_photo,
				reference_date=str(self.today),
			)
		self.assertIn("File privat", str(public.exception))

		foreign_photo = self.make_photo(self.user_sales2, "proof-foreign")
		with self.assertRaises(frappe.PermissionError):
			self._payment_draft(
				invoice,
				50000,
				mode=mode,
				transfer_proof=foreign_photo,
				reference_date=str(self.today),
			)

		uid = str(uuid.uuid4())
		photo = self.make_photo(self.user_sales1, "proof-valid")
		created = self._payment_draft(
			invoice,
			50000,
			uuid_value=uid,
			mode=mode,
			transfer_proof=photo,
			reference_date=str(self.today),
		)
		self.assertEqual(created["status"], "success")
		payment = created["data"]["payment"]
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

		replay = self._payment_draft(
			invoice,
			50000,
			uuid_value=uid,
			mode=mode,
			transfer_proof=photo,
			reference_date=str(self.today),
		)
		self.assertEqual(replay["status"], "exists")
		self.assertEqual(replay["data"]["payment"]["name"], payment["name"])
		self.assertEqual(frappe.db.count("Payment Entry", {"custom_sfa_uuid": uid}), 1)

	def test_noncash_sync_push_photo_and_submit_requires_attachment(self):
		invoice = self._make_invoice(100000)
		mode = self._make_noncash_mode()
		frappe.set_user(self.user_sales1)

		missing_uuid = str(uuid.uuid4())
		missing_op = {
			"op_uuid": missing_uuid,
			"type": "payment_entry_draft",
			**sync_owner_fields(),
			"payload": {
				"uuid": missing_uuid,
				"sales_invoice": invoice,
				"amount": 40000,
				"mode_of_payment": mode,
				"reference_no": "TRX-SYNC-MISSING",
				"reference_date": str(self.today),
			},
		}
		missing = sync_api.push(operations=[missing_op])["data"]
		self.assertEqual(missing["results"][0]["status"], "failed")
		self.assertIn("Foto bukti transfer wajib diisi", missing["results"][0]["message"])

		photo = self.make_photo(self.user_sales1, "proof-sync")
		sync_uuid = str(uuid.uuid4())
		sync_op = {
			"op_uuid": sync_uuid,
			"type": "payment_entry_draft",
			**sync_owner_fields(),
			"payload": {
				"uuid": sync_uuid,
				"sales_invoice": invoice,
				"amount": 40000,
				"mode_of_payment": mode,
				"reference_no": "TRX-SYNC",
				"reference_date": str(self.today),
				"photo": photo,
			},
		}
		pushed = sync_api.push(operations=[sync_op])["data"]
		self.assertEqual(pushed["results"][0]["status"], "success")
		payment = pushed["results"][0]["data"]["payment"]
		self.assertEqual(payment["custom_sfa_transfer_proof"], photo)
		self.assertEqual(
			frappe.db.get_value(
				"File", {"file_url": photo}, "attached_to_name"
			),
			payment["name"],
		)

		# Submit berhasil saat lampiran sah.
		submitted = self._submit_payment(payment["name"])
		self.assertEqual(submitted["status"], "success")

		# Draft non-tunai tanpa lampiran ditolak saat submit.
		second_invoice = self._make_invoice(80000)
		second_photo = self.make_photo(self.user_sales1, "proof-submit")
		second = self._payment_draft(
			second_invoice,
			30000,
			mode=mode,
			transfer_proof=second_photo,
			reference_date=str(self.today),
		)["data"]["payment"]
		frappe.set_user("Administrator")
		file_doc = frappe.get_doc(
			"File", frappe.db.get_value("File", {"file_url": second_photo}, "name")
		)
		file_doc.attached_to_doctype = None
		file_doc.attached_to_name = None
		file_doc.save(ignore_permissions=True)
		frappe.db.set_value(
			"Payment Entry",
			second["name"],
			"custom_sfa_transfer_proof",
			None,
			update_modified=False,
		)
		frappe.set_user(self.user_accounts)
		with self.assertRaises(frappe.ValidationError) as submit_missing:
			billing_api.submit_payment(name=second["name"])
		self.assertIn("bukti transfer", str(submit_missing.exception).lower())
		self.assertEqual(
			frappe.db.get_value("Payment Entry", second["name"], "docstatus"), 0
		)
