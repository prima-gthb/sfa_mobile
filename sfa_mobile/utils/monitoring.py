"""Metrik monitoring anti-fraud SFA (server-side, Desk/Insights only)."""
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, flt, get_first_day, get_last_day, getdate, nowdate

from sfa_mobile.utils.context import require_roles
from sfa_mobile.utils.supervision import resolve_period, resolve_scope_sales_persons

MONITORING_ROLES = (
	"Sales Manager",
	"Accounts Manager",
	"Accounts User",
	"Stock Manager",
	"System Manager",
)
UNRESTRICTED_MONITORING_ROLES = {
	"System Manager",
	"Accounts Manager",
	"Accounts User",
	"Stock Manager",
}

METRIC_DEFINITIONS = (
	{
		"key": "returns_by_sales",
		"title": "Retur per Sales",
		"description": "Jumlah dan nilai nota kredit retur per Sales Person pada periode.",
	},
	{
		"key": "visits_outside_radius",
		"title": "Kunjungan Luar Radius",
		"description": "Kunjungan yang tercatat di luar radius atau ditandai outside_radius.",
	},
	{
		"key": "month_end_orders_vs_early_returns",
		"title": "Order Akhir Bulan vs Retur Awal Bulan",
		"description": "Nilai order 3 hari terakhir bulan dibanding retur 7 hari pertama bulan berikutnya.",
	},
	{
		"key": "new_outlets_without_repeat",
		"title": "Outlet Baru Tanpa Repeat Order",
		"description": "Outlet yang dibuat pada periode dan belum memiliki lebih dari satu order.",
	},
	{
		"key": "receivable_aging_by_sales",
		"title": "Aging Piutang per Sales",
		"description": "Saldo piutang belum lunas dikelompokkan umur jatuh tempo per Sales Person.",
	},
	{
		"key": "deposit_variance",
		"title": "Selisih Setoran",
		"description": "Sesi canvass tertutup dengan selisih antara kas seharusnya dan setoran.",
	},
	{
		"key": "split_invoice",
		"title": "Pisah Nota",
		"description": "Order yang ditandai sebagai indikasi pemecahan nota customer.",
	},
)

METRIC_KEYS = tuple(metric["key"] for metric in METRIC_DEFINITIONS)

RETURNS_SQL = """
select
    coalesce(st.sales_person, '') as sales_person,
    count(distinct si.name) as return_count,
    sum(abs(coalesce(si.base_grand_total, si.grand_total, 0))) as return_amount
from `tabSales Invoice` si
left join `tabSales Team` st
    on st.parent = si.name
    and st.parenttype = 'Sales Invoice'
    and st.parentfield = 'sales_team'
where si.docstatus = 1
  and si.is_return = 1
  and si.posting_date between {from_date} and {to_date}
  {filter}
group by coalesce(st.sales_person, '')
order by return_amount desc
"""

VISITS_OUTSIDE_RADIUS_SQL = """
select
    coalesce(sv.sales_person, '') as sales_person,
    count(*) as outside_radius_count,
    max(sv.checkin_time) as last_visit_time
from `tabStore Visit` sv
where sv.status != 'Cancelled'
  and date(sv.checkin_time) between {from_date} and {to_date}
  and (
      sv.geo_status = 'Outside Radius'
      or coalesce(sv.review_reasons, '') like '%outside_radius%'
  )
  {filter}
group by coalesce(sv.sales_person, '')
order by outside_radius_count desc
"""

