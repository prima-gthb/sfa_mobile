import difflib
import re
from urllib.parse import urlparse

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime

from sfa_mobile.utils.geo import haversine_meters

PHOTO_USAGE_FIELDS = {
	"Outlet Request": ("photo", "photo_inside"),
	"Geo Tag Request": ("photo",),
	"Store Visit": ("checkin_photo", "checkout_photo"),
	"Employee Checkin": ("custom_sfa_photo",),
	"Payment Entry": ("custom_sfa_transfer_proof",),
}
CUSTOMER_PHOTO_FIELDS = ("image", "custom_sfa_photo_inside")

DEFAULT_TIME_SKEW_MINUTES = 10
DEFAULT_LATE_SYNC_MINUTES = 30
DEFAULT_DURATION_MISMATCH_MINUTES = 15
DEFAULT_DUPLICATE_RADIUS_METERS = 50
DEFAULT_NAME_SIMILARITY_PERCENT = 85


def get_settings():
	return frappe.get_cached_doc("SFA Settings")


def validate_gps_accuracy(accuracy, settings=None, action_label="Aktivitas"):
	settings = settings or get_settings()
	limit = flt(settings.min_gps_accuracy_meters)
	if limit <= 0:
		return None
	if accuracy in (None, ""):
		frappe.throw(
			_("Akurasi GPS wajib diisi untuk {0}.").format(action_label), frappe.ValidationError
		)
	value = flt(accuracy)
	if value <= 0:
		frappe.throw(_("Akurasi GPS tidak valid."), frappe.ValidationError)
	if value > limit:
		frappe.throw(
			_("Akurasi GPS {0} m melebihi batas minimum {1} m.").format(
				round(value, 1), round(limit, 1)
			),
			frappe.ValidationError,
		)
	return value


def validate_mock_location(is_mock, settings=None, action_label="Aktivitas"):
	settings = settings or get_settings()
	if cint(is_mock) and settings.mock_location_action == "Block":
		frappe.throw(
			_("Mock location terdeteksi. {0} ditolak.").format(action_label), frappe.ValidationError
		)


def time_flags(device_time, server_time, settings=None):
	from sfa_mobile.utils.dates import parse_client_datetime

	settings = settings or get_settings()
	device_dt = parse_client_datetime(device_time) if device_time else None
	if not device_dt:
		return {
			"device_time": None,
			"skew_seconds": None,
			"time_skew_flagged": 0,
			"late_sync": 0,
			"device_time_missing": 1,
		}
	skew_seconds = int(round((server_time - device_dt).total_seconds()))
	skew_minutes = flt(settings.device_time_skew_minutes) or DEFAULT_TIME_SKEW_MINUTES
	late_minutes = flt(settings.late_sync_minutes) or DEFAULT_LATE_SYNC_MINUTES
	return {
		"device_time": device_dt,
		"skew_seconds": skew_seconds,
		"time_skew_flagged": 1 if abs(skew_seconds) > int(skew_minutes * 60) else 0,
		"late_sync": 1 if skew_seconds > int(late_minutes * 60) else 0,
		"device_time_missing": 0,
	}


