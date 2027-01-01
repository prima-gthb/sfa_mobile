"""Setup Notification, Assignment Rule, dan workbook Insights untuk monitoring SFA."""
import frappe
from frappe import _

from sfa_mobile.utils.hrms import active_users_for_roles
from sfa_mobile.utils.monitoring import METRIC_DEFINITIONS, insights_sql

ALL_WEEKDAYS = (
	"Monday",
	"Tuesday",
	"Wednesday",
	"Thursday",
	"Friday",
	"Saturday",
	"Sunday",
)

NOTIFICATION_SPECS = (
	{
		"name": "SFA Notif Sales Order Eskalasi",
		"required_fields": ("workflow_state",),
		"subject": "SFA: Sales Order Perlu Persetujuan Eskalasi",
		"document_type": "Sales Order",
		"event": "Value Change",
		"value_changed": "workflow_state",
		"condition": 'doc.workflow_state == "Menunggu Persetujuan Eskalasi"',
		"role": "Sales Manager",
		"message": (
			"Sales Order **{{ doc.name }}** untuk customer "
			"{{ doc.customer_name or doc.customer }} membutuhkan persetujuan eskalasi."
		),
	},
	{
		"name": "SFA Notif Retur Menunggu Supervisor",
		"required_fields": ("is_return", "workflow_state",),
		"subject": "SFA: Retur Menunggu Persetujuan Supervisor",
		"document_type": "Sales Invoice",
		"event": "Value Change",
		"value_changed": "workflow_state",
		"condition": 'doc.is_return == 1 and doc.workflow_state == "Menunggu Supervisor"',
		"role": "Sales Manager",
		"message": (
			"Nota kredit retur **{{ doc.name }}** untuk customer "
			"{{ doc.customer_name or doc.customer }} menunggu persetujuan supervisor."
		),
	},
	{
		"name": "SFA Notif Kunjungan Perlu Review",
		"required_fields": ("review_required",),
		"subject": "SFA: Kunjungan Perlu Review Supervisor",
		"document_type": "Store Visit",
		"event": "Save",
		"condition": "doc.review_required == 1",
		"role": "Sales Manager",
		"message": (
			"Kunjungan **{{ doc.name }}** pada outlet {{ doc.customer_name or doc.customer }} "
			"perlu review. Alasan: {{ doc.review_reasons or '-' }}."
		),
	},
	{
		"name": "SFA Notif Permintaan Outlet Baru",
		"required_fields": ("status",),
		"subject": "SFA: Permintaan Outlet Baru Menunggu Review",
		"document_type": "Outlet Request",
		"event": "New",
		"condition": 'doc.status == "Pending"',
		"role": "Sales Manager",
		"message": (
			"Permintaan outlet baru **{{ doc.name }}** ({{ doc.prospect_name }}) "
			"menunggu review supervisor."
		),
	},
	{
		"name": "SFA Notif Selisih Setoran",
		"required_fields": ("status", "variance_amount",),
		"subject": "SFA: Selisih Setoran Canvass",
		"document_type": "Canvass Session",
		"event": "Save",
		"condition": (
			'doc.status in ("Closed", "Reconciled") and doc.variance_amount '
			"and (doc.variance_amount < -0.01 or doc.variance_amount > 0.01)"
		),
		"role": "Accounts User",
		"message": (
			"Sesi canvass **{{ doc.name }}** milik {{ doc.sales_person }} memiliki "
			"selisih setoran {{ doc.variance_amount }}."
		),
	},
	{
		"name": "SFA Notif Antrean Review Supervisor",
		"required_fields": ("action_type", "transaction_type", "transaction_uuid"),
		"subject": "SFA: Transaksi Offline Perlu Review Supervisor",
		"document_type": "Queue Action Log",
		"event": "New",
		"condition": 'doc.action_type == "Review"',
		"role": "Sales Manager",
		"message": (
			"Transaksi {{ doc.transaction_type }} **{{ doc.transaction_uuid }}** "
			"ditolak saat sinkron dan perlu review supervisor. Alasan: "
			"{{ doc.reason or '-' }}."
		),
	},
	{
		"name": "SFA Notif Stok Opname Menunggu Persetujuan",
		"required_fields": ("workflow_state",),
		"subject": "SFA: Stock Reconciliation Menunggu Persetujuan",
		"document_type": "Stock Reconciliation",
		"event": "Value Change",
		"value_changed": "workflow_state",
		"condition": 'doc.workflow_state == "Menunggu Persetujuan"',
		"role": "Stock Manager",
		"message": (
			"Stock Reconciliation **{{ doc.name }}** menunggu persetujuan Stock Manager."
		),
	},
)

