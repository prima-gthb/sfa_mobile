import frappe
from frappe import _
from frappe.model.document import Document

from sfa_mobile.utils.geo import haversine_meters, validate_coordinates

MANAGER_ROLES = {"Sales Manager", "System Manager"}
IMMUTABLE_FIELDS = ("uuid", "customer", "sales_person", "requested_by")


class GeoTagRequest(Document):
	def before_insert(self):
		user = frappe.session.user
		if not self.requested_by:
			self.requested_by = user
		if self.status and self.status != "Pending":
			frappe.throw(_("Status awal geo-tag request harus Pending."), frappe.ValidationError)
		self.status = "Pending"
		validate_coordinates(self.latitude, self.longitude)
		if not (set(frappe.get_roles(user)) & MANAGER_ROLES) and self.requested_by != user:
			frappe.throw(_("requested_by harus akun Anda sendiri."), frappe.PermissionError)
		self._compute_distance()

	def validate(self):
		validate_coordinates(self.latitude, self.longitude)
		roles = set(frappe.get_roles())
		is_manager = bool(roles & MANAGER_ROLES)
		before = self._doc_before_save
		if not before:
			return
		if not is_manager and self.owner != frappe.session.user:
			frappe.throw(_("Anda hanya dapat mengubah usulan milik sendiri."), frappe.PermissionError)
		for field in IMMUTABLE_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(_("Field {0} tidak dapat diubah.").format(field), frappe.ValidationError)
		if before.status != "Pending":
			frappe.throw(_("Usulan yang sudah direview tidak dapat diubah."), frappe.ValidationError)
		if self.status != before.status:
			if not is_manager:
				frappe.throw(
					_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
				)
			if self.status not in ("Approved", "Rejected"):
				frappe.throw(_("Status review tidak valid."), frappe.ValidationError)
		elif not is_manager and self.get("review_notes") != before.get("review_notes"):
			frappe.throw(_("Hanya Sales Manager yang dapat mengisi data review."), frappe.PermissionError)

	def _compute_distance(self):
		existing = frappe.db.get_value(
			"Customer",
			self.customer,
			["custom_sfa_latitude", "custom_sfa_longitude"],
			as_dict=True,
		)
		if existing and existing.custom_sfa_latitude is not None and existing.custom_sfa_longitude is not None:
			dist = haversine_meters(
				self.latitude, self.longitude, existing.custom_sfa_latitude, existing.custom_sfa_longitude
			)
			self.distance_from_existing_m = round(dist, 1)
		else:
			self.distance_from_existing_m = None
