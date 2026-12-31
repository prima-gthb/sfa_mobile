import frappe

VEHICLE_WAREHOUSE_TYPE = "Vehicle"
CANVASS_STOCK_ENTRY_TYPES = {
	"Load": "SFA Canvass Load",
	"Return": "SFA Canvass Return",
}
CANVASS_STOCK_ENTRY_PURPOSES = {
	stock_entry_type: purpose
	for purpose, stock_entry_type in CANVASS_STOCK_ENTRY_TYPES.items()
}


def is_vehicle_warehouse(value):
	if isinstance(value, str):
		return value == VEHICLE_WAREHOUSE_TYPE
	if not value:
		return False
	if isinstance(value, dict):
		return value.get("warehouse_type") == VEHICLE_WAREHOUSE_TYPE
	return getattr(value, "warehouse_type", None) == VEHICLE_WAREHOUSE_TYPE


def is_vehicle_warehouse_name(warehouse):
	if not warehouse:
		return False
	return is_vehicle_warehouse(
		frappe.db.get_value("Warehouse", warehouse, "warehouse_type")
	)


def shape_warehouse_row(row):
	data = dict(row)
	data["is_vehicle"] = is_vehicle_warehouse(row)
	return data


def stock_entry_type_for_purpose(purpose):
	if purpose not in CANVASS_STOCK_ENTRY_TYPES:
		return None
	return CANVASS_STOCK_ENTRY_TYPES[purpose]


def canvass_purpose_for_stock_entry(doc_or_type):
	stock_entry_type = (
		doc_or_type
		if isinstance(doc_or_type, str)
		else (doc_or_type or {}).get("stock_entry_type")
	)
	return CANVASS_STOCK_ENTRY_PURPOSES.get(stock_entry_type)


def ensure_native_records():
	if not frappe.db.exists("Warehouse Type", VEHICLE_WAREHOUSE_TYPE):
		frappe.get_doc(
			{
				"doctype": "Warehouse Type",
				"__newname": VEHICLE_WAREHOUSE_TYPE,
				"description": "Vehicle warehouse used by SFA Mobile canvass sessions.",
			}
		).insert(ignore_permissions=True)
	for purpose, stock_entry_type in CANVASS_STOCK_ENTRY_TYPES.items():
		if not frappe.db.exists("Stock Entry Type", stock_entry_type):
			frappe.get_doc(
				{
					"doctype": "Stock Entry Type",
					"__newname": stock_entry_type,
					"purpose": "Material Transfer",
					"is_standard": 0,
				}
			).insert(ignore_permissions=True)
