import frappe

from sfa_mobile.utils.diagnostics import log_client_error as _log_client_error
from sfa_mobile.utils.response import success


@frappe.whitelist()
def log_client_error(message=None, stack=None, context=None):
	doc = _log_client_error(message=message, stack=stack, context=context)
	return success({"logged": 1, "name": doc.name})
