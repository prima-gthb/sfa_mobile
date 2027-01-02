import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

SALES_PERSON_FIELD = "custom_sfa_sales_person"


def sales_person_field_available():
	return frappe.get_meta("Account").has_field(SALES_PERSON_FIELD)


def is_cash_mode(mode_of_payment):
	if not mode_of_payment:
		return False
	return (frappe.db.get_value("Mode of Payment", mode_of_payment, "type") or "").lower() == "cash"


def _cash_parent_account(company):
	default_cash = frappe.db.get_value("Company", company, "default_cash_account")
	if default_cash:
		account = frappe.db.get_value(
			"Account", default_cash, ["name", "is_group", "parent_account"], as_dict=True
		)
		if account:
			if cint(account.is_group):
				return account.name
			if account.parent_account:
				parent = frappe.db.get_value(
					"Account", account.parent_account, ["name", "is_group"], as_dict=True
				)
				if parent and cint(parent.is_group):
					return parent.name
	groups = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 1, "root_type": "Asset"},
		or_filters=[
			["account_name", "like", "%Kas%"],
			["account_name", "like", "%Cash%"],
		],
		fields=["name"],
		order_by="lft asc",
		limit=1,
	)
	if groups:
		return groups[0].name
	frappe.throw(
		_("Akun group Kas perusahaan {0} belum tersedia untuk membuat kas sales.").format(company),
		frappe.ValidationError,
	)


def ensure_sales_cash_account(company, sales_person):
	if not company or not sales_person:
		frappe.throw(_("Company dan Sales Person wajib diisi untuk akun kas sales."), frappe.ValidationError)
	if not sales_person_field_available():
		frappe.throw(
			_("Custom field {0} pada Account belum dimigrasikan.").format(SALES_PERSON_FIELD),
			frappe.ValidationError,
		)
	existing = frappe.get_all(
		"Account",
		filters={
			"company": company,
			SALES_PERSON_FIELD: sales_person,
			"is_group": 0,
			"disabled": 0,
		},
		fields=["name"],
		order_by="creation asc",
		limit=2,
	)
	if existing:
		if len(existing) > 1:
			frappe.throw(
				_(
					"Ada lebih dari satu akun kas untuk Sales Person {0} di perusahaan {1}: {2}."
				).format(sales_person, company, ", ".join(row.name for row in existing)),
				frappe.ValidationError,
			)
		return existing[0].name

	parent = _cash_parent_account(company)
	account_name = f"Kas TO - {sales_person}"
	company_abbr = frappe.get_cached_value("Company", company, "abbr")
	full_name = f"{account_name} - {company_abbr}" if company_abbr else account_name
	existing_named = frappe.db.get_value(
		"Account", {"company": company, "name": full_name}, "name"
	)
	if existing_named:
		frappe.throw(
			_("Akun {0} sudah ada tetapi belum ditandai Sales Person {1}.").format(
				existing_named, sales_person
			),
			frappe.ValidationError,
		)
	account_type = None
	options = frappe.get_meta("Account").get_field("account_type").options or ""
	if "Cash" in [row.strip() for row in options.splitlines()]:
		account_type = "Cash"
	payload = {
		"doctype": "Account",
		"account_name": account_name,
		"parent_account": parent,
		"company": company,
		"is_group": 0,
		"root_type": "Asset",
		"report_type": "Balance Sheet",
		"account_currency": frappe.get_cached_value("Company", company, "default_currency"),
		SALES_PERSON_FIELD: sales_person,
	}
	if account_type:
		payload["account_type"] = account_type
	try:
		doc = frappe.get_doc(payload)
		doc.flags.ignore_permissions = True
		doc.insert()
	except frappe.DuplicateEntryError:
		name = frappe.db.get_value(
			"Account",
			{"company": company, SALES_PERSON_FIELD: sales_person, "is_group": 0},
			"name",
		)
		if name:
			return name
		raise
	return doc.name


def _apply_filter_value(filters, fieldname, value):
	if value in (None, ""):
		return
	if isinstance(value, (list, tuple, set)):
		filters[fieldname] = ["in", list(value)]
	else:
		filters[fieldname] = value


