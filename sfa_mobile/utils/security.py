import re

import frappe
from frappe import _
from frappe.utils import now_datetime

from sfa_mobile.utils.context import SFA_ALL_ROLES

SFA_MOBILE_CLIENT = "sfa-mobile"

MOBILE_DESK_ONLY_PATHS = (
	"sfa_mobile.api.v1.supervision.",
	"sfa_mobile.api.v1.outlet.review_request",
	"sfa_mobile.api.v1.outlet.review_geo_tag",
	"sfa_mobile.api.v1.outlet.geo_tag_coordinate_mismatches",
	"sfa_mobile.api.v1.billing.submit_payment",
	"sfa_mobile.api.v1.canvass.session_reconcile",
	"sfa_mobile.api.v1.canvass.session_reconcile_preview",
	"sfa_mobile.api.v1.order.submit",
	"sfa_mobile.api.v1.order.close",
	"sfa_mobile.api.v1.stock_count.",
	"sfa_mobile.api.v1.offboarding.",
	"sfa_mobile.api.v1.monitoring.",
)

_MOBILE_DESK_ONLY_MESSAGE = "Aksi persetujuan, supervisi, atau rekonsiliasi hanya dapat dilakukan di Desk Frappe."
_MOBILE_GENERIC_PATH_MESSAGE = (
	"Endpoint REST umum hanya dapat digunakan di Desk Frappe. Gunakan API SFA Mobile."
)
_READ_ONLY_METHODS = {"GET", "HEAD", "OPTIONS", "QUERY"}
_ALLOWED_FRAPPE_METHOD_PREFIXES = (
	"frappe.integrations.oauth2.",
	"frappe.ping",
)
_RESOURCE_PATH_RE = re.compile(r"^/api/(?:v[12]/)?(?:resource|document)/")
_FRAPPE_METHOD_PATH_RE = re.compile(r"^/api/(?:v[12]/)?method/(frappe\..+)$")
_DOC_METHOD_SEGMENT_RE = re.compile(r"/(?:method|copy)(?:/|$)")


def parse_version(value):
	if not value:
		return None
	parts = re.findall(r"\d+", str(value).split("-")[0].split("+")[0])
	if not parts:
		return None
	return tuple(int(part) for part in parts[:4])


def is_version_older(current, minimum):
	current_parts = parse_version(current)
	if current_parts is None:
		return True
	minimum_parts = parse_version(minimum)
	if minimum_parts is None:
		return False
	length = max(len(current_parts), len(minimum_parts))
	current_padded = current_parts + (0,) * (length - len(current_parts))
	minimum_padded = minimum_parts + (0,) * (length - len(minimum_parts))
	return current_padded < minimum_padded


def _request():
	return getattr(frappe.local, "request", None)


def _request_path():
	request = _request()
	if request is None:
		return ""
	return getattr(request, "path", "") or ""


def _request_header(name, default=""):
	request = _request()
	if request is None:
		return default
	headers = getattr(request, "headers", None)
	if headers is not None:
		return headers.get(name, default) or default
	return frappe.get_request_header(name, default) or default


def get_bearer_token():
	header = _request_header("Authorization", "")
	parts = header.split(" ", 1)
	if len(parts) != 2 or parts[0].lower() != "bearer":
		return None
	return parts[1].strip() or None


def get_bearer_token_info():
	token = get_bearer_token()
	if not token:
		return None
	return frappe.db.get_value(
		"OAuth Bearer Token",
		{"access_token": token},
		["name", "user", "client", "status"],
		as_dict=True,
	)


def is_mobile_request():
	info = get_bearer_token_info()
	return bool(info and info.client == SFA_MOBILE_CLIENT)


def is_mobile_desk_only_path(path=None):
	path = path if path is not None else _request_path()
	if not path:
		return False
	for forbidden in MOBILE_DESK_ONLY_PATHS:
		if forbidden in path:
			return True
	return False


def _request_method():
	request = _request()
	if request is None:
		return ""
	return (getattr(request, "method", "") or "").upper()


def is_mobile_generic_rest_path(path=None, method=None):
	"""Cegah token mobile memakai REST umum untuk melewati API terkontrol."""
	path = path if path is not None else _request_path()
	if not path:
		return False
	method = (method or _request_method()).upper()
	normalized = path.split("?", 1)[0].rstrip("/")
	if _RESOURCE_PATH_RE.match(normalized):
		if method not in _READ_ONLY_METHODS:
			return True
		return bool(_DOC_METHOD_SEGMENT_RE.search(normalized))
	method_match = _FRAPPE_METHOD_PATH_RE.match(normalized)
	if method_match:
		method_name = method_match.group(1)
		return not method_name.startswith(_ALLOWED_FRAPPE_METHOD_PREFIXES)
	if re.match(r"^/api/(?:v[12]/)?method/run_doc_method$", normalized):
		return True
	return normalized == "/api/v2/mcp"


