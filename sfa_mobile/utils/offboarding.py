import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, now_datetime, nowdate

from sfa_mobile.utils.context import (
	get_employee_for_user,
	get_sales_person_for_employee,
)
from sfa_mobile.utils.sales_team import attach_sales_person, parents_for_sales_persons
from sfa_mobile.utils.security import revoke_mobile_tokens


def _sales_team_customers(sales_person):
	if not sales_person:
		return []
	return frappe.get_all(
		"Sales Team",
		filters={"sales_person": sales_person, "parenttype": "Customer"},
		pluck="parent",
		limit=5000,
	)


def _customer_names_for_sales_person(sales_person):
	return sorted(set(_sales_team_customers(sales_person)))


def receivables_by_customer(sales_person, company=None):
	if not sales_person:
		return []
	owned = _sales_team_customers(sales_person)
	invoice_names = parents_for_sales_persons("Sales Invoice", [sales_person])
	or_filters = []
	if invoice_names:
		or_filters.append(["name", "in", invoice_names])
	if owned:
		or_filters.append(["customer", "in", owned])
	if not or_filters:
		return []
	filters = {"docstatus": 1, "outstanding_amount": [">", 0], "is_return": 0}
	if company:
		if isinstance(company, (list, tuple, set)):
			filters["company"] = ["in", list(company)]
		else:
			filters["company"] = company
	invoices = frappe.get_all(
		"Sales Invoice",
		filters=filters,
		or_filters=or_filters,
		fields=[
			"name",
			"customer",
			"customer_name",
			"company",
			"posting_date",
			"due_date",
			"outstanding_amount",
			"grand_total",
			"currency",
		],
		order_by="due_date asc, customer asc",
		limit=5000,
	)
	attach_sales_person("Sales Invoice", invoices)
	today = getdate(nowdate())
	owned_set = set(owned)
	grouped = {}
	for row in invoices:
		invoice_sales_person = row.get("sales_person")
		if invoice_sales_person not in (sales_person, None, "") and row.customer not in owned_set:
			continue
		if row.customer not in owned_set and invoice_sales_person != sales_person:
			continue
		item = grouped.setdefault(
			row.customer,
			{
				"customer": row.customer,
				"customer_name": row.customer_name,
				"outstanding_amount": 0.0,
				"overdue_amount": 0.0,
				"invoice_count": 0,
				"oldest_due_date": None,
				"invoices": [],
			},
		)
		outstanding = flt(row.outstanding_amount)
		item["outstanding_amount"] += outstanding
		item["invoice_count"] += 1
		due_date = getdate(row.due_date) if row.due_date else None
		if due_date and due_date < today:
			item["overdue_amount"] += outstanding
		if due_date and (item["oldest_due_date"] is None or due_date < item["oldest_due_date"]):
			item["oldest_due_date"] = due_date
		item["invoices"].append(
			{
				"name": row.name,
				"posting_date": str(row.posting_date) if row.posting_date else None,
				"due_date": str(row.due_date) if row.due_date else None,
				"outstanding_amount": outstanding,
			}
		)
	for customer in owned_set - set(grouped):
		detail = frappe.db.get_value(
			"Customer", customer, ["customer_name", "territory"], as_dict=True
		)
		grouped[customer] = {
			"customer": customer,
			"customer_name": detail.customer_name if detail else customer,
			"outstanding_amount": 0.0,
			"overdue_amount": 0.0,
			"invoice_count": 0,
			"oldest_due_date": None,
			"invoices": [],
		}
	result = []
	for row in grouped.values():
		territory = frappe.db.get_value("Customer", row["customer"], "territory")
		row["territory"] = territory
		row["outstanding_amount"] = round(row["outstanding_amount"], 2)
		row["overdue_amount"] = round(row["overdue_amount"], 2)
		row["oldest_due_date"] = (
			str(row["oldest_due_date"]) if row["oldest_due_date"] else None
		)
		result.append(row)
	result.sort(key=lambda row: ((row.get("customer_name") or "").lower(), row["customer"]))
	return result