MONTH_END_SQL = """
select
    x.sales_person,
    x.period_month,
    sum(x.month_end_order_amount) as month_end_order_amount,
    sum(x.early_return_amount) as early_return_amount,
    case
        when sum(x.month_end_order_amount) > 0
        then round(sum(x.early_return_amount) / sum(x.month_end_order_amount) * 100, 2)
        else 0
    end as return_ratio_pct
from (
    select
        coalesce(st.sales_person, '') as sales_person,
        concat(year(so.transaction_date), '-', lpad(month(so.transaction_date), 2, '0')) as period_month,
        sum(coalesce(so.base_grand_total, so.grand_total, 0)) as month_end_order_amount,
        0 as early_return_amount
    from `tabSales Order` so
    left join `tabSales Team` st
        on st.parent = so.name
        and st.parenttype = 'Sales Order'
        and st.parentfield = 'sales_team'
    where so.docstatus = 1
      and so.transaction_date between {from_date} and {to_date}
      and datediff(last_day(so.transaction_date), so.transaction_date) < 3
      {order_filter}
    group by
        coalesce(st.sales_person, ''),
        concat(year(so.transaction_date), '-', lpad(month(so.transaction_date), 2, '0'))
    union all
    select
        coalesce(st.sales_person, '') as sales_person,
        concat(
            year(date_sub(si.posting_date, interval 1 month)),
            '-',
            lpad(month(date_sub(si.posting_date, interval 1 month)), 2, '0')
        ) as period_month,
        0 as month_end_order_amount,
        sum(abs(coalesce(si.base_grand_total, si.grand_total, 0))) as early_return_amount
    from `tabSales Invoice` si
    left join `tabSales Team` st
        on st.parent = si.name
        and st.parenttype = 'Sales Invoice'
        and st.parentfield = 'sales_team'
    where si.docstatus = 1
      and si.is_return = 1
      and si.posting_date between {from_date} and date_add({to_date}, interval 7 day)
      and day(si.posting_date) <= 7
      {return_filter}
    group by
        coalesce(st.sales_person, ''),
        concat(
            year(date_sub(si.posting_date, interval 1 month)),
            '-',
            lpad(month(date_sub(si.posting_date, interval 1 month)), 2, '0')
        )
) x
group by x.sales_person, x.period_month
order by x.period_month desc, x.sales_person asc
"""

NEW_OUTLETS_SQL = """
select
    c.name as customer,
    c.customer_name,
    date(c.creation) as created_on,
    coalesce((
        select st.sales_person
        from `tabSales Team` st
        where st.parent = c.name
          and st.parenttype = 'Customer'
          and st.parentfield = 'sales_team'
        order by st.idx asc
        limit 1
    ), '') as sales_person,
    count(distinct so.name) as order_count,
    max(so.transaction_date) as last_order_date
from `tabCustomer` c
left join `tabSales Order` so
    on so.customer = c.name
    and so.docstatus = 1
    and so.transaction_date <= {to_date}
where c.disabled = 0
  and date(c.creation) between {from_date} and {to_date}
  {filter}
group by c.name, c.customer_name, c.creation
having count(distinct so.name) <= 1
order by c.creation desc
limit 500
"""

AGING_SQL = """
select
    coalesce(st.sales_person, '') as sales_person,
    sum(coalesce(si.outstanding_amount, 0)) as total_outstanding,
    sum(case
        when datediff({to_date}, coalesce(si.due_date, si.posting_date)) <= 0
        then coalesce(si.outstanding_amount, 0) else 0 end) as current_amount,
    sum(case
        when datediff({to_date}, coalesce(si.due_date, si.posting_date)) between 1 and 30
        then coalesce(si.outstanding_amount, 0) else 0 end) as days_1_30,
    sum(case
        when datediff({to_date}, coalesce(si.due_date, si.posting_date)) between 31 and 60
        then coalesce(si.outstanding_amount, 0) else 0 end) as days_31_60,
    sum(case
        when datediff({to_date}, coalesce(si.due_date, si.posting_date)) between 61 and 90
        then coalesce(si.outstanding_amount, 0) else 0 end) as days_61_90,
    sum(case
        when datediff({to_date}, coalesce(si.due_date, si.posting_date)) > 90
        then coalesce(si.outstanding_amount, 0) else 0 end) as days_over_90
from `tabSales Invoice` si
left join `tabSales Team` st
    on st.parent = si.name
    and st.parenttype = 'Sales Invoice'
    and st.parentfield = 'sales_team'
where si.docstatus = 1
  and si.is_return = 0
  and coalesce(si.outstanding_amount, 0) > 0
  and si.posting_date <= {to_date}
  {filter}
group by coalesce(st.sales_person, '')
order by total_outstanding desc
"""

DEPOSIT_VARIANCE_SQL = """
select
    coalesce(cs.sales_person, '') as sales_person,
    count(*) as session_count,
    sum(coalesce(cs.cash_expected, 0)) as cash_expected,
    sum(coalesce(cs.deposited_amount, 0)) as deposited_amount,
    sum(coalesce(cs.variance_amount, 0)) as variance_amount,
    sum(abs(coalesce(cs.variance_amount, 0))) as abs_variance_amount
from `tabCanvass Session` cs
where cs.status in ('Closed', 'Reconciled')
  and cs.session_date between {from_date} and {to_date}
  and abs(coalesce(cs.variance_amount, 0)) > 0.01
  {filter}
group by coalesce(cs.sales_person, '')
order by abs_variance_amount desc
"""

