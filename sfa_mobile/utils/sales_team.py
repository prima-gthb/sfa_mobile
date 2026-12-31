import frappe

SALES_TEAM_DOCTYPES = ("Customer", "Sales Order", "Sales Invoice")


def _chunks(values, size=500):
	values = list(values)
	for index in range(0, len(values), size):
		yield values[index : index + size]


def primary_sales_person_from_rows(rows):
	for row in rows or []:
		sales_person = row.get("sales_person")
		if sales_person:
			return sales_person
	return None


def get_sales_person(doc):
	"""Return the primary Sales Person from Sales Team or a legacy link field."""
	if not doc:
		return None
	if isinstance(doc, dict):
		sales_person = primary_sales_person_from_rows(doc.get("sales_team"))
		if sales_person:
			return sales_person
		return doc.get("sales_person") or doc.get("custom_sfa_sales_person")

	meta = getattr(doc, "meta", None)
	if meta:
		if meta.has_field("sales_team"):
			sales_person = primary_sales_person_from_rows(doc.get("sales_team"))
			if sales_person:
				return sales_person
		if meta.has_field("custom_sfa_sales_person"):
			sales_person = doc.get("custom_sfa_sales_person")
			if sales_person:
				return sales_person
	return doc.get("sales_person")


def get_sales_person_map(doctype, names):
	names = sorted({name for name in (names or []) if name})
	if not names:
		return {}
	result = {}
	meta = frappe.get_meta(doctype)
	if meta.has_field("sales_team"):
		for chunk in _chunks(names):
			rows = frappe.get_all(
				"Sales Team",
				filters={"parenttype": doctype, "parent": ["in", chunk]},
				fields=["parent", "sales_person", "idx"],
				order_by="parent asc, idx asc",
				limit=len(chunk) * 20 + 100,
			)
			for row in rows:
				if row.sales_person:
					result.setdefault(row.parent, row.sales_person)
	if meta.has_field("custom_sfa_sales_person"):
		missing = [name for name in names if name not in result]
		for chunk in _chunks(missing):
			rows = frappe.get_all(
				doctype,
				filters={"name": ["in", chunk], "custom_sfa_sales_person": ["is", "set"]},
				fields=["name", "custom_sfa_sales_person"],
				limit=len(chunk),
			)
			for row in rows:
				result[row.name] = row.custom_sfa_sales_person
	return result


def get_sales_person_for_name(doctype, name):
	if not name:
		return None
	return get_sales_person_map(doctype, [name]).get(name)


def get_customer_sales_person(customer):
	if not customer:
		return None
	return get_sales_person_map("Customer", [customer]).get(customer)


def get_customer_sales_person_map(customers):
	return get_sales_person_map("Customer", customers)


def attach_sales_person(doctype, rows, customer_fallback=False):
	if not rows:
		return rows
	names = [row.get("name") for row in rows if row.get("name")]
	sales_person_map = get_sales_person_map(doctype, names)
	customer_map = {}
	if customer_fallback:
		customers = [row.get("customer") or row.get("party") for row in rows]
		customer_map = get_customer_sales_person_map(customers)
	for row in rows:
		sales_person = sales_person_map.get(row.get("name"))
		if not sales_person and customer_fallback:
			sales_person = customer_map.get(row.get("customer") or row.get("party"))
		row["sales_person"] = sales_person
	return rows


def parents_for_sales_persons(doctype, sales_persons, limit=50000):
	sales_persons = sorted({value for value in (sales_persons or []) if value})
	if not sales_persons:
		return []
	meta = frappe.get_meta(doctype)
	parents = set()
	if meta.has_field("sales_team"):
		rows = frappe.get_all(
			"Sales Team",
			filters={"parenttype": doctype, "sales_person": ["in", sales_persons]},
			pluck="parent",
			limit=limit,
		)
		parents.update(row for row in rows if row)
	if meta.has_field("custom_sfa_sales_person"):
		rows = frappe.get_all(
			doctype,
			filters={"custom_sfa_sales_person": ["in", sales_persons]},
			pluck="name",
			limit=limit,
		)
		parents.update(row for row in rows if row)
	return sorted(parents)


def customers_for_sales_person(sales_person):
	return parents_for_sales_persons("Customer", [sales_person])


def scoped_name_filter(names):
	return ["in", list(names)] if names else ["in", [""]]


def sales_team_row(sales_person, allocated_percentage=100):
	return {
		"sales_person": sales_person,
		"allocated_percentage": allocated_percentage,
	}


def _applicable_sales_person_docs(user, doctype):
	if not user or user in ("Administrator", "Guest"):
		return []
	permissions = frappe.permissions.get_user_permissions(user).get("Sales Person") or []
	allowed = []
	for permission in permissions:
		applicable_for = (
			permission.get("applicable_for")
			if isinstance(permission, dict)
			else getattr(permission, "applicable_for", None)
		)
		if applicable_for and applicable_for != doctype:
			continue
		doc_name = (
			permission.get("doc")
			if isinstance(permission, dict)
			else getattr(permission, "doc", None)
		)
		if doc_name:
			allowed.append(doc_name)
	return allowed


def sales_team_permission_query(user, doctype=None):
	doctype = doctype or getattr(frappe.local, "doctype", None)
	if not doctype or not frappe.get_meta(doctype).has_field("sales_team"):
		return ""
	allowed = _applicable_sales_person_docs(user, doctype)
	if not allowed:
		return ""
	escaped = ", ".join(frappe.db.escape(value) for value in allowed)
	return (
		"exists (select 1 from `tabSales Team` st "
		f"where st.parent = `tab{doctype}`.`name` "
		f"and st.parenttype = {frappe.db.escape(doctype)} "
		f"and st.sales_person in ({escaped}))"
	)


def sales_team_has_permission(doc, ptype=None, user=None, debug=False):
	if not doc:
		return True
	doctype = doc.get("doctype")
	if not doctype or user in ("Administrator", "Guest"):
		return True
	if not frappe.get_meta(doctype).has_field("sales_team"):
		return True
	allowed = _applicable_sales_person_docs(user, doctype)
	if not allowed:
		return True
	sales_persons = [
		row.get("sales_person")
		for row in doc.get("sales_team") or []
		if row.get("sales_person")
	]
	if not sales_persons:
		return False
	return all(sales_person in allowed for sales_person in sales_persons)
