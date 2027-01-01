import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.queue_actions import normalize_action_type, validate_action_fields


class QueueActionLog(Document):
	def before_insert(self):
		if not self.user:
			self.user = frappe.session.user
		if self.user != frappe.session.user and "System Manager" not in frappe.get_roles():
			frappe.throw(_("Aksi antrean hanya dapat dibuat untuk diri sendiri."), frappe.PermissionError)
		if not self.received_at:
			self.received_at = now_datetime()

	def validate(self):
		self.action_type = normalize_action_type(self.action_type)
		validate_action_fields(self)