ASSIGNMENT_RULE_SPECS = (
	{
		"name": "SFA Follow-up Sales Order Eskalasi",
		"document_type": "Sales Order",
		"required_fields": ("workflow_state"),
		"description": "Tindak lanjut supervisor untuk Sales Order yang dieskalasi.",
		"assign_condition": 'doc.workflow_state == "Menunggu Persetujuan Eskalasi"',
		"unassign_condition": 'doc.workflow_state != "Menunggu Persetujuan Eskalasi"',
		"close_condition": 'doc.workflow_state in ("Disetujui", "Ditolak")',
		"roles": ("Sales Manager",),
		"priority": 10,
	},
	{
		"name": "SFA Follow-up Retur Supervisor",
		"document_type": "Sales Invoice",
		"required_fields": ("is_return", "workflow_state"),
		"description": "Tindak lanjut supervisor untuk nota kredit retur.",
		"assign_condition": 'doc.is_return == 1 and doc.workflow_state == "Menunggu Supervisor"',
		"unassign_condition": 'doc.workflow_state != "Menunggu Supervisor"',
		"close_condition": 'doc.workflow_state != "Menunggu Supervisor"',
		"roles": ("Sales Manager",),
		"priority": 10,
	},
	{
		"name": "SFA Follow-up Permintaan Outlet",
		"document_type": "Outlet Request",
		"required_fields": ("status"),
		"description": "Tindak lanjut supervisor untuk permintaan outlet baru.",
		"assign_condition": 'doc.status == "Pending"',
		"unassign_condition": 'doc.status != "Pending"',
		"close_condition": 'doc.status != "Pending"',
		"roles": ("Sales Manager",),
		"priority": 10,
	},
	{
		"name": "SFA Follow-up Antrean Review",
		"document_type": "Queue Action Log",
		"required_fields": ("action_type", "transaction_type", "transaction_uuid"),
		"description": "Tindak lanjut supervisor untuk transaksi offline yang ditolak sinkron.",
		"assign_condition": 'doc.action_type == "Review"',
		"unassign_condition": 'doc.action_type != "Review"',
		"close_condition": 'doc.action_type != "Review"',
		"roles": ("Sales Manager",),
		"priority": 10,
	},
	{
		"name": "SFA Follow-up Stok Opname",
		"document_type": "Stock Reconciliation",
		"required_fields": ("workflow_state"),
		"description": "Tindak lanjut Stock Manager untuk Stock Reconciliation blind count.",
		"assign_condition": 'doc.workflow_state == "Menunggu Persetujuan"',
		"unassign_condition": 'doc.workflow_state != "Menunggu Persetujuan"',
		"close_condition": 'doc.workflow_state in ("Disetujui", "Ditolak")',
		"roles": ("Stock Manager",),
		"priority": 10,
	},
	{
		"name": "SFA Follow-up Selisih Setoran",
		"document_type": "Canvass Session",
		"required_fields": ("status", "variance_amount"),
		"description": "Tindak lanjut tim keuangan untuk selisih setoran canvass.",
		"assign_condition": (
			'doc.status == "Closed" and doc.variance_amount '
			"and (doc.variance_amount < -0.01 or doc.variance_amount > 0.01)"
		),
		"unassign_condition": 'doc.status == "Reconciled"',
		"close_condition": 'doc.status == "Reconciled"',
		"roles": ("Accounts User", "Accounts Manager"),
		"priority": 20,
	},
)

INSIGHTS_WORKBOOK_TITLE = "SFA Monitoring Anti-Fraud"
INSIGHTS_DASHBOARD_TITLE = "SFA Monitoring Anti-Fraud"

