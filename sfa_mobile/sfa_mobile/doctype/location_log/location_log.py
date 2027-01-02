import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.attendance import has_location_consent, is_within_attendance_window
from sfa_mobile.utils.context import get_employee_for_user, get_sales_person_for_employee


class LocationLog(Document):
	def before_insert(self):
		self.user = self.user or frappe.session.user
		self._sync_identity_from_user()
		self.server_time = now_datetime()

	def validate(self):
		user = frappe.session.user
		if not self.user:
			self.user = user
		if self.user != user and user != "Administrator" and "System Manager" not in frappe.get_roles(user):
			frappe.throw(_("Log lokasi hanya dapat dibuat untuk diri sendiri."), frappe.PermissionError)
		self._sync_identity_from_user()
		if self.is_new():
			self.server_time = self.server_time or now_datetime()
		else:
			previous_server_time = frappe.db.get_value("Location Log", self.name, "server_time")
			self.server_time = previous_server_time or now_datetime()
		settings = frappe.get_cached_doc("SFA Settings")
		if settings.mock_location_action == "Block" and self.is_mock_location:
			frappe.throw(_("Mock location terdeteksi pada log lokasi."), frappe.ValidationError)
		if settings.require_location_consent and not has_location_consent(self.user):
			frappe.throw(_("Persetujuan pelacakan lokasi belum diberikan."), frappe.PermissionError)
		if not is_within_attendance_window(self.employee, self.recorded_at):
			frappe.throw(
				_("Log lokasi hanya diterima di antara absen masuk dan pulang."),
				frappe.ValidationError,
			)

	def _sync_identity_from_user(self):
		employee = get_employee_for_user(self.user)
		if not employee:
			frappe.throw(
				_("Akun ini belum terhubung ke data Employee."),
				frappe.PermissionError,
			)
		expected_sales_person = get_sales_person_for_employee(employee.name)
		if self.employee and self.employee != employee.name:
			frappe.throw(
				_("Employee log lokasi harus sesuai dengan pengguna yang login."),
				frappe.PermissionError,
			)
		if self.sales_person and self.sales_person != expected_sales_person:
			frappe.throw(
				_("Sales Person log lokasi harus sesuai dengan pengguna yang login."),
				frappe.PermissionError,
			)
		self.employee = employee.name
		self.sales_person = expected_sales_person
