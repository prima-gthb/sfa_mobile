import re

import frappe
from frappe.utils import strip_html

_SENSITIVE_PATTERNS = (
	(re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
	(
		re.compile(
			r"(?i)((?:access_token|refresh_token|token|password|passwd|secret|api[_-]?key|authorization)\s*[:=]\s*)([^\s,;]+)"
		),
		r"\1[REDACTED]",
	),
	(re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
	(re.compile(r"(?<!\d)(?:\+?\d[\d\s-]{7,}\d)(?!\d)"), "[PHONE]"),
)


def sanitize_client_error(value, max_length=8000):
	if value is None:
		return ""
	text = strip_html(str(value))
	for pattern, replacement in _SENSITIVE_PATTERNS:
		text = pattern.sub(replacement, text)
	text = re.sub(r"\s+", " ", text).strip()
	if len(text) > max_length:
		text = text[:max_length] + "…"
	return text


def sanitize_client_payload(message=None, stack=None, context=None):
	parts = []
	for label, value in (("Message", message), ("Context", context), ("Stack", stack)):
		cleaned = sanitize_client_error(value)
		if cleaned:
			parts.append(f"{label}: {cleaned}")
	return "\n".join(parts) or "Unknown client error"


def log_client_error(message=None, stack=None, context=None):
	from sfa_mobile.utils.context import require_roles

	require_roles(("Sales User", "Canvasser", "Sales Manager", "Accounts User", "Stock User"))
	cleaned = sanitize_client_payload(message=message, stack=stack, context=context)
	doc = frappe.get_doc(
		{
			"doctype": "Error Log",
			"method": "SFA Mobile Client Error",
			"error": cleaned[:10000],
		}
	)
	doc.insert(ignore_permissions=True)
	return doc