INSIGHTS_TABLE_CONFIGS = {
	"returns_by_sales": {
		"rows": [("sales_person", "Sales Person", "String")],
		"values": [
			("Retur", "return_count", "sum", "Integer"),
			("Nilai Retur", "return_amount", "sum", "Currency"),
		],
	},
	"visits_outside_radius": {
		"rows": [("sales_person", "Sales Person", "String")],
		"values": [
			("Kunjungan Luar Radius", "outside_radius_count", "sum", "Integer"),
		],
	},
	"month_end_orders_vs_early_returns": {
		"rows": [
			("period_month", "Bulan", "String"),
			("sales_person", "Sales Person", "String"),
		],
		"values": [
			("Order Akhir Bulan", "month_end_order_amount", "sum", "Currency"),
			("Retur Awal Bulan", "early_return_amount", "sum", "Currency"),
			("Rasio Retur (%)", "return_ratio_pct", "sum", "Decimal"),
		],
	},
	"new_outlets_without_repeat": {
		"rows": [
			("customer", "Customer", "String"),
			("customer_name", "Nama Outlet", "String"),
			("created_on", "Tanggal Dibuat", "Date"),
			("sales_person", "Sales Person", "String"),
		],
		"values": [("Jumlah Order", "order_count", "sum", "Integer")],
	},
	"receivable_aging_by_sales": {
		"rows": [("sales_person", "Sales Person", "String")],
		"values": [
			("Total Piutang", "total_outstanding", "sum", "Currency"),
			("Belum Jatuh Tempo", "current_amount", "sum", "Currency"),
			("1-30 Hari", "days_1_30", "sum", "Currency"),
			("31-60 Hari", "days_31_60", "sum", "Currency"),
			("61-90 Hari", "days_61_90", "sum", "Currency"),
			("> 90 Hari", "days_over_90", "sum", "Currency"),
		],
	},
	"deposit_variance": {
		"rows": [("sales_person", "Sales Person", "String")],
		"values": [
			("Jumlah Sesi", "session_count", "sum", "Integer"),
			("Kas Seharusnya", "cash_expected", "sum", "Currency"),
			("Setoran", "deposited_amount", "sum", "Currency"),
			("Selisih", "variance_amount", "sum", "Currency"),
			("Nilai Absolut Selisih", "abs_variance_amount", "sum", "Currency"),
		],
	},
	"split_invoice": {
		"rows": [
			("sales_person", "Sales Person", "String"),
			("customer", "Customer", "String"),
			("customer_name", "Nama Customer", "String"),
		],
		"values": [
			("Jumlah Order Ditandai", "flagged_order_count", "sum", "Integer"),
			("Nilai Order Ditandai", "flagged_order_amount", "sum", "Currency"),
			("Gabungan Tertinggi", "max_combined_total", "sum", "Currency"),
			("Order Terbanyak", "max_order_count", "sum", "Integer"),
		],
	},
}


def _notification_role(role):
	if frappe.db.exists("Role", role):
		return role
	if frappe.db.exists("Role", "System Manager"):
		return "System Manager"
	return None


def _desired_notification_fields(spec):
	fields = {
		"enabled": 1,
		"channel": "System Notification",
		"document_type": spec["document_type"],
		"event": spec["event"],
		"condition": spec["condition"],
		"condition_type": "Python",
		"subject": spec["subject"],
		"message": spec["message"],
		"message_type": "Markdown",
		"send_system_notification": 1,
	}
	if spec.get("value_changed"):
		fields["value_changed"] = spec["value_changed"]
	return fields


def _has_required_fields(doctype, fields):
	if not doctype or not frappe.db.exists("DocType", doctype):
		return False
	meta = frappe.get_meta(doctype)
	return all(meta.has_field(field) for field in fields or ())


