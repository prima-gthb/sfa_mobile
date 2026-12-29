import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, now_datetime, nowdate


class CanvassSession(Document):
	def validate(self):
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
		if self.vehicle_warehouse and not cint(
			frappe.db.get_value(
				"Warehouse", self.vehicle_warehouse, "custom_sfa_is_vehicle_warehouse"
			)
		):
			frappe.throw(
				_("Gudang kendaraan harus bertanda SFA Vehicle Warehouse."), frappe.ValidationError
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
