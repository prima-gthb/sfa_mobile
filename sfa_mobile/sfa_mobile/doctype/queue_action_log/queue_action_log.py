import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from sfa_mobile.utils.queue_actions import normalize_action_type, validate_action_fields


DECIDABLE_ROLES = {"Sales Manager", "Accounts User"}
DECISION_VALUES = ("Ditolak", "Sudah Dicatat")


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
		self._validate_decision()

	def _validate_decision(self):
		before = self._doc_before_save
		decision = (self.decision or "").strip()
		before_decision = (before.decision or "").strip() if before else ""
		reference = (self.decision_reference or "").strip()
		reason = (self.decision_reason or "").strip()
		if before_decision:
			if (
				decision != before_decision
				or reference != (before.decision_reference or "").strip()
				or reason != (before.decision_reason or "").strip()
			):
				frappe.throw(
					_("Keputusan antrean sudah final dan tidak dapat diubah."),
					frappe.ValidationError,
				)
			self.decision = before_decision
			self.decision_reference = reference
			self.decision_reason = reason
			return
		if not decision and not reference and not reason:
			return
		if self.action_type != "Review":
			frappe.throw(
				_("Keputusan hanya dapat diisi untuk aksi Review."), frappe.ValidationError
			)
		if decision not in DECISION_VALUES:
			frappe.throw(
				_("Keputusan harus Ditolak atau Sudah Dicatat."), frappe.ValidationError
			)
		user = frappe.session.user
		if user != "Administrator":
			roles = set(frappe.get_roles(user))
			if not roles & DECIDABLE_ROLES:
				frappe.throw(
					_("Hanya Sales Manager atau Accounts User yang dapat memutuskan antrean."),
					frappe.PermissionError,
				)
			if user in (self.user, self.owner):
				frappe.throw(
					_("Pembuat transaksi tidak boleh memutuskan antreannya sendiri."),
					frappe.PermissionError,
				)
		if not reference:
			frappe.throw(_("Nomor dokumen wajib diisi untuk keputusan antrean."), frappe.ValidationError)
		if not reason:
			frappe.throw(_("Alasan keputusan wajib diisi."), frappe.ValidationError)
		self.decided_by = user
		self.decided_at = now_datetime()
