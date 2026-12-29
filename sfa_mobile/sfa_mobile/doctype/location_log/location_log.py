import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.attendance import has_location_consent, is_within_attendance_window


class LocationLog(Document):
	def before_insert(self):
		if not self.server_time:
			self.server_time = now_datetime()
		if not self.user:
			self.user = frappe.session.user

	def validate(self):
		user = frappe.session.user
		if self.user != user and user != "Administrator" and "System Manager" not in frappe.get_roles(user):
			frappe.throw(_("Log lokasi hanya dapat dibuat untuk diri sendiri."), frappe.PermissionError)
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
