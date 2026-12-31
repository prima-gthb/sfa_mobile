import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class SFADevice(Document):
	def before_insert(self):
		if not self.first_seen_at:
			self.first_seen_at = now_datetime()
		if not self.last_seen_at:
			self.last_seen_at = self.first_seen_at
		if not self.status:
			self.status = "Pending"

	def validate(self):
		if not self.user or not self.device_id:
			frappe.throw(_("User dan Device ID wajib diisi."), frappe.ValidationError)
		duplicate = frappe.db.get_value(
			"SFA Device",
			{
				"user": self.user,
				"device_id": self.device_id,
				"name": ["!=", self.name or ""],
			},
			"name",
		)
		if duplicate:
			frappe.throw(
				_("Perangkat ini sudah terdaftar untuk user tersebut ({0}).").format(duplicate),
				frappe.ValidationError,
			)
		now = now_datetime()
		if self.status == "Active":
			if not self.approved_by and not getattr(self.flags, "sfa_auto_bind", False):
				self.approved_by = frappe.session.user
			if not self.approved_at:
				self.approved_at = now
		elif self.status == "Revoked":
			if not self.revoked_at:
				self.revoked_at = now

	def after_insert(self):
		if self.status == "Active":
			self._activate_binding()

	def on_update(self):
		before = self._doc_before_save
		previous_status = getattr(before, "status", None) if before else None
		if self.status == "Active" and previous_status != "Active":
			self._activate_binding()
		elif self.status == "Revoked" and previous_status != "Revoked":
			self._revoke_tokens()

	def _activate_binding(self):
		if getattr(self.flags, "sfa_auto_bind", False):
			return
		now = now_datetime()
		others = frappe.get_all(
			"SFA Device",
			filters={
				"user": self.user,
				"status": "Active",
				"name": ["!=", self.name],
			},
			pluck="name",
		)
		for name in others:
			frappe.db.set_value(
				"SFA Device",
				name,
				{"status": "Revoked", "revoked_at": now},
				update_modified=False,
			)
		self._revoke_tokens()

	def _revoke_tokens(self):
		from sfa_mobile.utils.security import revoke_mobile_tokens

		revoke_mobile_tokens(self.user)