def _resolve_identity(user):
	employee = get_employee_for_user(user)
	sales_person = get_sales_person_for_employee(employee.name) if employee else None
	return employee, sales_person


def _active_route_plans(sales_person):
	if not sales_person:
		return []
	return frappe.get_all(
		"Route Plan",
		filters={"sales_person": sales_person, "status": ["!=", "Cancelled"]},
		pluck="name",
		limit=5000,
	)


def preview_offboarding(user):
	if not user or not frappe.db.exists("User", user):
		frappe.throw(_("User tidak ditemukan."), frappe.DoesNotExistError)
	user_doc = frappe.get_doc("User", user)
	employee, sales_person = _resolve_identity(user)
	customers = _customer_names_for_sales_person(sales_person)
	route_plans = _active_route_plans(sales_person)
	receivables = receivables_by_customer(sales_person)
	token_count = frappe.db.count(
		"OAuth Bearer Token",
		{"user": user, "status": "Active", "client": "sfa-mobile"},
	)
	device_count = frappe.db.count(
		"SFA Device", {"user": user, "status": ["in", ["Active", "Pending"]]}
	)
	return {
		"user": user,
		"enabled": cint(user_doc.enabled),
		"employee": employee.name if employee else None,
		"sales_person": sales_person,
		"customer_count": len(customers),
		"route_plan_count": len(route_plans),
		"active_tokens": token_count,
		"active_devices": device_count,
		"receivables": receivables,
		"receivables_total": round(
			sum(flt(row["outstanding_amount"]) for row in receivables), 2
		),
	}


def _transfer_customers(customer_names, old_sales_person, new_sales_person):
	transferred = 0
	for name in customer_names:
		doc = frappe.get_doc("Customer", name)
		if doc.meta.has_field("sales_team"):
			rows = []
			seen_new = False
			for row in doc.get("sales_team") or []:
				row_sales_person = row.sales_person
				if row_sales_person == old_sales_person:
					if seen_new:
						continue
					rows.append(
						{
							"sales_person": new_sales_person,
							"allocated_percentage": flt(row.allocated_percentage) or 100,
							"allocated_amount": flt(row.allocated_amount),
							"commission_rate": flt(row.commission_rate),
						}
					)
					seen_new = True
				elif row_sales_person == new_sales_person:
					if seen_new:
						continue
					rows.append(
						{
							"sales_person": new_sales_person,
							"allocated_percentage": flt(row.allocated_percentage) or 100,
							"allocated_amount": flt(row.allocated_amount),
							"commission_rate": flt(row.commission_rate),
						}
					)
					seen_new = True
				else:
					rows.append(
						{
							"sales_person": row_sales_person,
							"allocated_percentage": flt(row.allocated_percentage) or 100,
							"allocated_amount": flt(row.allocated_amount),
							"commission_rate": flt(row.commission_rate),
						}
					)
			if not seen_new:
				rows.append(
					{
						"sales_person": new_sales_person,
						"allocated_percentage": 100,
					}
				)
			doc.set("sales_team", [])
			for row in rows:
				doc.append("sales_team", row)
		doc.save()
		transferred += 1
	return transferred


def _transfer_route_plans(route_plans, new_sales_person, new_user):
	transferred = 0
	for name in route_plans:
		doc = frappe.get_doc("Route Plan", name)
		doc.sales_person = new_sales_person
		doc.user = new_user
		doc.save()
		transferred += 1
	return transferred


