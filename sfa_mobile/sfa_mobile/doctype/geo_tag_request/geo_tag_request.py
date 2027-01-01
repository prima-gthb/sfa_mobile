import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from sfa_mobile.utils.field_guard import (
	get_settings,
	summarize_review_reasons,
	time_flags,
	validate_gps_accuracy,
	validate_mock_location,
	validate_photo,
)
from sfa_mobile.utils.geo import has_coordinates, haversine_meters, validate_coordinates

MANAGER_ROLES = {"Sales Manager", "System Manager"}
IMMUTABLE_FIELDS = (
	"uuid",
	"customer",
	"sales_person",
	"requested_by",
	"device_time",
	"server_time",
	"device_time_skew_seconds",
	"time_skew_flagged",
	"late_sync",
	"is_mock_location",
	"review_required",
	"review_reasons",
)


class GeoTagRequest(Document):
	def _server_action(self):
		return getattr(frappe.flags, "sfa_geo_tag_request_action", None)

	def before_insert(self):
		settings = get_settings()
		user = frappe.session.user
		if not self.requested_by:
			self.requested_by = user
		if self.status and self.status != "Pending":
			frappe.throw(_("Status awal geo-tag request harus Pending."), frappe.ValidationError)
		self.status = "Pending"
		validate_coordinates(self.latitude, self.longitude)
		if not (set(frappe.get_roles(user)) & MANAGER_ROLES) and self.requested_by != user:
			frappe.throw(_("requested_by harus akun Anda sendiri."), frappe.PermissionError)

		validate_gps_accuracy(self.accuracy, settings, "pengajuan geo-tag")
		validate_mock_location(self.is_mock_location, settings, "Pengajuan geo-tag")
		self.photo = validate_photo(
			self.photo,
			user=user,
			label="Foto geo-tag",
			required=False,
		)

		server_time = now_datetime()
		self.server_time = server_time
		flags = time_flags(self.device_time, server_time, settings)
		self.device_time = flags["device_time"]
		self.device_time_skew_seconds = flags["skew_seconds"]
		self.time_skew_flagged = flags["time_skew_flagged"]
		self.late_sync = flags["late_sync"]
		reasons = []
		if flags["device_time_missing"]:
			reasons.append("device_time_missing")
		if flags["time_skew_flagged"]:
			reasons.append("time_skew")
		if flags["late_sync"]:
			reasons.append("late_sync")
		if cint(self.is_mock_location):
			reasons.append("mock_location")
		self.review_reasons = summarize_review_reasons(reasons)
		self.review_required = 1 if reasons else 0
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
		action = self._server_action()
		if action == "review" and not is_manager:
			frappe.throw(
				_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
			)
		review_fields = ("status", "reviewed_by", "reviewed_at", "review_notes")
		if action != "review" and any(
			self.get(field) != before.get(field) for field in review_fields
		):
			frappe.throw(
				_("Status dan data review Geo Tag Request hanya dapat diubah melalui review_geo_tag."),
				frappe.PermissionError,
			)
		if before.status != "Pending":
			frappe.throw(_("Usulan yang sudah direview tidak dapat diubah."), frappe.ValidationError)
		if self.status != before.status:
			if not is_manager:
				frappe.throw(
					_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
				)
			if self.status not in ("Approved", "Rejected"):
				frappe.throw(_("Status review tidak valid."), frappe.ValidationError)
			if self.requested_by == frappe.session.user or self.reviewed_by == self.requested_by:
				frappe.throw(
					_("Pengaju tidak dapat menyetujui atau menolak usulannya sendiri."),
					frappe.PermissionError,
				)
			if self.reviewed_by and self.reviewed_by != frappe.session.user:
				frappe.throw(_("reviewed_by harus akun Anda sendiri."), frappe.PermissionError)
			self.reviewed_by = frappe.session.user
			if not self.reviewed_at:
				self.reviewed_at = now_datetime()
		elif not is_manager and self.get("review_notes") != before.get("review_notes"):
			frappe.throw(_("Hanya Sales Manager yang dapat mengisi data review."), frappe.PermissionError)

	def _compute_distance(self):
		existing = frappe.db.get_value(
			"Customer",
			self.customer,
			["custom_sfa_latitude", "custom_sfa_longitude"],
			as_dict=True,
		)
		if existing and has_coordinates(
			existing.custom_sfa_latitude, existing.custom_sfa_longitude
		):
			dist = haversine_meters(
				self.latitude, self.longitude, existing.custom_sfa_latitude, existing.custom_sfa_longitude
			)
			self.distance_from_existing_m = round(dist, 1)
		else:
			self.distance_from_existing_m = None
