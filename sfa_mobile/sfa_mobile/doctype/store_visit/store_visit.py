import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, get_datetime, now_datetime

from sfa_mobile.utils.context import get_user_context
from sfa_mobile.utils.field_guard import (
	device_duration_minutes,
	duration_mismatch,
	get_settings,
	normalize_file_url,
	summarize_review_reasons,
	time_flags,
	validate_gps_accuracy,
	validate_mock_location,
	validate_photo,
)
from sfa_mobile.utils.geo import has_coordinates, haversine_meters, validate_coordinates
from sfa_mobile.utils.sales_team import get_sales_person_for_name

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
	"checkin_time_skew_seconds",
	"checkin_time_skew_flagged",
	"checkin_late_sync",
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
		settings = get_settings()
		action = self._server_action()
		if action == "fixture":
			if not self.checkin_time:
				self.checkin_time = now_datetime()
			self._check_mock(settings)
			self._compute_checkin_geo(settings)
			self._update_review_flags(settings)
			return
		if action != "checkin":
			frappe.throw(
				_("Store Visit hanya dapat dibuat melalui server."), frappe.PermissionError
			)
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
		from sfa_mobile.utils.visit_guard import ensure_no_active_visit

		ensure_no_active_visit(self.user)
		self.status = "Checked In"
		self.force_closed = 0
		self.force_close_reason = None
		self.force_closed_by = None
		self.force_closed_at = None
		server_time = now_datetime()
		self.checkin_time = server_time
		self.checkout_time = None
		self.checkout_device_time = None
		self.checkout_time_skew_seconds = None
		self.checkout_time_skew_flagged = 0
		self.checkout_late_sync = 0
		self.checkout_latitude = None
		self.checkout_longitude = None
		self.checkout_accuracy = None
		self.checkout_distance_m = None
		self.checkout_photo = None
		self.checkout_is_mock = 0
		self.duration_minutes = None
		self.device_duration_minutes = None
		self.has_order = 0
		self.no_order_reason = None
		self.no_order_notes = None
		self.sales_order = None
		self.sales_invoice = None
		self._apply_checkin_guards(settings, server_time)
		self._check_mock(settings)
		self._compute_checkin_geo(settings)
		self._update_review_flags(settings)

	def _apply_checkin_guards(self, settings, server_time):
		self.checkin_latitude, self.checkin_longitude = validate_coordinates(
			self.checkin_latitude, self.checkin_longitude
		)
		validate_gps_accuracy(self.checkin_accuracy, settings, "Check-in")
		validate_mock_location(self.checkin_is_mock, settings, "Check-in")
		self.checkin_photo = validate_photo(
			self.checkin_photo,
			label="Foto check-in",
			required=bool(cint(settings.require_photo)),
		)
		flags = time_flags(self.checkin_device_time, server_time, settings)
		self.checkin_device_time = flags["device_time"]
		self.checkin_time_skew_seconds = flags["skew_seconds"]
		self.checkin_time_skew_flagged = flags["time_skew_flagged"]
		self.checkin_late_sync = flags["late_sync"]

	def validate(self):
		settings = get_settings()
		action = self._server_action()
		before = self._doc_before_save
		if action == "fixture":
			self._check_mock(settings)
			self._compute_checkin_geo(settings)
			self._update_review_flags(settings)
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
			self._apply_checkin_guards(settings, self.checkin_time or now_datetime())
			self._check_mock(settings)
			self._compute_checkin_geo(settings)
			self._update_review_flags(settings)
			return
		if action not in ("checkout", "force_close"):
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
		if action == "force_close":
			self._validate_force_close(settings)
			return
		server_time = now_datetime()
		self.checkout_time = server_time
		self._check_mock(settings)
		if self.checkout_latitude is None or self.checkout_longitude is None:
			frappe.throw(_("Koordinat check-out wajib diisi."), frappe.ValidationError)
		self.checkout_latitude, self.checkout_longitude = validate_coordinates(
			self.checkout_latitude, self.checkout_longitude
		)
		validate_gps_accuracy(self.checkout_accuracy, settings, "Check-out")
		self.checkout_photo = validate_photo(
			self.checkout_photo,
			label="Foto check-out",
			required=bool(cint(settings.require_photo)),
			ignore_doctype="Store Visit",
			ignore_name=self.name,
		)
		if (
			self.checkout_photo
			and self.checkin_photo
			and normalize_file_url(self.checkout_photo)
			== normalize_file_url(self.checkin_photo)
		):
			frappe.throw(
				_("Foto check-out harus berbeda dengan foto check-in."), frappe.ValidationError
			)
		flags = time_flags(self.checkout_device_time, server_time, settings)
		self.checkout_device_time = flags["device_time"]
		self.checkout_time_skew_seconds = flags["skew_seconds"]
		self.checkout_time_skew_flagged = flags["time_skew_flagged"]
		self.checkout_late_sync = flags["late_sync"]
		self._compute_checkout_geo()
		start = get_datetime(self.checkin_time)
		end = get_datetime(self.checkout_time)
		self.duration_minutes = max(0, int((end - start).total_seconds() // 60))
		self.device_duration_minutes = device_duration_minutes(
			self.checkin_device_time, self.checkout_device_time
		)
		self._update_review_flags(settings)
		self._validate_outcome(settings)

	def _validate_force_close(self, settings):
		user = frappe.session.user
		roles = set(frappe.get_roles(user))
		if user != "Administrator" and not roles & {"Sales Manager", "System Manager"}:
			frappe.throw(
				_("Hanya Sales Manager yang dapat menutup kunjungan yang lupa check-out."),
				frappe.PermissionError,
			)
		reason = str(self.force_close_reason or "").strip()
		if not reason:
			frappe.throw(_("Alasan penutupan kunjungan wajib diisi."), frappe.ValidationError)
		if len(reason) > 500:
			frappe.throw(_("Alasan penutupan maksimal 500 karakter."), frappe.ValidationError)
		server_time = now_datetime()
		self.force_close_reason = reason
		self.force_closed = 1
		self.force_closed_by = user
		self.force_closed_at = server_time
		self.checkout_time = server_time
		self.checkout_device_time = None
		self.checkout_time_skew_seconds = None
		self.checkout_time_skew_flagged = 0
		self.checkout_late_sync = 0
		self.checkout_latitude = None
		self.checkout_longitude = None
		self.checkout_accuracy = None
		self.checkout_distance_m = None
		self.checkout_photo = None
		self.checkout_is_mock = 0
		start = get_datetime(self.checkin_time) if self.checkin_time else server_time
		self.duration_minutes = max(0, int((server_time - start).total_seconds() // 60))
		self.device_duration_minutes = None
		self._update_review_flags(settings)

	def _update_review_flags(self, settings):
		reasons = []
		if cint(self.get("force_closed")):
			reasons.append("force_closed")
		if cint(self.checkin_is_mock) or cint(self.checkout_is_mock):
			reasons.append("mock_location")
		if self.geo_status == "Outside Radius":
			reasons.append("outside_radius")
		elif self.geo_status == "Unknown":
			reasons.append("no_coordinates")
		if self.checkout_distance_m is not None and flt(self.checkout_distance_m) > flt(
			settings.max_checkin_distance_meters
		):
			reasons.append("checkout_outside_radius")
		if duration_mismatch(self.duration_minutes, self.device_duration_minutes, settings):
			reasons.append("duration_mismatch")
		gps_status = (self.gps_status or "").strip()
		if gps_status and gps_status.lower() not in ("on", "ok"):
			reasons.append("gps_off")
		if not self.checkin_device_time:
			reasons.append("checkin_device_time_missing")
		else:
			if cint(self.checkin_time_skew_flagged):
				reasons.append("checkin_time_skew")
			if cint(self.checkin_late_sync):
				reasons.append("checkin_late_sync")
		if self.checkout_time or self.status == "Completed":
			if not self.checkout_device_time:
				reasons.append("checkout_device_time_missing")
			else:
				if cint(self.checkout_time_skew_flagged):
					reasons.append("checkout_time_skew")
				if cint(self.checkout_late_sync):
					reasons.append("checkout_late_sync")
		self.review_reasons = summarize_review_reasons(reasons)
		self.review_required = 1 if reasons else 0

	def _validate_outcome(self, settings):
		if cint(self.has_order):
			if not self.sales_order:
				frappe.throw(
					_("Status order harus didukung Sales Order tertaut."), frappe.ValidationError
				)
			order = frappe.db.get_value(
				"Sales Order",
				self.sales_order,
				["customer", "custom_sfa_store_visit", "docstatus"],
				as_dict=True,
			)
			if not order or cint(order.docstatus) == 2:
				frappe.throw(_("Sales Order tertaut tidak valid."), frappe.ValidationError)
			if order.customer != self.customer:
				frappe.throw(_("Sales Order tidak sesuai dengan customer kunjungan."), frappe.ValidationError)
			if order.custom_sfa_store_visit != self.name:
				frappe.throw(_("Sales Order bukan milik kunjungan ini."), frappe.ValidationError)
			order_sales_person = get_sales_person_for_name("Sales Order", self.sales_order)
			if order_sales_person and order_sales_person != self.sales_person:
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
				["customer", "docstatus"],
				as_dict=True,
			)
			if not invoice or cint(invoice.docstatus) == 2:
				frappe.throw(_("Sales Invoice tertaut tidak valid."), frappe.ValidationError)
			if invoice.customer != self.customer:
				frappe.throw(_("Sales Invoice tidak sesuai dengan customer kunjungan."), frappe.ValidationError)
			invoice_sales_person = get_sales_person_for_name("Sales Invoice", self.sales_invoice)
			if invoice_sales_person and invoice_sales_person != self.sales_person:
				frappe.throw(_("Sales Invoice milik Sales Person lain."), frappe.ValidationError)

	def _check_mock(self, settings):
		if cint(self.checkin_is_mock) or cint(self.checkout_is_mock):
			validate_mock_location(1, settings, "Proses")

	def _customer_coords(self):
		row = frappe.db.get_value(
			"Customer",
			self.customer,
			["custom_sfa_latitude", "custom_sfa_longitude"],
			as_dict=True,
		)
		if not row or not has_coordinates(
			row.custom_sfa_latitude, row.custom_sfa_longitude
		):
			return None
		return row.custom_sfa_latitude, row.custom_sfa_longitude

	def _compute_checkin_geo(self, settings):
		if self.checkin_latitude is None or self.checkin_longitude is None:
			self.checkin_distance_m = None
			self.geo_status = "Unknown"
			return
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
		if self.checkout_latitude is None or self.checkout_longitude is None:
			self.checkout_distance_m = None
			return
		coords = self._customer_coords()
		dist = None
		if coords:
			dist = haversine_meters(
				self.checkout_latitude, self.checkout_longitude, coords[0], coords[1]
			)
		self.checkout_distance_m = round(dist, 1) if dist is not None else None
