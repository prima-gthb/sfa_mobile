import frappe

from sfa_mobile.api.v1.common import SFA_ROLES, get_user_context, safe_settings, server_time
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.response import success


@frappe.whitelist()
def me():
	if frappe.session.user == "Guest":
		frappe.throw("Login diperlukan.", frappe.PermissionError)
	ctx = get_user_context()
	user_doc = frappe.get_doc("User", frappe.session.user)
	return success(
		{
			"user": ctx["user"],
			"full_name": user_doc.full_name,
			"email": user_doc.email,
			"roles": ctx["roles"],
			"employee": ctx["employee"],
			"sales_person": ctx["sales_person"],
			"company": ctx["company"],
			"territories": ctx["territories"],
			"warehouses": ctx["warehouses"],
			"allowed_sales_persons": ctx["allowed_sales_persons"],
			"is_sfa_user": bool(set(ctx["roles"]) & set(SFA_ROLES)),
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def app_config():
	require_roles(SFA_ROLES)
	return success(
		{
			"settings": safe_settings(),
			"server_time": server_time(),
		}
	)
