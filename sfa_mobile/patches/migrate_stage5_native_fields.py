import frappe
from frappe import _
from frappe.utils import cint

from sfa_mobile.utils.native_fields import (
	CANVASS_STOCK_ENTRY_TYPES,
	VEHICLE_WAREHOUSE_TYPE,
	ensure_native_records,
)
from sfa_mobile.utils.sales_team import SALES_TEAM_DOCTYPES

LEGACY_CUSTOM_FIELDS = (
	("Employee", "custom_sfa_user"),
	("Employee", "custom_sfa_default_warehouse"),
	("Warehouse", "custom_sfa_is_vehicle_warehouse"),
	("Stock Entry", "custom_sfa_purpose"),
	("Customer", "custom_sfa_sales_person"),
	("Sales Order", "custom_sfa_sales_person"),
	("Sales Invoice", "custom_sfa_sales_person"),
)
DEPENDENT_INSERT_AFTER = {
	("Customer", "custom_sfa_outlet_request"): "custom_sfa_visit_frequency",
	("Sales Order", "custom_sfa_client_created_at"): "custom_sfa_store_visit",
	("Sales Invoice", "custom_sfa_client_created_at"): "custom_sfa_store_visit",
	("Stock Entry", "custom_sfa_canvass_session"): "custom_sfa_uuid",
}


def _has_field(doctype, fieldname):
	return frappe.get_meta(doctype).has_field(fieldname)


def _iter_rows(doctype, filters, fields, page_size=5000):
	start = 0
	while True:
		rows = frappe.get_all(
			doctype,
			filters=filters,
			fields=fields,
			order_by="name asc",
			limit=page_size,
			limit_start=start,
		)
		if not rows:
			break
		yield from rows
		start += len(rows)


def _migrate_employee_user():
	if not _has_field("Employee", "custom_sfa_user"):
		return
	for row in _iter_rows(
		"Employee",
		{"custom_sfa_user": ["is", "set"]},
		["name", "user_id", "custom_sfa_user"],
	):
		custom_user = row.custom_sfa_user
		if not custom_user or row.user_id == custom_user:
			continue
		if row.user_id:
			frappe.log_error(
				title="SFA Stage 5 Employee.user_id conflict",
				message=(
					f"Employee {row.name}: user_id '{row.user_id}' replaced with "
					f"custom_sfa_user '{custom_user}' to preserve SFA access."
				),
			)
		frappe.db.set_value(
			"Employee", row.name, "user_id", custom_user, update_modified=False
		)


def _set_default_warehouse_permission(user, warehouse):
	if not user or not warehouse or not frappe.db.exists("Warehouse", warehouse):
		return
	permissions = frappe.get_all(
		"User Permission",
		filters={
			"user": user,
			"allow": "Warehouse",
			"for_value": warehouse,
			"apply_to_all_doctypes": 1,
			"applicable_for": ["is", "not set"],
		},
		fields=["name"],
		limit=1,
	)
	if permissions:
		permission_name = permissions[0].name
	else:
		permission_doc = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Warehouse",
				"for_value": warehouse,
				"apply_to_all_doctypes": 1,
				"is_default": 0,
			}
		).insert(ignore_permissions=True)
		permission_name = permission_doc.name

	others = frappe.get_all(
		"User Permission",
		filters={
			"user": user,
			"allow": "Warehouse",
			"is_default": 1,
			"name": ["!=", permission_name],
		},
		pluck="name",
	)
	for name in others:
		frappe.db.set_value("User Permission", name, "is_default", 0, update_modified=False)
	frappe.db.set_value(
		"User Permission",
		permission_name,
		{"is_default": 1, "apply_to_all_doctypes": 1},
		update_modified=False,
	)
	frappe.cache.hdel("user_permissions", user)


def _migrate_employee_default_warehouse():
	if not _has_field("Employee", "custom_sfa_default_warehouse"):
		return
	for row in _iter_rows(
		"Employee",
		{"custom_sfa_default_warehouse": ["is", "set"]},
		["name", "user_id", "custom_sfa_default_warehouse"],
	):
		user = row.user_id
		if not user:
			user = frappe.db.get_value("Employee", row.name, "user_id")
		_set_default_warehouse_permission(user, row.custom_sfa_default_warehouse)


def _migrate_warehouse_type():
	if not _has_field("Warehouse", "custom_sfa_is_vehicle_warehouse"):
		return
	for row in _iter_rows(
		"Warehouse",
		{"custom_sfa_is_vehicle_warehouse": 1},
		["name", "warehouse_type", "custom_sfa_is_vehicle_warehouse"],
	):
		if not cint(row.custom_sfa_is_vehicle_warehouse):
			continue
		if row.warehouse_type == VEHICLE_WAREHOUSE_TYPE:
			continue
		frappe.db.set_value(
			"Warehouse",
			row.name,
			"warehouse_type",
			VEHICLE_WAREHOUSE_TYPE,
			update_modified=False,
		)