SPLIT_INVOICE_SQL = """
select
    coalesce(st.sales_person, '') as sales_person,
    so.customer,
    so.customer_name,
    count(*) as flagged_order_count,
    sum(coalesce(so.base_grand_total, so.grand_total, 0)) as flagged_order_amount,
    max(coalesce(so.custom_sfa_split_invoice_total, 0)) as max_combined_total,
    max(coalesce(so.custom_sfa_split_invoice_count, 0)) as max_order_count
from `tabSales Order` so
left join `tabSales Team` st
    on st.parent = so.name
    and st.parenttype = 'Sales Order'
    and st.parentfield = 'sales_team'
where so.docstatus in (0, 1)
  and so.transaction_date between {from_date} and {to_date}
  and coalesce(so.custom_sfa_split_invoice_flag, 0) = 1
  {filter}
group by coalesce(st.sales_person, ''), so.customer, so.customer_name
order by flagged_order_amount desc
"""

METRIC_SQL = {
	"returns_by_sales": RETURNS_SQL,
	"visits_outside_radius": VISITS_OUTSIDE_RADIUS_SQL,
	"month_end_orders_vs_early_returns": MONTH_END_SQL,
	"new_outlets_without_repeat": NEW_OUTLETS_SQL,
	"receivable_aging_by_sales": AGING_SQL,
	"deposit_variance": DEPOSIT_VARIANCE_SQL,
	"split_invoice": SPLIT_INVOICE_SQL,
}

# Query Insights memakai jendela 30 hari terakhir yang dihitung di database.
INSIGHTS_FROM_DATE = "date_sub(curdate(), interval 30 day)"
INSIGHTS_TO_DATE = "curdate()"


def _escape_list(values):
	return ", ".join(frappe.db.escape(str(value)) for value in values)


def resolve_monitoring_scope(sales_person=None, user=None):
	"""Sales Manager dibatasi User Permission; role keuangan/gudang melihat semua."""
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or roles & UNRESTRICTED_MONITORING_ROLES:
		if sales_person:
			if not frappe.db.exists("Sales Person", sales_person):
				frappe.throw(_("Sales Person tidak ditemukan."), frappe.DoesNotExistError)
			if cint(frappe.db.get_value("Sales Person", sales_person, "is_group")):
				frappe.throw(
					_("Sales Person harus berupa leaf."), frappe.ValidationError
				)
			return {"names": [sales_person], "restricted": False}
		return {"names": None, "restricted": False}
	scope = resolve_scope_sales_persons(sales_person, user=user)
	return {
		"names": scope["names"],
		"rows": scope["rows"],
		"restricted": True,
	}


def _filter_context(filters):
	filters = filters or {}
	return {
		"company": filters.get("company") or None,
		"names": filters.get("names"),
	}


def _conditions(alias, ctx, sales_alias=None, include_company=True):
	parts = []
	if include_company and ctx.get("company"):
		parts.append(f"{alias}.company = {frappe.db.escape(str(ctx['company']))}")
	names = ctx.get("names")
	if names is not None:
		sales_column = f"{sales_alias or alias}.sales_person"
		if not names:
			parts.append("1 = 0")
		else:
			parts.append(f"{sales_column} in ({_escape_list(names)})")
	return " and " + " and ".join(parts) if parts else ""


def _customer_scope_condition(ctx):
	parts = []
	if ctx.get("company"):
		# Customer tidak punya kolom company; tidak ada filter company langsung.
		pass
	names = ctx.get("names")
	if names is not None:
		if not names:
			parts.append("1 = 0")
		else:
			parts.append(
				"c.name in (select ts.parent from `tabSales Team` ts "
				"where ts.parenttype = 'Customer' and ts.parentfield = 'sales_team' "
				f"and ts.sales_person in ({_escape_list(names)}))"
			)
	return " and " + " and ".join(parts) if parts else ""


