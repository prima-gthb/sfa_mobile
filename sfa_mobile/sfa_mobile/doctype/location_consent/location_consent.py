import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.context import get_employee_for_user, get_sales_person_for_employee


class LocationConsent(Document):
	def before_insert(self):
		user = frappe.session.user
		if user == "Administrator" and self.user:
			user = self.user
		else:
			self.user = user
		employee = get_employee_for_user(user)
		if not employee:
			frappe.throw(_("Akun Anda belum terhubung ke data Employee."), frappe.PermissionError)
		if self.employee and self.employee != employee.name:
			frappe.throw(_("Persetujuan hanya dapat dibuat untuk diri sendiri."), frappe.PermissionError)
		self.employee = employee.name
		self.sales_person = get_sales_person_for_employee(employee.name)
		self.consented_at = now_datetime()
		roles = set(frappe.get_roles(user))
		if not (roles & {"Sales User", "Canvasser", "Sales Manager", "System Manager"}) and user != "Administrator":
			frappe.throw(_("Role Anda tidak diizinkan memberi persetujuan."), frappe.PermissionError)
