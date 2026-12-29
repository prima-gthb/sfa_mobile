import frappe
from frappe.utils import add_days, nowdate


def purge_location_logs():
	"""Delete Location Log records older than SFA Settings.location_retention_days."""
	settings = frappe.get_cached_doc("SFA Settings")
	days = int(settings.location_retention_days or 30)
	cutoff_date = add_days(nowdate(), -days)
	names = frappe.get_all(
		"Location Log",
		filters={"recorded_at": ["<", cutoff_date]},
		pluck="name",
		limit_page_length=5000,
	)
	for name in names:
		frappe.delete_doc("Location Log", name, ignore_permissions=True, force=True)
	return len(names)
