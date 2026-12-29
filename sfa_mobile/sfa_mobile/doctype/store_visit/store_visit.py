import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, get_datetime, now_datetime

from sfa_mobile.utils.geo import haversine_meters

IMMUTABLE_FIELDS = (
	"uuid",
	"sales_person",
	"employee",
	"user",
	"customer",
	"company",
	"checkin_time",
	"checkin_latitude",
	"checkin_longitude",
)


class StoreVisit(Document):
	def before_insert(self):
		settings = frappe.get_cached_doc("SFA Settings")
		self.status = self.status or "Checked In"
		self.checkin_time = self.checkin_time or now_datetime()
		if not self.user:
			self.user = frappe.session.user
		self._check_mock(settings)
		self._compute_checkin_geo(settings)
		if settings.require_photo and not self.checkin_photo:
			frappe.throw(_("Foto check-in wajib diisi."), frappe.ValidationError)

	def validate(self):
		settings = frappe.get_cached_doc("SFA Settings")
		self._check_mock(settings)
		self._compute_checkin_geo(settings)
		before = self._doc_before_save
		if not before:
			return
		if before.status in ("Completed", "Cancelled"):
			frappe.throw(_("Kunjungan yang sudah selesai tidak dapat diubah."), frappe.ValidationError)
		for field in IMMUTABLE_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(
					_("Field {0} tidak dapat diubah setelah kunjungan dibuat.").format(field),
					frappe.ValidationError,
				)
		if self.status == "Completed":
			self.checkout_time = self.checkout_time or now_datetime()
			if self.checkout_latitude is None or self.checkout_longitude is None:
				frappe.throw(_("Koordinat check-out wajib diisi."), frappe.ValidationError)
			if settings.require_photo and not self.checkout_photo:
				frappe.throw(_("Foto check-out wajib diisi."), frappe.ValidationError)
			self._compute_checkout_geo()
			start = get_datetime(self.checkin_time)
			end = get_datetime(self.checkout_time)
			self.duration_minutes = max(0, int((end - start).total_seconds() // 60))
			if not self.has_order and settings.require_reason_no_order and not self.no_order_reason:
				frappe.throw(_("Alasan tidak order wajib diisi."), frappe.ValidationError)
		elif self.status == "Cancelled":
			self.checkout_time = self.checkout_time or now_datetime()
		else:
			frappe.throw(_("Status kunjungan tidak valid."), frappe.ValidationError)

	def _check_mock(self, settings):
		if (self.checkin_is_mock or self.checkout_is_mock) and settings.mock_location_action == "Block":
			frappe.throw(_("Mock location terdeteksi. Proses ditolak."), frappe.ValidationError)

	def _customer_coords(self):
		row = frappe.db.get_value(
			"Customer",
			self.customer,
			["custom_sfa_latitude", "custom_sfa_longitude"],
			as_dict=True,
		)
		if not row or row.custom_sfa_latitude is None or row.custom_sfa_longitude is None:
			return None
		return row.custom_sfa_latitude, row.custom_sfa_longitude

	def _compute_checkin_geo(self, settings):
		coords = self._customer_coords()
		dist = None
		if coords:
			dist = haversine_meters(
				self.checkin_latitude, self.checkin_longitude, coords[0], coords[1]
			)
		self.checkin_distance_m = round(dist, 1) if dist is not None else None
		if dist is None:
			self.geo_status = "Unknown"
		elif dist <= flt(settings.max_checkin_distance_meters):
			self.geo_status = "Within Radius"
		else:
			self.geo_status = "Outside Radius"
			if not settings.allow_checkin_outside_radius:
				frappe.throw(
					_("Check-in di luar radius outlet yang diizinkan."), frappe.ValidationError
				)

	def _compute_checkout_geo(self):
		coords = self._customer_coords()
		dist = None
		if coords:
			dist = haversine_meters(
				self.checkout_latitude, self.checkout_longitude, coords[0], coords[1]
			)
		self.checkout_distance_m = round(dist, 1) if dist is not None else None
