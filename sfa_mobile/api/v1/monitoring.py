"""Endpoint monitoring Desk-only; token SFA Mobile diblokir di security hook."""
import frappe

from sfa_mobile.api.v1.common import server_time
from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.monitoring import (
	METRIC_DEFINITIONS,
	METRIC_KEYS,
	MONITORING_ROLES,
	get_metric_data,
	get_snapshot,
)
from sfa_mobile.utils.response import success


@frappe.whitelist()
def definitions():
	require_roles(MONITORING_ROLES)
	return success(
		{
			"metrics": [dict(item) for item in METRIC_DEFINITIONS],
			"server_time": server_time(),
		}
	)


@frappe.whitelist()
def summary(
	period="month",
	from_date=None,
	to_date=None,
	sales_person=None,
	company=None,
):
	data = get_snapshot(
		period=period,
		from_date=from_date,
		to_date=to_date,
		sales_person=sales_person,
		company=company,
	)
	data["server_time"] = server_time()
	return success(data)


@frappe.whitelist()
def metric(
	key=None,
	period="month",
	from_date=None,
	to_date=None,
	sales_person=None,
	company=None,
):
	if not key or key not in METRIC_KEYS:
		frappe.throw("Metrik tidak dikenali.", frappe.ValidationError)
	data = get_metric_data(
		key,
		period=period,
		from_date=from_date,
		to_date=to_date,
		sales_person=sales_person,
		company=company,
	)
	data["server_time"] = server_time()
	return success(data)
