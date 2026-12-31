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


def ensure_periodic_stock_count_reminders():
	"""Buat ToDo pengingat Stock Reconciliation blind count untuk gudang yang belum dihitung."""
	from frappe.utils import add_days, now_datetime

	settings = frappe.get_cached_doc("SFA Settings")
	interval = int(settings.get("stock_count_interval_days") or 0)
	if interval <= 0:
		return 0
	cutoff = add_days(nowdate(), -interval)
	warehouses = frappe.get_all(
		"Warehouse",
		filters={"is_group": 0, "disabled": 0},
		fields=["name", "warehouse_name", "company"],
		order_by="name asc",
		limit=500,
	)
	assigned_user = _stock_count_reminder_user()
	if not assigned_user:
		return 0
	created = 0
	for warehouse in warehouses:
		if not frappe.db.exists(
			"Bin",
			{
				"warehouse": warehouse.name,
				"actual_qty": ["!=", 0],
			},
		):
			continue
		counted = frappe.get_all(
			"Stock Reconciliation Item",
			filters={
				"warehouse": warehouse.name,
				"docstatus": 1,
				"parenttype": "Stock Reconciliation",
			},
			fields=["parent"],
			order_by="creation desc",
			limit=1,
		)
		if counted:
			parent_creation = frappe.db.get_value(
				"Stock Reconciliation", counted[0].parent, "creation"
			)
			if parent_creation and str(parent_creation) >= str(cutoff):
				continue
		marker = f"SFA-STOCK-COUNT:{warehouse.name}"
		if frappe.db.exists(
			"ToDo",
			{
				"reference_type": "Warehouse",
				"reference_name": warehouse.name,
				"status": "Open",
				"description": ["like", f"%{marker}%"],
			},
		):
			continue
		todo = frappe.get_doc(
			{
				"doctype": "ToDo",
				"allocated_to": assigned_user,
				"status": "Open",
				"priority": "Medium",
				"date": nowdate(),
				"reference_type": "Warehouse",
				"reference_name": warehouse.name,
				"description": (
					f"{marker} Lakukan Stock Reconciliation blind count untuk gudang "
					f"{warehouse.warehouse_name or warehouse.name} (interval {interval} hari). "
					f"Dibuat {now_datetime()}."
				),
			}
		)
		todo.insert(ignore_permissions=True)
		created += 1
	return created


def _stock_count_reminder_user():
	rows = frappe.get_all(
		"Has Role",
		filters={
			"role": ["in", ["Stock Manager", "System Manager"]],
			"parenttype": "User",
		},
		fields=["parent", "role"],
		order_by="parent asc",
		limit=50,
	)
	for row in rows:
		if frappe.db.get_value("User", row.parent, "enabled"):
			return row.parent
	return None
