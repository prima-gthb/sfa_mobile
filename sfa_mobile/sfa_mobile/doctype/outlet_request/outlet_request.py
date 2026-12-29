import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.geo import validate_coordinates

MANAGER_ROLES = {"Sales Manager", "System Manager"}
IMMUTABLE_FIELDS = ("uuid", "prospect_name", "sales_person", "territory", "requested_by")


class OutletRequest(Document):
	def before_insert(self):
		user = frappe.session.user
		if not self.requested_by:
			self.requested_by = user
		if self.status and self.status != "Pending":
			frappe.throw(_("Status awal permintaan outlet harus Pending."), frappe.ValidationError)
		self.status = "Pending"
		validate_coordinates(self.latitude, self.longitude)
		if not (set(frappe.get_roles(user)) & MANAGER_ROLES) and self.requested_by != user:
			frappe.throw(_("requested_by harus akun Anda sendiri."), frappe.PermissionError)

	def validate(self):
		validate_coordinates(self.latitude, self.longitude)
		roles = set(frappe.get_roles())
		is_manager = bool(roles & MANAGER_ROLES)
		before = self._doc_before_save
		if not before:
			return
		if not is_manager and self.owner != frappe.session.user:
			frappe.throw(_("Anda hanya dapat mengubah permintaan milik sendiri."), frappe.PermissionError)
		for field in IMMUTABLE_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(_("Field {0} tidak dapat diubah.").format(field), frappe.ValidationError)
		if before.status != "Pending":
			frappe.throw(_("Permintaan yang sudah direview tidak dapat diubah."), frappe.ValidationError)
		if self.status != before.status:
			if not is_manager:
				frappe.throw(
					_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
				)
			if self.status not in ("Approved", "Rejected"):
				frappe.throw(_("Status review tidak valid."), frappe.ValidationError)
			if self.status == "Approved" and not (self.customer and self.address and self.contact):
				frappe.throw(
					_("Persetujuan NOO harus menyertakan Customer, Address, dan Contact."),
					frappe.ValidationError,
				)
		elif not is_manager and any(
			self.get(field) != before.get(field) for field in ("customer", "address", "contact", "review_notes")
		):
			frappe.throw(
				_("Hanya Sales Manager yang dapat mengisi data review."), frappe.PermissionError
			)
