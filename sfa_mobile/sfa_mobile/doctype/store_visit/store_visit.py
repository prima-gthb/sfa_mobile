import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, get_datetime, now_datetime

from sfa_mobile.utils.context import get_user_context
from sfa_mobile.utils.geo import haversine_meters

IMMUTABLE_FIELDS = (
	"uuid",
	"sales_person",
	"employee",
	"user",
	"company",
	"customer",
	"customer_name",
	"territory",
	"route_plan",
	"route_plan_stop",
	"checkin_time",
	"checkin_device_time",
	"checkin_latitude",
	"checkin_longitude",
	"checkin_accuracy",
	"checkin_distance_m",
	"checkin_photo",
	"checkin_is_mock",
	"checkin_mock_detail",
	"gps_status",
	"geo_status",
	"device_id",
	"app_version",
)


class StoreVisit(Document):
	def _server_action(self):
		return getattr(frappe.flags, "sfa_store_visit_action", None)

	def before_insert(self):
		action = self._server_action()
		if action == "fixture":
			return
		if action != "checkin":
			frappe.throw(
				_("Store Visit hanya dapat dibuat melalui server."), frappe.PermissionError
			)
		settings = frappe.get_cached_doc("SFA Settings")
		if self.status and self.status != "Checked In":
			frappe.throw(
				_("Store Visit baru tidak boleh berstatus {0}.").format(self.status),
				frappe.ValidationError,
			)
		if frappe.session.user != "Administrator":
			ctx = get_user_context(require_employee=True, require_sales_person=True)
			self.user = frappe.session.user
			self.sales_person = ctx["sales_person"]
			self.employee = ctx["employee"].name
			self.company = ctx.get("company") or self.company
		else:
			self.user = self.user or frappe.session.user
		self.status = "Checked In"
		self.checkin_time = now_datetime()
		self.checkout_time = None
		self.checkout_device_time = None
		self.checkout_latitude = None
		self.checkout_longitude = None
		self.checkout_accuracy = None
		self.checkout_distance_m = None
		self.checkout_photo = None
		self.checkout_is_mock = 0
		self.duration_minutes = None
		self.has_order = 0
		self.no_order_reason = None
		self.no_order_notes = None
		self.sales_order = None
		self.sales_invoice = None
		self._check_mock(settings)
		self._compute_checkin_geo(settings)
		if settings.require_photo and not self.checkin_photo:
			frappe.throw(_("Foto check-in wajib diisi."), frappe.ValidationError)

	def validate(self):
		settings = frappe.get_cached_doc("SFA Settings")
		action = self._server_action()
		before = self._doc_before_save
		if action == "fixture":
			self._check_mock(settings)
			self._compute_checkin_geo(settings)
			return
		if action is None:
			frappe.throw(
				_("Store Visit hanya dapat diubah melalui server."), frappe.ValidationError
			)
		if not before:
			if action != "checkin":
				frappe.throw(
					_("Store Visit hanya dapat dibuat melalui server."), frappe.PermissionError
				)
			if self.status != "Checked In":
				frappe.throw(
					_("Store Visit baru tidak boleh berstatus {0}.").format(self.status),
					frappe.ValidationError,
				)
			self._check_mock(settings)
			self._compute_checkin_geo(settings)
			if settings.require_photo and not self.checkin_photo:
				frappe.throw(_("Foto check-in wajib diisi."), frappe.ValidationError)
			return
		if action != "checkout":
			frappe.throw(
				_("Store Visit hanya dapat diubah melalui server."), frappe.ValidationError
			)
		if before.status in ("Completed", "Cancelled"):
			frappe.throw(_("Kunjungan yang sudah selesai tidak dapat diubah."), frappe.ValidationError)
		if before.status != "Checked In":
			frappe.throw(_("Kunjungan tidak dalam status Checked In."), frappe.ValidationError)
		if self.status != "Completed":
			frappe.throw(_("Status check-out harus Completed."), frappe.ValidationError)
		for field in IMMUTABLE_FIELDS:
			if self.get(field) != before.get(field):
				frappe.throw(
					_("Field {0} tidak dapat diubah setelah kunjungan dibuat.").format(field),
					frappe.ValidationError,
				)
		self.checkout_time = now_datetime()
		self._check_mock(settings)
		if self.checkout_latitude is None or self.checkout_longitude is None:
			frappe.throw(_("Koordinat check-out wajib diisi."), frappe.ValidationError)
		if settings.require_photo and not self.checkout_photo:
			frappe.throw(_("Foto check-out wajib diisi."), frappe.ValidationError)
		self._compute_checkout_geo()
		start = get_datetime(self.checkin_time)
		end = get_datetime(self.checkout_time)
		self.duration_minutes = max(0, int((end - start).total_seconds() // 60))
		self._validate_outcome(settings)

	def _validate_outcome(self, settings):
		if cint(self.has_order):
			if not self.sales_order:
				frappe.throw(
					_("Status order harus didukung Sales Order tertaut."), frappe.ValidationError
				)
			order = frappe.db.get_value(
				"Sales Order",
				self.sales_order,
				["customer", "custom_sfa_sales_person", "custom_sfa_store_visit", "docstatus"],
				as_dict=True,
			)
			if not order or cint(order.docstatus) == 2:
				frappe.throw(_("Sales Order tertaut tidak valid."), frappe.ValidationError)
			if order.customer != self.customer:
				frappe.throw(_("Sales Order tidak sesuai dengan customer kunjungan."), frappe.ValidationError)
			if order.custom_sfa_store_visit != self.name:
				frappe.throw(_("Sales Order bukan milik kunjungan ini."), frappe.ValidationError)
			if (
				order.custom_sfa_sales_person
				and order.custom_sfa_sales_person != self.sales_person
			):
				frappe.throw(_("Sales Order milik Sales Person lain."), frappe.ValidationError)
			self.no_order_reason = None
			self.no_order_notes = None
		else:
			self.sales_order = None
			if settings.require_reason_no_order and not self.no_order_reason:
				frappe.throw(_("Alasan tidak order wajib diisi."), frappe.ValidationError)
		if self.sales_invoice:
			invoice = frappe.db.get_value(
				"Sales Invoice",
				self.sales_invoice,
				["customer", "docstatus", "custom_sfa_sales_person"],
				as_dict=True,
			)
			if not invoice or cint(invoice.docstatus) == 2:
				frappe.throw(_("Sales Invoice tertaut tidak valid."), frappe.ValidationError)
			if invoice.customer != self.customer:
				frappe.throw(_("Sales Invoice tidak sesuai dengan customer kunjungan."), frappe.ValidationError)
			if (
				invoice.custom_sfa_sales_person
				and invoice.custom_sfa_sales_person != self.sales_person
			):
				frappe.throw(_("Sales Invoice milik Sales Person lain."), frappe.ValidationError)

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
