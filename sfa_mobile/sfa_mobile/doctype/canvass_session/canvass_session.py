import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, now_datetime, nowdate

from sfa_mobile.utils.native_fields import is_vehicle_warehouse_name

OPEN_LOCKED_FIELDS = (
	"uuid",
	"session_date",
	"sales_person",
	"employee",
	"user",
	"company",
	"vehicle_warehouse",
	"opening_cash",
	"opened_at",
)


class CanvassSession(Document):
	def _server_action(self):
		return getattr(frappe.flags, "sfa_canvass_session_action", None)

	def before_insert(self):
		if self._server_action() != "open":
			frappe.throw(
				_("Canvass Session hanya dapat dibuat melalui server."), frappe.PermissionError
			)
		if self.status and self.status != "Open":
			frappe.throw(
				_("Sesi canvass baru harus berstatus Open."), frappe.ValidationError
			)
		self.status = "Open"
		self.opened_at = now_datetime()
		self.deposited_amount = 0
		self.reconciled_by = None
		self.reconciled_at = None

	def validate(self):
		action = self._server_action()
		before = self._doc_before_save
		if before is None:
			self._validate_new(action)
		else:
			self._validate_update(before, action)

		if not self.session_date:
			self.session_date = nowdate()
		if not self.opened_at and self.status == "Open":
			self.opened_at = now_datetime()
		if self.status == "Open" and self.user:
			existing = frappe.db.get_value(
				"Canvass Session",
				{
					"user": self.user,
					"session_date": self.session_date,
					"status": "Open",
					"name": ["!=", self.name or ""],
				},
				"name",
			)
			if existing:
				frappe.throw(
					_("Masih ada sesi canvass Open untuk user ini pada tanggal tersebut: {0}.").format(
						existing
					),
					frappe.ValidationError,
				)
		if self.vehicle_warehouse and not is_vehicle_warehouse_name(self.vehicle_warehouse):
			frappe.throw(
				_("Gudang kendaraan harus bertipe Warehouse Type Vehicle."), frappe.ValidationError
			)
		if self.status == "Closed" and not self.closed_at:
			self.closed_at = now_datetime()
		if self.status == "Reconciled":
			if not self.reconciled_at:
				self.reconciled_at = now_datetime()
			if not self.reconciled_by:
				self.reconciled_by = frappe.session.user
		deposit_total = sum(flt(row.amount) for row in self.get("deposits") or [])
		if self.get("deposits") and abs(deposit_total - flt(self.deposited_amount)) > 0.01:
			frappe.throw(
				_("Total rincian setoran ({0}) harus sama dengan deposited_amount ({1}).").format(
					deposit_total, flt(self.deposited_amount)
				),
				frappe.ValidationError,
			)

	def _validate_new(self, action):
		if action != "open":
			frappe.throw(
				_("Canvass Session hanya dapat dibuat melalui server."), frappe.PermissionError
			)
		if self.status != "Open":
			frappe.throw(_("Sesi canvass baru harus berstatus Open."), frappe.ValidationError)
		if self.deposited_amount or self.get("deposits"):
			frappe.throw(
				_("Setoran hanya dapat diisi saat menutup sesi canvass."), frappe.ValidationError
			)
		if self.reconciled_by or self.reconciled_at:
			frappe.throw(_("Rekonsiliasi belum dapat diisi."), frappe.ValidationError)
		if frappe.session.user != "Administrator" and "Canvasser" not in frappe.get_roles():
			frappe.throw(_("Hanya Canvasser yang dapat membuka sesi canvass."), frappe.PermissionError)

	def _validate_update(self, before, action):
		if action not in ("close", "reconcile", "late_deposit"):
			frappe.throw(
				_("Canvass Session hanya dapat diubah melalui server."), frappe.PermissionError
			)
		for field in OPEN_LOCKED_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(
					_("Field {0} tidak dapat diubah melalui REST.").format(field),
					frappe.ValidationError,
				)
		if action == "close":
			if before.status != "Open" or self.status != "Closed":
				frappe.throw(
					_("Transisi penutupan harus dari Open ke Closed."), frappe.ValidationError
				)
			if frappe.session.user != "Administrator":
				if "Canvasser" not in frappe.get_roles():
					frappe.throw(_("Hanya Canvasser yang dapat menutup sesi."), frappe.PermissionError)
				if self.user != frappe.session.user:
					frappe.throw(_("Sesi canvass milik user lain."), frappe.PermissionError)
			if self.reconciled_by != before.reconciled_by or self.reconciled_at != before.reconciled_at:
				frappe.throw(_("Rekonsiliasi hanya diisi melalui aksi rekonsiliasi."), frappe.ValidationError)
			from sfa_mobile.utils.canvass_credit import ensure_cash_canvass_settled

			ensure_cash_canvass_settled(self.name)
			return
		if action == "late_deposit":
			if before.status != "Closed" or self.status != "Closed":
				frappe.throw(
					_("Setoran susulan hanya untuk sesi berstatus Closed."),
					frappe.ValidationError,
				)
			if frappe.session.user != "Administrator":
				if "Accounts User" not in frappe.get_roles():
					frappe.throw(
						_("Hanya Accounts User yang dapat mencatat setoran susulan."),
						frappe.PermissionError,
					)
				if frappe.session.user in (self.user, self.owner):
					frappe.throw(
						_("Pembuat sesi canvass tidak dapat mencatat setoran susulan miliknya sendiri."),
						frappe.PermissionError,
					)
			for field in (
				"closed_at",
				"reconciled_by",
				"reconciled_at",
				"notes",
				"reconcile_notes",
			):
				if self.get(field) != before.get(field):
					frappe.throw(
						_("Field {0} tidak dapat diubah melalui setoran susulan.").format(field),
						frappe.ValidationError,
					)
			self._validate_late_deposit_append(before)
			return
		if before.status != "Closed" or self.status != "Reconciled":
			frappe.throw(
				_("Transisi rekonsiliasi harus dari Closed ke Reconciled."), frappe.ValidationError
			)
		if frappe.session.user != "Administrator":
			if "Accounts User" not in frappe.get_roles():
				frappe.throw(_("Hanya Accounts User yang dapat merekonsiliasi sesi."), frappe.PermissionError)
		if frappe.session.user in (self.user, self.owner):
			frappe.throw(
				_("Pembuat sesi canvass tidak dapat merekonsiliasi sesinya sendiri."),
				frappe.PermissionError,
			)
		if (
			flt(self.deposited_amount) != flt(before.deposited_amount)
			or len(self.get("deposits") or []) != len(before.get("deposits") or [])
			or any(
				row.amount != prev.amount or row.mode_of_payment != prev.mode_of_payment
				for row, prev in zip(self.get("deposits") or [], before.get("deposits") or [])
			)
		):
			frappe.throw(
				_("Setoran tidak dapat diubah saat rekonsiliasi."), frappe.ValidationError
			)
		from sfa_mobile.utils.canvass_credit import ensure_cash_canvass_settled

		ensure_cash_canvass_settled(self.name)
	def _validate_late_deposit_append(self, before):
		old_rows = before.get("deposits") or []
		new_rows = self.get("deposits") or []
		if len(new_rows) < len(old_rows):
			frappe.throw(
				_("Baris setoran lama tidak boleh dihapus."), frappe.ValidationError
			)
		for old_row, new_row in zip(old_rows, new_rows):
			if not _deposit_row_equal(old_row, new_row):
				frappe.throw(
					_("Baris setoran lama tidak boleh diubah."), frappe.ValidationError
				)
		for row in new_rows[len(old_rows) :]:
			if (row.get("recorded_by") or "").strip() != frappe.session.user and frappe.session.user != "Administrator":
				frappe.throw(
					_("Pencatat setoran susulan harus pengguna yang melakukan aksi."),
					frappe.ValidationError,
				)
			if not (row.get("reason") or "").strip():
				frappe.throw(
					_("Alasan setoran susulan wajib diisi."), frappe.ValidationError
				)
			if not (row.get("reference_no") or "").strip():
				frappe.throw(
					_("Referensi setoran susulan wajib diisi."), frappe.ValidationError
				)
			if not (row.get("late_deposit_uuid") or "").strip():
				frappe.throw(
					_("UUID setoran susulan wajib diisi."), frappe.ValidationError
				)


def _deposit_row_equal(old_row, new_row):
	if abs(flt(old_row.get("amount")) - flt(new_row.get("amount"))) > 0.0001:
		return False
	old_date = old_row.get("deposit_date")
	new_date = new_row.get("deposit_date")
	if (str(getdate(old_date)) if old_date else None) != (
		str(getdate(new_date)) if new_date else None
	):
		return False
	for field in (
		"mode_of_payment",
		"reference_no",
		"payment_entry",
		"recorded_by",
		"reason",
		"late_deposit_uuid",
	):
		old_value = (str(old_row.get(field)).strip() or None) if old_row.get(field) else None
		new_value = (str(new_row.get(field)).strip() or None) if new_row.get(field) else None
		if old_value != new_value:
			return False
	return True

