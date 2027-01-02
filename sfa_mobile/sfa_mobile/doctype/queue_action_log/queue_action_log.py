import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from sfa_mobile.utils.queue_actions import normalize_action_type, validate_action_fields


DECIDABLE_ROLES = {"Sales Manager", "Accounts User"}
DECISION_VALUES = ("Ditolak", "Sudah Dicatat")


class QueueActionLog(Document):
	def before_insert(self):
		if not self.user:
			self.user = frappe.session.user
		self.review_closed = 0
		self.review_closed_at = None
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
		before_reference = (before.decision_reference or "").strip() if before else ""
		reason = (self.decision_reason or "").strip()
		before_reason = (before.decision_reason or "").strip() if before else ""
		if before is not None:
			if cint(self.review_closed) != cint(before.review_closed) or (
				self.review_closed_at != before.review_closed_at
			):
				frappe.throw(
					_("Status penutupan log Review hanya dapat diubah oleh sistem."),
					frappe.PermissionError,
				)
		decision_attempt = (
			decision != before_decision
			or reference != before_reference
			or reason != before_reason
		) and bool(decision or reference or reason)
		if before_decision:
			if decision_attempt:
				frappe.throw(
					_("Keputusan antrean sudah final dan tidak dapat diubah."),
					frappe.ValidationError,
				)
			self.decision = before_decision
			self.decision_reference = reference
			self.decision_reason = reason
			return
		if self.name and decision_attempt:
			frappe.db.get_value("Queue Action Log", self.name, "name", for_update=True)
			current = frappe.db.get_value(
				"Queue Action Log",
				self.name,
				["decision", "decision_reference", "decision_reason", "review_closed"],
				as_dict=True,
			)
			if current:
				cur_decision = (current.decision or "").strip()
				cur_reference = (current.decision_reference or "").strip()
				cur_reason = (current.decision_reason or "").strip()
				if cint(current.review_closed) or cint(
					frappe.db.get_value("Queue Action Log", self.name, "review_closed") or 0
				):
					frappe.throw(
						_(
							"Log Review sudah ditutup karena transaksi berhasil dikirim ulang; "
							"keputusan tidak dapat diisi."
						),
						frappe.ValidationError,
					)
				if cur_decision or cur_reference or cur_reason:
					if (
						cur_decision != before_decision
						or cur_reference != before_reference
						or cur_reason != before_reason
					):
						frappe.throw(
							_(
								"Keputusan antrean sudah diproses bersamaan. "
								"Muat ulang dokumen sebelum memutuskan."
							),
							frappe.ValidationError,
						)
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
