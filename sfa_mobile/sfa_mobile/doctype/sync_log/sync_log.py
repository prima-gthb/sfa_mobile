import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class SyncLog(Document):
	def before_insert(self):
		if not self.user:
			self.user = frappe.session.user
		if self.user != frappe.session.user and "System Manager" not in frappe.get_roles():
			frappe.throw(_("Sync Log hanya dapat dibuat untuk diri sendiri."), frappe.PermissionError)
		if not self.finished_at:
			self.finished_at = now_datetime()