def build_metric_sql(metric_key, from_date_expr, to_date_expr, filters=None, raw_dates=False):
	if metric_key not in METRIC_SQL:
		frappe.throw(_("Metrik {0} tidak dikenali.").format(metric_key), frappe.ValidationError)
	ctx = _filter_context(filters)
	if raw_dates:
		from_expr = from_date_expr
		to_expr = to_date_expr
	else:
		from_expr = frappe.db.escape(str(getdate(from_date_expr)))
		to_expr = frappe.db.escape(str(getdate(to_date_expr)))

	kwargs = {
		"from_date": from_expr,
		"to_date": to_expr,
	}
	if metric_key == "returns_by_sales":
		kwargs["filter"] = _conditions("si", ctx, sales_alias="st")
	elif metric_key == "visits_outside_radius":
		kwargs["filter"] = _conditions("sv", ctx)
	elif metric_key == "month_end_orders_vs_early_returns":
		kwargs["order_filter"] = _conditions("so", ctx, sales_alias="st")
		kwargs["return_filter"] = _conditions("si", ctx, sales_alias="st")
	elif metric_key == "new_outlets_without_repeat":
		kwargs["filter"] = _customer_scope_condition(ctx)
	elif metric_key == "receivable_aging_by_sales":
		kwargs["filter"] = _conditions("si", ctx, sales_alias="st")
	elif metric_key == "deposit_variance":
		kwargs["filter"] = _conditions("cs", ctx)
	elif metric_key == "split_invoice":
		kwargs["filter"] = _conditions("so", ctx, sales_alias="st")
	return METRIC_SQL[metric_key].format(**kwargs)


def insights_sql(metric_key):
	return build_metric_sql(
		metric_key,
		INSIGHTS_FROM_DATE,
		INSIGHTS_TO_DATE,
		filters={"names": None, "company": None},
		raw_dates=True,
	)


def _plain_value(value):
	if isinstance(value, Decimal):
		if value == value.to_integral_value():
			return int(value)
		return float(value)
	return value


def _plain_rows(rows):
	return [
		{key: _plain_value(value) for key, value in (row or {}).items()}
		for row in (rows or [])
	]


def _resolve_filters(from_date=None, to_date=None, filters=None):
	filters = dict(filters or {})
	period = filters.get("period") or "month"
	resolved = resolve_period(period, from_date, to_date)
	return resolved, filters


def get_metric(metric_key, from_date=None, to_date=None, filters=None):
	if metric_key not in METRIC_SQL:
		frappe.throw(_("Metrik {0} tidak dikenali.").format(metric_key), frappe.ValidationError)
	resolved, filters = _resolve_filters(from_date, to_date, filters)
	scope = filters.get("scope")
	if scope is None:
		raise ValueError("Monitoring scope must be resolved before querying.")
	ctx = {
		"company": filters.get("company") or None,
		"names": scope.get("names"),
	}
	sql = build_metric_sql(
		metric_key, resolved["from_date"], resolved["to_date"], filters=ctx
	)
	rows = frappe.db.sql(sql, as_dict=True)
	return {
		"key": metric_key,
		"period": str(resolved["period"]),
		"from_date": str(resolved["from_date"]),
		"to_date": str(resolved["to_date"]),
		"rows": _plain_rows(rows),
	}


def get_snapshot(
	period="month",
	from_date=None,
	to_date=None,
	sales_person=None,
	company=None,
	user=None,
):
	require_roles(MONITORING_ROLES)
	scope = resolve_monitoring_scope(sales_person, user=user)
	resolved = resolve_period(period, from_date, to_date)
	filters = {"company": company, "scope": scope}
	result = {}
	for metric in METRIC_DEFINITIONS:
		data = get_metric(
			metric["key"], resolved["from_date"], resolved["to_date"], filters=filters
		)
		result[metric["key"]] = data["rows"]
	return {
		"period": str(resolved["period"]),
		"from_date": str(resolved["from_date"]),
		"to_date": str(resolved["to_date"]),
		"company": company,
		"scope_sales_persons": scope.get("names"),
		"metrics": result,
		"definitions": [dict(item) for item in METRIC_DEFINITIONS],
	}


def get_metric_data(
	metric_key,
	period="month",
	from_date=None,
	to_date=None,
	sales_person=None,
	company=None,
	user=None,
):
	require_roles(MONITORING_ROLES)
	scope = resolve_monitoring_scope(sales_person, user=user)
	resolved = resolve_period(period, from_date, to_date)
	filters = {"company": company, "scope": scope}
	data = get_metric(
		metric_key, resolved["from_date"], resolved["to_date"], filters=filters
	)
	data["period"] = str(resolved["period"])
	definitions = {item["key"]: item for item in METRIC_DEFINITIONS}
	data.update(
		{
			"company": company,
			"scope_sales_persons": scope.get("names"),
			"title": definitions.get(metric_key, {}).get("title", metric_key),
			"description": definitions.get(metric_key, {}).get("description"),
		}
	)
	return data


def default_period_bounds():
	ref = getdate(nowdate())
	return get_first_day(ref), get_last_day(ref)


def total_for(rows, field):
	return sum(flt((row or {}).get(field)) for row in (rows or []))
