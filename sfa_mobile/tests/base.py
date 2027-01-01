import uuid
from io import BytesIO

import frappe
from PIL import Image
from frappe.tests import IntegrationTestCase


def sync_owner_fields(user=None):
	return {
		"owner_user": user or frappe.session.user,
		"owner_server": "http://test.local",
	}


class SFATestCase(IntegrationTestCase):
	@classmethod
	def make_photo(cls, user, label="photo", is_private=1, attach_to=None):
		from frappe.utils.file_manager import save_file

		previous = frappe.session.user
		frappe.set_user(user)
		try:
			name = f"sfa-{label}-{uuid.uuid4().hex[:10]}.jpg"
			payload = uuid.uuid4().bytes
			image = Image.frombytes("RGB", (8, 8), (payload * 12)[: 8 * 8 * 3])
			buffer = BytesIO()
			image.save(buffer, format="JPEG")
			dt, dn = attach_to if attach_to else (None, None)
			file_doc = save_file(
				name, buffer.getvalue(), dt, dn, is_private=is_private
			)
			return file_doc.file_url
		finally:
			frappe.set_user(previous)

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		from sfa_mobile.utils.native_fields import ensure_native_records

		ensure_native_records()
		cls.suffix = uuid.uuid4().hex[:6]
		cls._create_base_data()
		cls.addClassCleanup(cls._cleanup_test_data)

	@classmethod
	def _create_base_data(cls):
		cls.company = (
			"Prima Plantation"
			if frappe.db.exists("Company", "Prima Plantation")
			else frappe.get_all("Company", limit=1, pluck="name")[0]
		)
		if frappe.db.exists("Gender", "Male"):
			cls.gender = "Male"
		elif frappe.db.count("Gender"):
			cls.gender = frappe.get_all("Gender", limit=1, pluck="name")[0]
		else:
			gender = frappe.get_doc({"doctype": "Gender", "gender": "Male"})
			gender.insert()
			cls.gender = gender.name
		cls.customer_group = (
			"Commercial"
			if frappe.db.exists("Customer Group", "Commercial")
			else frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
		)
		cls.item_group = (
			"Sparepart"
			if frappe.db.exists("Item Group", "Sparepart")
			else frappe.db.get_value("Item Group", {"is_group": 0}, "name")
		)
		cls.base_item_code = f"_TEST-SFA-BASE-ITEM-{cls.suffix}"
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": cls.base_item_code,
				"item_name": f"_Test SFA Base Item {cls.suffix}",
				"item_group": cls.item_group,
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"is_sales_item": 1,
			}
		).insert()

		cls.territory_a = cls._make_territory("A")
		cls.territory_b = cls._make_territory("B")

		cls.sp_manager_a = cls._make_sales_person(
			f"_Test SFA Manager A {cls.suffix}", parent="Sales Team", is_group=1
		)
		cls.sp_manager_b = cls._make_sales_person(
			f"_Test SFA Manager B {cls.suffix}", parent="Sales Team", is_group=1
		)

		cls.user_sales1, cls.emp_sales1, cls.sp_sales1 = cls._make_sales_identity(
			"sales1", cls.sp_manager_a, cls.territory_a
		)
		cls.user_sales2, cls.emp_sales2, cls.sp_sales2 = cls._make_sales_identity(
			"sales2", cls.sp_manager_a, cls.territory_a
		)
		cls.user_sales_b, cls.emp_sales_b, cls.sp_sales_b = cls._make_sales_identity(
			"salesb", cls.sp_manager_b, cls.territory_b
		)

		cls.user_manager_a = cls._make_user("manager_a", ["Sales Manager"])
		cls._add_user_permission(cls.user_manager_a, "Sales Person", cls.sp_manager_a)
		cls.user_canvasser = cls._make_user("canvasser", ["Sales User", "Canvasser"])

		cls.customer_a1 = cls._make_customer(
			"A", cls.territory_a, cls.sp_sales1, lat=-5.1400, lng=119.4300
		)
		cls.customer_a2 = cls._make_customer(
			"B", cls.territory_a, cls.sp_sales1, lat=-5.1400, lng=119.4400
		)
		cls.customer_a3 = cls._make_customer(
			"C", cls.territory_a, cls.sp_sales1, lat=-5.1400, lng=119.4500
		)
		cls.customer_sales2 = cls._make_customer(
			"D", cls.territory_a, cls.sp_sales2, lat=-5.1410, lng=119.4310
		)
		cls.customer_b1 = cls._make_customer(
			"E", cls.territory_b, cls.sp_sales_b, lat=-5.1400, lng=119.5000
		)

	@classmethod
	def _make_territory(cls, tag):
		doc = frappe.get_doc(
			{
				"doctype": "Territory",
				"territory_name": f"_Test SFA Territory {tag} {cls.suffix}",
				"parent_territory": "All Territories",
				"is_group": 0,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_sales_person(cls, name, parent, is_group=0, employee=None):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Person",
				"sales_person_name": name,
				"parent_sales_person": parent,
				"is_group": is_group,
				"enabled": 1,
				"employee": employee,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_user(cls, key, roles):
		email = f"sfa.test.{key}.{cls.suffix}@example.com"
		doc = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": f"SFA {key}",
				"user_type": "System User",
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_employee(cls, key, user):
		series = frappe.get_meta("Employee").get_field("naming_series").options or "HR-EMP-"
		series = series.splitlines()[0].strip()
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"naming_series": series,
				"first_name": f"SFA {key} {cls.suffix}",
				"gender": cls.gender,
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2024-01-01",
				"status": "Active",
				"company": cls.company,
				"user_id": user,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _add_user_permission(cls, user, allow, for_value):
		doc = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": allow,
				"for_value": for_value,
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _make_sales_identity(cls, key, manager_sp, territory):
		user = cls._make_user(key, ["Sales User"])
		employee = cls._make_employee(key, user)
		sales_person = cls._make_sales_person(
			f"_Test SFA SP {key} {cls.suffix}",
			parent=manager_sp,
			is_group=0,
			employee=employee,
		)
		cls._add_user_permission(user, "Territory", territory)
		cls._add_user_permission(user, "Sales Person", sales_person)
		return user, employee, sales_person

	@classmethod
	def _make_customer(cls, tag, territory, sales_person, lat, lng, frequency="1x/minggu"):
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"_Test SFA Outlet {cls.suffix} {tag}",
				"customer_type": "Company",
				"customer_group": cls.customer_group,
				"territory": territory,
				"custom_sfa_latitude": lat,
				"custom_sfa_longitude": lng,
				"custom_sfa_visit_frequency": frequency,
				"sales_team": [
					{
						"sales_person": sales_person,
						"allocated_percentage": 100,
					}
				],
			}
		)
		doc.insert()
		return doc.name

	@classmethod
	def _cleanup_test_data(cls):
		frappe.set_user("Administrator")
		# Best-effort cleanup; IntegrationTestCase also rolls back the class transaction.
		sales_persons = (cls.sp_sales1, cls.sp_sales2, cls.sp_sales_b)
		try:
			for doctype in ("Store Visit", "Location Log", "Sync Log", "Outlet Request", "Geo Tag Request", "Route Plan", "Location Consent"):
				names = frappe.get_all(
					doctype,
					filters={"sales_person": ["in", sales_persons]},
					pluck="name",
				)
				for name in names:
					try:
						frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
					except Exception:
						pass
			customer_names = frappe.get_all(
				"Sales Team",
				filters={"parenttype": "Customer", "sales_person": ["in", sales_persons]},
				pluck="parent",
			)
			for name in customer_names:
				try:
					frappe.delete_doc("Customer", name, ignore_permissions=True, force=True)
				except Exception:
					pass
			if getattr(cls, "base_item_code", None) and frappe.db.exists("Item", cls.base_item_code):
				try:
					frappe.delete_doc("Item", cls.base_item_code, ignore_permissions=True, force=True)
				except Exception:
					pass
		except Exception:
			pass

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.sql(
			"update `tabStore Visit` set status = 'Completed', "
			"checkout_time = coalesce(checkout_time, %s) where status = 'Checked In'",
			(frappe.utils.now_datetime(),),
		)
		super().tearDown()
