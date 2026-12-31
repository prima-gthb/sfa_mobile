import frappe

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.offboarding import offboard_sales, preview_offboarding
from sfa_mobile.utils.response import success


@frappe.whitelist()
def preview(user=None):
	require_roles(("System Manager",))
	return success(preview_offboarding(user))


@frappe.whitelist()
def execute(user=None, replacement_user=None, reason=None):
	require_roles(("System Manager",))
	result = offboard_sales(
		user=user,
		replacement_user=replacement_user,
		reason=reason,
	)
	return success(result)