def device_duration_minutes(checkin_device_time, checkout_device_time):
	if not checkin_device_time or not checkout_device_time:
		return None
	start = get_datetime(checkin_device_time)
	end = get_datetime(checkout_device_time)
	if not start or not end:
		return None
	return max(0, int((end - start).total_seconds() // 60))


def duration_mismatch(server_minutes, device_minutes, settings=None):
	if server_minutes is None or device_minutes is None:
		return False
	settings = settings or get_settings()
	limit = int(
		flt(settings.get("visit_duration_mismatch_minutes"))
		or DEFAULT_DURATION_MISMATCH_MINUTES
	)
	return abs(int(server_minutes) - int(device_minutes)) > limit


def summarize_review_reasons(reasons):
	unique = []
	for reason in reasons:
		if reason and reason not in unique:
			unique.append(reason)
	return ", ".join(unique)


def normalize_file_url(file_url):
	value = (file_url or "").strip()
	if not value:
		return ""
	if value.startswith("http://") or value.startswith("https://"):
		return urlparse(value).path or ""
	return value


def _photo_file_row(normalized):
	return frappe.db.get_value(
		"File",
		{"file_url": normalized},
		["name", "is_private", "owner", "attached_to_doctype", "attached_to_name"],
		as_dict=True,
	)


def photo_in_use(normalized, ignore_doctype=None, ignore_name=None):
	for doctype, fields in PHOTO_USAGE_FIELDS.items():
		for field in fields:
			filters = {field: normalized}
			if doctype == ignore_doctype and ignore_name:
				filters["name"] = ["!=", ignore_name]
			if frappe.db.exists(doctype, filters):
				return True
	if ignore_doctype != "Customer":
		for field in CUSTOMER_PHOTO_FIELDS:
			if frappe.db.exists("Customer", {field: normalized}):
				return True
	return False


def validate_photo(
	file_url,
	*,
	user=None,
	label="Foto",
	required=False,
	ignore_doctype=None,
	ignore_name=None,
):
	if not file_url:
		if required:
			frappe.throw(_("{0} wajib diisi.").format(label), frappe.ValidationError)
		return None
	normalized = normalize_file_url(file_url)
	if not normalized.startswith("/private/files/"):
		frappe.throw(_("{0} harus berupa File privat.").format(label), frappe.ValidationError)
	row = _photo_file_row(normalized)
	if not row:
		frappe.throw(
			_("{0} tidak ditemukan sebagai File di server.").format(label), frappe.ValidationError
		)
	if not cint(row.is_private):
		frappe.throw(_("{0} harus berupa File privat.").format(label), frappe.ValidationError)
	owner = user or frappe.session.user
	if row.owner != owner:
		frappe.throw(_("{0} harus merupakan File milik Anda.").format(label), frappe.PermissionError)
	if row.attached_to_doctype or row.attached_to_name:
		frappe.throw(
			_("{0} harus File baru yang belum dilampirkan ke dokumen lain.").format(label),
			frappe.ValidationError,
		)
	if photo_in_use(normalized, ignore_doctype=ignore_doctype, ignore_name=ignore_name):
		frappe.throw(
			_("{0} sudah dipakai dan tidak boleh dipakai ulang.").format(label),
			frappe.ValidationError,
		)
	return normalized


def normalize_phone(value):
	digits = re.sub(r"\D", "", value or "")
	if digits.startswith("62"):
		digits = "0" + digits[2:]
	return digits


def normalize_name(value):
	return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def name_similarity(left, right):
	left_norm = normalize_name(left)
	right_norm = normalize_name(right)
	if not left_norm or not right_norm:
		return 0.0
	if left_norm == right_norm:
		return 1.0
	if (
		len(left_norm) >= 4
		and len(right_norm) >= 4
		and (left_norm in right_norm or right_norm in left_norm)
	):
		return 0.95
	return difflib.SequenceMatcher(None, left_norm, right_norm).ratio()


def _duplicate_reasons(prospect_name, phone_norm, latitude, longitude, name, phone, lat, lng, settings):
	threshold = (
		flt(settings.outlet_name_similarity_percent) or DEFAULT_NAME_SIMILARITY_PERCENT
	) / 100.0
	radius_m = flt(settings.outlet_duplicate_radius_meters) or DEFAULT_DUPLICATE_RADIUS_METERS
	reasons = []
	if phone_norm and len(phone_norm) >= 6 and normalize_phone(phone) == phone_norm:
		reasons.append("nomor HP sama")
	if name_similarity(prospect_name, name) >= threshold:
		reasons.append("nama mirip")
	if lat is not None and lng is not None:
		distance = haversine_meters(latitude, longitude, lat, lng)
		if distance is not None and distance <= radius_m:
			reasons.append("radius koordinat {0} m".format(round(distance, 1)))
	return reasons


def find_outlet_duplicates(prospect_name, phone, latitude, longitude, exclude_request=None):
	settings = get_settings()
	phone_norm = normalize_phone(phone)
	matches = []

	customers = frappe.get_all(
		"Customer",
		fields=[
			"name",
			"customer_name",
			"mobile_no",
			"custom_sfa_latitude",
			"custom_sfa_longitude",
		],
		limit_page_length=0,
	)
	for row in customers:
		reasons = _duplicate_reasons(
			prospect_name,
			phone_norm,
			latitude,
			longitude,
			row.customer_name,
			row.mobile_no,
			row.custom_sfa_latitude,
			row.custom_sfa_longitude,
			settings,
		)
		if reasons:
			matches.append(
				{
					"source": "Customer",
					"name": row.name,
					"label": row.customer_name or row.name,
					"reasons": reasons,
				}
			)

	request_filters = {"status": "Pending"}
	if exclude_request:
		request_filters["name"] = ["!=", exclude_request]
	requests = frappe.get_all(
		"Outlet Request",
		filters=request_filters,
		fields=["name", "prospect_name", "phone", "latitude", "longitude"],
		limit_page_length=0,
	)
	for row in requests:
		reasons = _duplicate_reasons(
			prospect_name,
			phone_norm,
			latitude,
			longitude,
			row.prospect_name,
			row.phone,
			row.latitude,
			row.longitude,
			settings,
		)
		if reasons:
			matches.append(
				{
					"source": "Outlet Request",
					"name": row.name,
					"label": row.prospect_name or row.name,
					"reasons": reasons,
				}
			)
	return matches


def ensure_no_outlet_duplicate(
	prospect_name, phone, latitude, longitude, exclude_request=None
):
	matches = find_outlet_duplicates(
		prospect_name, phone, latitude, longitude, exclude_request=exclude_request
	)
	if not matches:
		return
	details = "; ".join(
		"{0} {1} ({2}): {3}".format(
			match["source"], match["name"], match["label"], ", ".join(match["reasons"])
		)
		for match in matches[:3]
	)
	frappe.throw(
		_("Outlet duplikat terdeteksi: {0}").format(details), frappe.ValidationError
	)