def _migrate_stock_entry_type():
	if not _has_field("Stock Entry", "custom_sfa_purpose"):
		return
	for purpose, stock_entry_type in CANVASS_STOCK_ENTRY_TYPES.items():
		for row in _iter_rows(
			"Stock Entry",
			{"custom_sfa_purpose": purpose},
			["name", "stock_entry_type", "purpose", "custom_sfa_purpose"],
		):
			if row.stock_entry_type == stock_entry_type:
				continue
			frappe.db.set_value(
				"Stock Entry",
				row.name,
				{
					"stock_entry_type": stock_entry_type,
					"purpose": "Material Transfer",
				},
				update_modified=False,
			)


def _sales_team_rows(doctype, name):
	return frappe.get_all(
		"Sales Team",
		filters={"parent": name, "parenttype": doctype},
		fields=["name", "sales_person", "allocated_percentage", "idx"],
		order_by="idx asc",
		limit=100,
	)


def _ensure_sales_team_row(doctype, name, sales_person):
	rows = _sales_team_rows(doctype, name)
	if any(row.sales_person == sales_person for row in rows):
		return
	next_idx = max((cint(row.idx) for row in rows), default=0) + 1
	frappe.get_doc(
		{
			"doctype": "Sales Team",
			"parent": name,
			"parenttype": doctype,
			"parentfield": "sales_team",
			"idx": next_idx,
			"sales_person": sales_person,
			"allocated_percentage": 100 if not rows else 0,
		}
	).insert(ignore_permissions=True)


def _migrate_sales_team():
	for doctype in SALES_TEAM_DOCTYPES:
		if not _has_field(doctype, "custom_sfa_sales_person"):
			continue
		for row in _iter_rows(
			doctype,
			{"custom_sfa_sales_person": ["is", "set"]},
			["name", "custom_sfa_sales_person"],
		):
			if not row.custom_sfa_sales_person:
				continue
			_ensure_sales_team_row(doctype, row.name, row.custom_sfa_sales_person)


def _assert_sales_team_permission_safe():
	if not _has_field("Sales Team", "sales_person"):
		frappe.throw(_("Sales Team.sales_person tidak tersedia; field lama tidak dihapus."))
	query_hooks = frappe.get_hooks("permission_query_conditions") or {}
	permission_hooks = frappe.get_hooks("has_permission") or {}
	for doctype in SALES_TEAM_DOCTYPES:
		if not _has_field(doctype, "sales_team"):
			frappe.throw(
				_("DocType {0} tidak memiliki tabel Sales Team; field lama tidak dihapus.").format(
					doctype
				)
			)
		if "sfa_mobile.utils.sales_team.sales_team_permission_query" not in (
			query_hooks.get(doctype) or []
		):
			frappe.throw(
				_("Hook permission query Sales Team untuk {0} belum aktif.").format(doctype)
			)
		if "sfa_mobile.utils.sales_team.sales_team_has_permission" not in (
			permission_hooks.get(doctype) or []
		):
			frappe.throw(
				_("Hook has_permission Sales Team untuk {0} belum aktif.").format(doctype)
			)
		if not _has_field(doctype, "custom_sfa_sales_person"):
			continue
		for row in _iter_rows(
			doctype,
			{"custom_sfa_sales_person": ["is", "set"]},
			["name", "custom_sfa_sales_person"],
		):
			sales_person = row.custom_sfa_sales_person
			if not sales_person:
				continue
			team_rows = _sales_team_rows(doctype, row.name)
			if not any(team.sales_person == sales_person for team in team_rows):
				frappe.throw(
					_(
						"Migrasi Sales Team belum lengkap untuk {0} {1}; field lama tidak dihapus."
					).format(doctype, row.name)
				)


def _delete_legacy_custom_fields():
	for (doctype, fieldname), insert_after in DEPENDENT_INSERT_AFTER.items():
		custom_field_name = f"{doctype}-{fieldname}"
		if not frappe.db.exists("Custom Field", custom_field_name):
			continue
		custom_field = frappe.get_doc("Custom Field", custom_field_name)
		if custom_field.insert_after != insert_after:
			custom_field.insert_after = insert_after
			custom_field.save(ignore_permissions=True)
	for doctype, fieldname in LEGACY_CUSTOM_FIELDS:
		custom_field_name = f"{doctype}-{fieldname}"
		if frappe.db.exists("Custom Field", custom_field_name):
			frappe.delete_doc(
				"Custom Field", custom_field_name, ignore_permissions=True, force=True
			)


def execute():
	ensure_native_records()
	_migrate_employee_user()
	_migrate_employee_default_warehouse()
	_migrate_warehouse_type()
	_migrate_stock_entry_type()
	_migrate_sales_team()
	_assert_sales_team_permission_safe()
	_delete_legacy_custom_fields()