def _ensure_notification(spec):
	if not (
		frappe.db.exists("DocType", "Notification")
		and frappe.db.exists("DocType", "Notification Recipient")
	):
		return None
	if not _has_required_fields(spec["document_type"], spec.get("required_fields")):
		return None
	existing = frappe.db.exists("Notification", spec["name"])
	if not existing:
		existing = frappe.db.get_value(
			"Notification", {"subject": spec["subject"]}, "name"
		)
	doc = (
		frappe.get_doc("Notification", existing)
		if existing
		else frappe.new_doc("Notification")
	)
	if doc.is_new():
		doc.name = spec["name"]
	changed = doc.is_new()
	for field, value in _desired_notification_fields(spec).items():
		if value is None and not doc.meta.has_field(field):
			continue
		if doc.get(field) != value:
			doc.set(field, value)
			changed = True
	role = _notification_role(spec["role"])
	current = [
		(row.receiver_by_role or "", row.receiver_by_document_field or "", row.condition or "")
		for row in doc.get("recipients") or []
	]
	desired = [(role or "", "", "")]
	if current != desired:
		doc.set("recipients", [])
		if role:
			doc.append("recipients", {"receiver_by_role": role})
		changed = True
	if changed:
		doc.save(ignore_permissions=True)
	return doc.name


def ensure_monitoring_notifications():
	created = []
	for spec in NOTIFICATION_SPECS:
		name = _ensure_notification(spec)
		if name:
			created.append(name)
	return created


def _assignment_users(roles):
	users = active_users_for_roles(list(roles))
	if users:
		return users
	if frappe.db.exists("User", "Administrator"):
		return ["Administrator"]
	return []


def _ensure_assignment_rule(spec):
	if not (
		frappe.db.exists("DocType", "Assignment Rule")
		and frappe.db.exists("DocType", "Assignment Rule User")
		and frappe.db.exists("DocType", "Assignment Rule Day")
	):
		return None
	if not _has_required_fields(spec["document_type"], spec.get("required_fields")):
		return None
	existing = frappe.db.exists("Assignment Rule", spec["name"])
	if not existing:
		existing = frappe.db.get_value(
			"Assignment Rule",
			{"document_type": spec["document_type"], "description": spec["description"]},
			"name",
		)
	doc = (
		frappe.get_doc("Assignment Rule", existing)
		if existing
		else frappe.new_doc("Assignment Rule")
	)
	if doc.is_new():
		doc.name = spec["name"]
	changed = doc.is_new()
	desired = {
		"document_type": spec["document_type"],
		"description": spec["description"],
		"disabled": 0,
		"priority": spec["priority"],
		"rule": "Round Robin",
		"assign_condition": spec["assign_condition"],
		"unassign_condition": spec["unassign_condition"],
		"close_condition": spec["close_condition"],
	}
	for field, value in desired.items():
		if doc.get(field) != value:
			doc.set(field, value)
			changed = True
	users = _assignment_users(spec["roles"])
	current_users = [row.user for row in doc.get("users") or []]
	if current_users != users:
		doc.set("users", [])
		for user in users:
			doc.append("users", {"user": user})
		changed = True
	current_days = [row.day for row in doc.get("assignment_days") or []]
	if current_days != list(ALL_WEEKDAYS):
		doc.set("assignment_days", [])
		for day in ALL_WEEKDAYS:
			doc.append("assignment_days", {"day": day})
		changed = True
	if changed:
		doc.save(ignore_permissions=True)
	return doc.name


def ensure_monitoring_assignment_rules():
	created = []
	for spec in ASSIGNMENT_RULE_SPECS:
		name = _ensure_assignment_rule(spec)
		if name:
			created.append(name)
	return created


def _json_equal(current, desired):
	if isinstance(current, str):
		try:
			current = frappe.parse_json(current)
		except Exception:
			return False
	return current == desired


def _table_config(metric_key):
	spec = INSIGHTS_TABLE_CONFIGS.get(metric_key) or {}
	rows = [
		{
			"column_name": column,
			"dimension_name": label,
			"data_type": data_type,
		}
		for column, label, data_type in spec.get("rows") or []
	]
	values = [
		{
			"measure_name": label,
			"column_name": column,
			"aggregation": aggregation,
			"data_type": data_type,
		}
		for label, column, aggregation, data_type in spec.get("values") or []
	]
	return {"rows": rows, "columns": [], "values": values}


