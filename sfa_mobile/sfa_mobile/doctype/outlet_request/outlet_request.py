import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from sfa_mobile.utils.field_guard import (
	ensure_no_outlet_duplicate,
	get_settings,
	summarize_review_reasons,
	time_flags,
	validate_gps_accuracy,
	validate_mock_location,
	validate_photo,
)
from sfa_mobile.utils.geo import validate_coordinates

MANAGER_ROLES = {"Sales Manager", "System Manager"}
SERVER_LOCKED_FIELDS = (
	"uuid",
	"sales_person",
	"territory",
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
EVIDENCE_FIELDS = (
	"prospect_name",
	"phone",
	"latitude",
	"longitude",
	"accuracy",
	"photo",
	"photo_inside",
)


class OutletRequest(Document):
	def _server_action(self):
		return getattr(frappe.flags, "sfa_outlet_request_action", None)

	def before_insert(self):
		settings = get_settings()
		user = frappe.session.user
		if not self.requested_by:
			self.requested_by = user
		if self.status and self.status != "Pending":
			frappe.throw(_("Status awal permintaan outlet harus Pending."), frappe.ValidationError)
		self.status = "Pending"
		lat, lng = validate_coordinates(self.latitude, self.longitude)
		if not (set(frappe.get_roles(user)) & MANAGER_ROLES) and self.requested_by != user:
			frappe.throw(_("requested_by harus akun Anda sendiri."), frappe.PermissionError)

		validate_gps_accuracy(self.accuracy, settings, "pengajuan outlet baru")
		validate_mock_location(self.is_mock_location, settings, "Pengajuan outlet baru")
		self.photo = validate_photo(
			self.photo,
			user=user,
			label="Foto outlet",
			required=True,
		)
		if self.photo_inside:
			self.photo_inside = validate_photo(
				self.photo_inside,
				user=user,
				label="Foto bagian dalam",
			)
			if self.photo_inside == self.photo:
				frappe.throw(
					_("Foto bagian dalam tidak boleh sama dengan foto outlet."),
					frappe.ValidationError,
				)
		ensure_no_outlet_duplicate(self.prospect_name, self.phone, lat, lng)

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

	def validate(self):
		validate_coordinates(self.latitude, self.longitude)
		roles = set(frappe.get_roles())
		is_manager = bool(roles & MANAGER_ROLES)
		before = self._doc_before_save
		if not before:
			return
		if not is_manager and self.owner != frappe.session.user:
			frappe.throw(_("Anda hanya dapat mengubah permintaan milik sendiri."), frappe.PermissionError)
		for field in SERVER_LOCKED_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(_("Field {0} tidak dapat diubah.").format(field), frappe.ValidationError)
		changed_evidence = [
			field
			for field in EVIDENCE_FIELDS
			if self.get(field) != before.get(field)
		]
		if changed_evidence and not is_manager:
			frappe.throw(
				_(
					"Data bukti pengajuan outlet (nama, telepon, koordinat, akurasi, foto) "
					"tidak dapat diubah setelah dibuat. Buat pengajuan baru untuk koreksi."
				),
				frappe.ValidationError,
			)
		if changed_evidence and is_manager:
			self._revalidate_evidence(changed_evidence)
			self._append_evidence_history(before, changed_evidence)
			self.flags.sfa_evidence_changed = True
		action = self._server_action()
		if action == "review" and not is_manager:
			frappe.throw(
				_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
			)
		review_fields = (
			"status",
			"reviewed_by",
			"reviewed_at",
			"review_notes",
			"customer",
			"address",
			"contact",
		)
		if action != "review" and any(
			self.get(field) != before.get(field) for field in review_fields
		):
			frappe.throw(
				_("Status dan data review Outlet Request hanya dapat diubah melalui review_request."),
				frappe.PermissionError,
			)
		if before.status != "Pending":
			frappe.throw(_("Permintaan yang sudah direview tidak dapat diubah."), frappe.ValidationError)
		if self.status != before.status:
			if not is_manager:
				frappe.throw(
					_("Hanya Sales Manager yang dapat menyetujui atau menolak."), frappe.PermissionError
				)
			if self.status not in ("Approved", "Rejected"):
				frappe.throw(_("Status review tidak valid."), frappe.ValidationError)
			if self.requested_by == frappe.session.user or self.reviewed_by == self.requested_by:
				frappe.throw(
					_("Pengaju tidak dapat menyetujui atau menolak permintaannya sendiri."),
					frappe.PermissionError,
				)
			if self.reviewed_by and self.reviewed_by != frappe.session.user:
				frappe.throw(_("reviewed_by harus akun Anda sendiri."), frappe.PermissionError)
			self.reviewed_by = frappe.session.user
			if not self.reviewed_at:
				self.reviewed_at = now_datetime()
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

	def _revalidate_evidence(self, changed_fields):
		settings = get_settings()
		validate_coordinates(self.latitude, self.longitude)
		validate_gps_accuracy(self.accuracy, settings, "koreksi pengajuan outlet baru")
		validate_mock_location(
			self.is_mock_location, settings, "Koreksi pengajuan outlet baru"
		)
		if "photo" in changed_fields:
			self.photo = validate_photo(
				self.photo,
				user=frappe.session.user,
				label="Foto outlet",
				required=True,
				ignore_doctype=self.doctype,
				ignore_name=self.name,
			)
		if "photo_inside" in changed_fields:
			self.photo_inside = validate_photo(
				self.photo_inside,
				user=frappe.session.user,
				label="Foto bagian dalam",
				ignore_doctype=self.doctype,
				ignore_name=self.name,
			)
			if self.photo_inside and self.photo_inside == self.photo:
				frappe.throw(
					_("Foto bagian dalam tidak boleh sama dengan foto outlet."),
					frappe.ValidationError,
				)
		if any(
			field in changed_fields
			for field in ("prospect_name", "phone", "latitude", "longitude")
		):
			ensure_no_outlet_duplicate(
				self.prospect_name,
				self.phone,
				self.latitude,
				self.longitude,
				exclude_request=self.name,
			)

	def _append_evidence_history(self, before, changed_fields):
		history = []
		if before and before.get("evidence_change_log"):
			try:
				decoded = json.loads(before.evidence_change_log)
				if isinstance(decoded, list):
					history = decoded
			except (TypeError, ValueError):
				history = []
		changed_at = now_datetime().isoformat()
		for field in changed_fields:
			history.append(
				{
					"field": field,
					"old": before.get(field) if before else None,
					"new": self.get(field),
					"changed_by": frappe.session.user,
					"changed_at": changed_at,
				}
			)
		self.evidence_change_log = json.dumps(history, ensure_ascii=False, default=str)

	def on_update(self):
		if not self.flags.get("sfa_evidence_changed"):
			return
		before = self._doc_before_save
		if before:
			version = frappe.new_doc("Version")
			if version.update_version_info(before, self):
				version.insert(ignore_permissions=True)
		self.flags.ignore_version = True
