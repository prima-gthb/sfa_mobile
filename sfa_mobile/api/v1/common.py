import json

import frappe
from frappe.utils import cint

from sfa_mobile.utils.context import get_user_context, require_roles  # noqa: F401

SAFE_SETTINGS_FIELDS = (
	"enabled",
	"default_company",
	"currency",
	"map_provider",
	"osm_tile_url",
	"osm_tile_attribution",
	"osm_min_zoom",
	"osm_max_zoom",
	"google_mobile_api_key",
	"geocoding_provider",
	"places_provider",
	"route_optimization_provider",
	"max_checkin_distance_meters",
	"min_gps_accuracy_meters",
	"mock_location_action",
	"require_photo",
	"require_reason_no_order",
	"allow_checkin_outside_radius",
	"outlet_duplicate_radius_meters",
	"outlet_name_similarity_percent",
	"device_time_skew_minutes",
	"late_sync_minutes",
	"location_tracking_enabled",
	"location_update_interval_seconds",
	"location_distance_filter_meters",
	"location_batch_size",
	"location_retention_days",
	"require_location_consent",
	"attendance_radius_action",
	"attendance_default_shift_location",
	"credit_limit_action",
	"overdue_invoice_action",
	"canvass_cash_exempt_from_credit",
	"split_invoice_window_hours",
	"split_invoice_threshold_amount",
	"stock_count_interval_days",
	"stock_warning",
	"sync_page_size",
	"max_sync_retries",
	"offline_stock_max_age_hours",
	"min_app_version",
	"visit_no_order_reasons",
)

SFA_ROLES = ("Sales User", "Canvasser", "Sales Manager", "Accounts User", "Stock User")


def parse_json(value, default=None):
	if value is None:
		return default
	if isinstance(value, (list, dict)):
		return value
	try:
		return json.loads(value)
	except (TypeError, ValueError):
		frappe.throw("Format JSON tidak valid.", frappe.ValidationError)


def as_bool(value):
	if isinstance(value, bool):
		return value
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(cint(value))


def safe_settings():
	settings = frappe.get_cached_doc("SFA Settings")
	data = {field: settings.get(field) for field in SAFE_SETTINGS_FIELDS}
	if data.get("map_provider") != "Google":
		data["google_mobile_api_key"] = None
	return data


def server_time():
	return frappe.utils.now_datetime()


def doc_dict(doc, fields=None):
	if fields:
		return {field: doc.get(field) for field in fields}
	return doc.as_dict()