def revoke_mobile_tokens(user):
	if not user:
		return 0
	names = frappe.get_all(
		"OAuth Bearer Token",
		filters={"user": user, "status": "Active", "client": SFA_MOBILE_CLIENT},
		pluck="name",
	)
	for name in names:
		frappe.db.set_value(
			"OAuth Bearer Token", name, "status", "Revoked", update_modified=False
		)
	return len(names)


def _create_binding(user, device_id, status, app_version=None, platform=None, user_agent=None):
	doc = frappe.get_doc(
		{
			"doctype": "SFA Device",
			"user": user,
			"device_id": device_id,
			"status": status,
			"platform": platform,
			"app_version": app_version,
			"user_agent": user_agent,
		}
	)
	doc.flags.sfa_auto_bind = True
	doc.insert(ignore_permissions=True)
	return doc


def ensure_device_binding(
	user,
	device_id,
	app_version=None,
	platform=None,
	user_agent=None,
):
	device_id = (device_id or "").strip()
	if not device_id:
		frappe.throw(
			_("Header X-SFA-Device-Id wajib dikirim oleh aplikasi SFA Mobile."),
			frappe.PermissionError,
		)
	if len(device_id) > 140:
		frappe.throw(_("Device ID tidak valid."), frappe.PermissionError)

	binding = frappe.db.get_value(
		"SFA Device",
		{"user": user, "device_id": device_id},
		["name", "status"],
		as_dict=True,
	)
	now = now_datetime()
	if binding:
		if binding.status == "Active":
			updates = {"last_seen_at": now}
			if app_version:
				updates["app_version"] = app_version
			if platform:
				updates["platform"] = platform
			frappe.db.set_value(
				"SFA Device", binding.name, updates, update_modified=False
			)
			return binding.name
		if binding.status == "Pending":
			frappe.throw(
				_("Perangkat ini masih menunggu persetujuan admin di Desk Frappe."),
				frappe.PermissionError,
			)
		frappe.throw(
			_("Perangkat ini telah dicabut aksesnya. Hubungi admin untuk penggantian perangkat."),
			frappe.PermissionError,
		)

	existing = frappe.get_all(
		"SFA Device", filters={"user": user}, fields=["name", "status"], limit=1
	)
	if not existing:
		return _create_binding(
			user,
			device_id,
			"Active",
			app_version=app_version,
			platform=platform,
			user_agent=user_agent,
		).name

	_create_binding(
		user,
		device_id,
		"Pending",
		app_version=app_version,
		platform=platform,
		user_agent=user_agent,
	)
	# Error HTTP akan me-rollback transaksi; simpan pengajuan perangkat baru lebih dulu.
	if not frappe.flags.in_test:
		frappe.db.commit()
	frappe.throw(
		_(
			"Perangkat baru terdeteksi dan menunggu persetujuan admin di Desk Frappe. "
			"Hubungi admin untuk memindahkan perangkat Anda."
		),
		frappe.PermissionError,
	)


def validate_sfa_mobile_request():
	"""Auth hook: validasi versi minimum, device binding, dan endpoint khusus Desk."""
	if _request() is None or not _request_path().startswith("/api/"):
		return
	info = get_bearer_token_info()
	if not info:
		return
	user = info.user or frappe.session.user
	if not user or user in ("Guest", "Administrator"):
		return
	if info.client != SFA_MOBILE_CLIENT:
		return
	roles = set(frappe.get_roles(user))
	if not roles & set(SFA_ALL_ROLES):
		return

	if is_mobile_desk_only_path():
		frappe.throw(_(_MOBILE_DESK_ONLY_MESSAGE), frappe.PermissionError)
	if is_mobile_generic_rest_path():
		frappe.throw(_(_MOBILE_GENERIC_PATH_MESSAGE), frappe.PermissionError)

	minimum = frappe.db.get_single_value("SFA Settings", "min_app_version") or ""
	app_version = _request_header("X-SFA-App-Version", "").strip()
	if minimum and is_version_older(app_version, minimum):
		frappe.throw(
			_(
				"Versi aplikasi {0} terlalu lama. Versi minimum yang didukung adalah {1}. "
				"Perbarui aplikasi SFA Mobile."
			).format(app_version or "-", minimum),
			frappe.ValidationError,
		)

	device_id = _request_header("X-SFA-Device-Id", "").strip()
	ensure_device_binding(
		user,
		device_id,
		app_version=app_version or None,
		platform=_request_header("X-SFA-Platform", "").strip() or None,
		user_agent=_request_header("User-Agent", "").strip() or None,
	)