def ensure_insights_monitoring():
	if not all(
		frappe.db.exists("DocType", doctype)
		for doctype in (
			"Insights Workbook",
			"Insights Query v3",
			"Insights Chart v3",
			"Insights Dashboard v3",
			"Insights Data Source v3",
		)
	):
		return None
	wb_name = frappe.db.get_value(
		"Insights Workbook", {"title": INSIGHTS_WORKBOOK_TITLE}, "name"
	)
	if wb_name:
		workbook = frappe.get_doc("Insights Workbook", wb_name)
	else:
		workbook = frappe.get_doc(
			{"doctype": "Insights Workbook", "title": INSIGHTS_WORKBOOK_TITLE}
		).insert(ignore_permissions=True)
	titles = {metric["key"]: metric["title"] for metric in METRIC_DEFINITIONS}
	charts = []
	for index, metric in enumerate(METRIC_DEFINITIONS):
		key = metric["key"]
		query_title = f"SFA - {metric['title']}"
		operations = [
			{
				"type": "sql",
				"data_source": "Site DB",
				"raw_sql": insights_sql(key),
			}
		]
		query_name = frappe.db.get_value(
			"Insights Query v3",
			{"workbook": workbook.name, "title": query_title},
			"name",
		)
		if query_name:
			query = frappe.get_doc("Insights Query v3", query_name)
		else:
			query = frappe.new_doc("Insights Query v3")
		q_changed = query.is_new()
		for field, value in {
			"title": query_title,
			"workbook": workbook.name,
			"use_live_connection": 1,
			"is_native_query": 1,
			"is_script_query": 0,
			"is_builder_query": 0,
			"sort_order": index,
		}.items():
			if query.get(field) != value:
				query.set(field, value)
				q_changed = True
		if not _json_equal(query.get("operations"), operations):
			query.operations = operations
			q_changed = True
		if q_changed:
			query.save(ignore_permissions=True)

		chart_title = f"SFA Chart - {metric['title']}"
		config = _table_config(key)
		chart_name = frappe.db.get_value(
			"Insights Chart v3",
			{"workbook": workbook.name, "title": chart_title},
			"name",
		)
		if chart_name:
			chart = frappe.get_doc("Insights Chart v3", chart_name)
		else:
			chart = frappe.new_doc("Insights Chart v3")
		c_changed = chart.is_new()
		for field, value in {
			"title": chart_title,
			"workbook": workbook.name,
			"query": query.name,
			"chart_type": "Table",
		}.items():
			if chart.get(field) != value:
				chart.set(field, value)
				c_changed = True
		if not _json_equal(chart.get("config"), config):
			chart.config = config
			c_changed = True
		if c_changed:
			chart.save(ignore_permissions=True)
		charts.append(chart.name)

	items = [
		{
			"id": "sfa-monitor-header",
			"type": "text",
			"text": (
				"<h3>Monitoring Anti-Fraud SFA</h3>"
				"<p>Data 30 hari terakhir. Klik setiap tabel untuk detail transaksi.</p>"
			),
			"layout": {
				"i": "sfa-monitor-header",
				"x": 0,
				"y": 0,
				"w": 20,
				"h": 3,
			},
		}
	]
	for index, chart_name in enumerate(charts):
		metric = METRIC_DEFINITIONS[index]
		items.append(
			{
				"type": "chart",
				"chart": chart_name,
				"layout": {
					"i": f"chart-{metric['key']}",
					"x": (index % 2) * 10,
					"y": 3 + (index // 2) * 8,
					"w": 10,
					"h": 8,
				},
			}
		)
	dashboard_name = frappe.db.get_value(
		"Insights Dashboard v3",
		{"workbook": workbook.name, "title": INSIGHTS_DASHBOARD_TITLE},
		"name",
	)
	if dashboard_name:
		dashboard = frappe.get_doc("Insights Dashboard v3", dashboard_name)
	else:
		dashboard = frappe.new_doc("Insights Dashboard v3")
	d_changed = dashboard.is_new()
	for field, value in {
		"title": INSIGHTS_DASHBOARD_TITLE,
		"workbook": workbook.name,
	}.items():
		if dashboard.get(field) != value:
			dashboard.set(field, value)
			d_changed = True
	if not _json_equal(dashboard.get("items"), items):
		dashboard.items = items
		d_changed = True
	if d_changed:
		dashboard.save(ignore_permissions=True)
	return {
		"workbook": workbook.name,
		"dashboard": dashboard.name,
		"queries": len(titles),
		"charts": len(charts),
	}
