import frappe
from sfa_mobile.api.v1.common import get_user_context, server_time
from sfa_mobile.api.v1.supervision import SUPERVISION_ROLES
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.response import success
from sfa_mobile.utils.supervision import get_dashboard

DASHBOARD_ROLES = ("Sales User", "Canvasser", "Sales Manager")


@frappe.whitelist()
def me(period="today", from_date=None, to_date=None):
	require_roles(DASHBOARD_ROLES)
	ctx = get_user_context()
	roles = set(ctx["roles"])
	if not ctx.get("sales_person") and not (set(SUPERVISION_ROLES) & roles):
		frappe.throw(
			"Dashboard pribadi memerlukan data Sales Person.", frappe.PermissionError
		)
	data = get_dashboard(ctx, period=period, from_date=from_date, to_date=to_date)
	data["server_time"] = server_time()
	return success(data)