def sales_cash_accounts(company=None, sales_person=None):
	if not sales_person_field_available():
		return []
	filters = {
		SALES_PERSON_FIELD: ["is", "set"],
		"is_group": 0,
		"disabled": 0,
	}
	_apply_filter_value(filters, "company", company)
	_apply_filter_value(filters, SALES_PERSON_FIELD, sales_person)
	rows = frappe.get_all(
		"Account",
		filters=filters,
		fields=["name", "company", "account_currency", SALES_PERSON_FIELD],
		order_by="name asc",
		limit=2000,
	)
	return [
		{
			"name": row.name,
			"company": row.company,
			"account_currency": row.account_currency,
			"sales_person": row.get(SALES_PERSON_FIELD),
		}
		for row in rows
	]


def sales_cash_account_for(account):
	if not account or not sales_person_field_available():
		return None
	return frappe.db.get_value("Account", account, SALES_PERSON_FIELD)


def cash_received_entries(company=None, from_date=None, to_date=None, sales_person=None):
	accounts = sales_cash_accounts(company=company, sales_person=sales_person)
	if not accounts:
		return [], {}
	by_account = {row["name"]: row for row in accounts}
	filters = {
		"docstatus": 1,
		"payment_type": "Receive",
		"party_type": "Customer",
		"paid_to": ["in", list(by_account)],
		"posting_date": ["<=", getdate(to_date or nowdate())],
	}
	_apply_filter_value(filters, "company", company)
	rows = frappe.get_all(
		"Payment Entry",
		filters=filters,
		fields=[
			"name",
			"posting_date",
			"paid_to",
			"party",
			"party_name",
			"mode_of_payment",
			"base_received_amount",
			"base_paid_amount",
			"custom_sfa_canvass_session",
		],
		order_by="posting_date asc, creation asc, name asc",
		limit=20000,
	)
	result = []
	for row in rows:
		if row.get("custom_sfa_canvass_session"):
			continue
		result.append(
			{
				"name": row.name,
				"posting_date": getdate(row.posting_date),
				"account": row.paid_to,
				"sales_person": by_account[row.paid_to]["sales_person"],
				"customer": row.party,
				"customer_name": row.party_name,
				"mode_of_payment": row.mode_of_payment,
				"amount": round(flt_amount(row.base_received_amount or row.base_paid_amount), 2),
			}
		)
	return result, by_account


def cash_deposit_entries(company=None, to_date=None, sales_person=None):
	accounts = sales_cash_accounts(company=company, sales_person=sales_person)
	if not accounts:
		return [], {}
	by_account = {row["name"]: row for row in accounts}
	filters = {
		"docstatus": 1,
		"payment_type": "Internal Transfer",
		"paid_from": ["in", list(by_account)],
		"posting_date": ["<=", getdate(to_date or nowdate())],
	}
	_apply_filter_value(filters, "company", company)
	rows = frappe.get_all(
		"Payment Entry",
		filters=filters,
		fields=[
			"name",
			"posting_date",
			"paid_from",
			"paid_to",
			"base_paid_amount",
			"base_received_amount",
			"reference_no",
		],
		order_by="posting_date asc, creation asc, name asc",
		limit=20000,
	)
	result = []
	for row in rows:
		result.append(
			{
				"name": row.name,
				"posting_date": getdate(row.posting_date),
				"account": row.paid_from,
				"sales_person": by_account[row.paid_from]["sales_person"],
				"destination": row.paid_to,
				"reference_no": row.reference_no,
				"amount": round(flt_amount(row.base_paid_amount or row.base_received_amount), 2),
			}
		)
	return result, by_account


def flt_amount(value):
	return flt(value)


def date_range(from_date, to_date):
	from frappe.utils import add_days

	start = getdate(from_date or nowdate())
	end = getdate(to_date or nowdate())
	if end < start:
		frappe.throw(_("Tanggal akhir tidak boleh sebelum tanggal awal."), frappe.ValidationError)
	if (end - start).days > 366:
		frappe.throw(_("Rentang laporan maksimal 366 hari."), frappe.ValidationError)
	dates = []
	current = start
	while current <= end:
		dates.append(current)
		current = add_days(current, 1)
	return start, end, dates