def offboard_sales(user, replacement_user=None, reason=None):
	if not user or not frappe.db.exists("User", user):
		frappe.throw(_("User tidak ditemukan."), frappe.DoesNotExistError)
	if user == "Administrator":
		frappe.throw(_("Akun Administrator tidak dapat di-offboard."), frappe.ValidationError)
	if user == frappe.session.user:
		frappe.throw(_("Anda tidak dapat meng-offboard akun sendiri."), frappe.ValidationError)
	if replacement_user == user:
		frappe.throw(_("User pengganti harus berbeda dari user yang di-offboard."), frappe.ValidationError)
	user_doc = frappe.get_doc("User", user)
	employee, old_sales_person = _resolve_identity(user)
	customer_names = _customer_names_for_sales_person(old_sales_person)
	route_plans = _active_route_plans(old_sales_person)
	receivables = receivables_by_customer(old_sales_person)
	new_sales_person = None
	new_user_doc = None
	if replacement_user:
		if not frappe.db.exists("User", replacement_user):
			frappe.throw(_("User pengganti tidak ditemukan."), frappe.DoesNotExistError)
		new_user_doc = frappe.get_doc("User", replacement_user)
		if not cint(new_user_doc.enabled) or getattr(new_user_doc, "user_type", None) == "Website User":
			frappe.throw(_("User pengganti harus user aktif."), frappe.ValidationError)
		_replacement_employee, new_sales_person = _resolve_identity(replacement_user)
	if (customer_names or route_plans) and not replacement_user:
		frappe.throw(
			_("User pengganti wajib diisi karena masih ada outlet atau Route Plan."),
			frappe.ValidationError,
		)
	if (customer_names or route_plans) and not new_sales_person:
		frappe.throw(
			_("User pengganti belum terhubung ke Employee dan Sales Person aktif."),
			frappe.ValidationError,
		)
	if new_sales_person and new_sales_person == old_sales_person:
		frappe.throw(
			_("Sales Person pengganti tidak boleh sama dengan Sales Person lama."),
			frappe.ValidationError,
		)
	already_done = (
		not cint(user_doc.enabled)
		and not customer_names
		and not route_plans
		and not frappe.db.count(
			"OAuth Bearer Token",
			{"user": user, "status": "Active", "client": "sfa-mobile"},
		)
	)
	if already_done:
		return {
			"user": user,
			"already_done": True,
			"offboarded": True,
			"employee": employee.name if employee else None,
			"sales_person": old_sales_person,
			"replacement_user": replacement_user,
			"replacement_sales_person": new_sales_person,
			"customers_transferred": 0,
			"route_plans_transferred": 0,
			"tokens_revoked": 0,
			"devices_revoked": 0,
			"receivables": receivables,
		}
	customers_transferred = 0
	route_plans_transferred = 0
	if customer_names:
		customers_transferred = _transfer_customers(
			customer_names, old_sales_person, new_sales_person
		)
	if route_plans:
		route_plans_transferred = _transfer_route_plans(
			route_plans, new_sales_person, replacement_user
		)
	tokens_revoked = revoke_mobile_tokens(user)
	devices = frappe.get_all(
		"SFA Device",
		filters={"user": user, "status": ["in", ["Active", "Pending"]]},
		pluck="name",
		limit=500,
	)
	for device in devices:
		frappe.db.set_value(
			"SFA Device",
			device,
			{
				"status": "Revoked",
				"revoked_at": now_datetime(),
			},
		)
	user_doc = frappe.get_doc("User", user)
	user_doc.enabled = 0
	user_doc.save()
	try:
		from frappe.sessions import clear_sessions

		clear_sessions(user=user, force=True)
	except Exception:
		pass
	comment = _(
		"Offboarding SFA: user dinonaktifkan. Token dicabut: {0}. Outlet dialihkan: {1}. "
		"Route Plan dialihkan: {2}. Pengganti: {3}. Alasan: {4}"
	).format(
		tokens_revoked,
		customers_transferred,
		route_plans_transferred,
		replacement_user or "-",
		reason or "-",
	)
	frappe.get_doc("User", user).add_comment("Comment", comment)
	return {
		"user": user,
		"already_done": False,
		"offboarded": True,
		"employee": employee.name if employee else None,
		"sales_person": old_sales_person,
		"replacement_user": replacement_user,
		"replacement_sales_person": new_sales_person,
		"customers_transferred": customers_transferred,
		"route_plans_transferred": route_plans_transferred,
		"tokens_revoked": tokens_revoked,
		"devices_revoked": len(devices),
		"receivables": receivables,
		"receivables_total": round(
			sum(flt(row["outstanding_amount"]) for row in receivables), 2
		),
	}
