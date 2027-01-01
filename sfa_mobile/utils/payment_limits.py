from collections import defaultdict, deque

import frappe
from frappe import _
from frappe.utils import flt

PAYMENT_EXCEEDS_AVAILABLE_CODE = "payment_exceeds_available"


class PaymentExceedsAvailableError(frappe.ValidationError):
	error_code = PAYMENT_EXCEEDS_AVAILABLE_CODE


def lock_invoices(invoice_names):
	names = sorted({name for name in invoice_names if name})
	if not names:
		return
	placeholders = ", ".join(["%s"] * len(names))
	frappe.db.sql(
		f"SELECT name FROM `tabSales Invoice` WHERE name IN ({placeholders}) ORDER BY name FOR UPDATE",
		tuple(names),
	)


def draft_allocations(invoice_names, exclude_payment=None, exclude_uuid=None, lock=False):
	names = sorted({name for name in invoice_names if name})
	if not names:
		return {}
	placeholders = ", ".join(["%s"] * len(names))
	conditions = [
		"pr.parenttype = 'Payment Entry'",
		"pr.reference_doctype = 'Sales Invoice'",
		f"pr.reference_name IN ({placeholders})",
		"pe.docstatus = 0",
		"pe.payment_type = 'Receive'",
		"IFNULL(pe.party_type, '') = 'Customer'",
	]
	params = list(names)
	if exclude_payment:
		conditions.append("pe.name != %s")
		params.append(exclude_payment)
	if exclude_uuid:
		conditions.append("IFNULL(pe.custom_sfa_uuid, '') != %s")
		params.append(str(exclude_uuid))
	suffix = " FOR UPDATE" if lock else ""
	rows = frappe.db.sql(
		f"""
		SELECT pr.reference_name, pr.allocated_amount
		FROM `tabPayment Entry Reference` pr
		INNER JOIN `tabPayment Entry` pe ON pe.name = pr.parent
		WHERE {" AND ".join(conditions)}
		{suffix}
		""",
		tuple(params),
		as_dict=True,
	)
	allocated = defaultdict(float)
	for row in rows:
		allocated[row.reference_name] += flt(row.allocated_amount)
	return {name: round(allocated.get(name, 0.0), 2) for name in names}


def invoice_limits(invoice_names, exclude_payment=None, exclude_uuid=None, lock=False):
	names = sorted({name for name in invoice_names if name})
	if not names:
		return {}
	placeholders = ", ".join(["%s"] * len(names))
	if lock:
		lock_invoices(names)
	rows = frappe.db.sql(
		f"SELECT name, outstanding_amount FROM `tabSales Invoice` WHERE name IN ({placeholders})"
		+ (" FOR UPDATE" if lock else ""),
		tuple(names),
		as_dict=True,
	)
	outstanding = {row.name: flt(row.outstanding_amount) for row in rows}
	pending = draft_allocations(
		names,
		exclude_payment=exclude_payment,
		exclude_uuid=exclude_uuid,
		lock=lock,
	)
	result = {}
	for name in names:
		outstanding_amount = round(outstanding.get(name, 0.0), 2)
		pending_amount = round(pending.get(name, 0.0), 2)
		result[name] = {
			"outstanding_amount": outstanding_amount,
			"pending_confirmation_amount": pending_amount,
			"available_amount": round(max(0.0, outstanding_amount - pending_amount), 2),
		}
	return result


def attach_payment_limits(rows, name_field="name"):
	names = []
	for row in rows or []:
		name = row.get(name_field) if isinstance(row, dict) else row.get(name_field)
		if name:
			names.append(name)
	if not names:
		return rows
	pending_map = draft_allocations(names)
	for row in rows or []:
		name = row.get(name_field)
		if not name:
			continue
		outstanding = flt(row.get("outstanding_amount"))
		pending = round(pending_map.get(name, 0.0), 2)
		row["pending_confirmation_amount"] = pending
		row["available_amount"] = round(max(0.0, outstanding - pending), 2)
	return rows


def _limit_message(invoice_name, limit):
	return _(
		"Jumlah pembayaran untuk {0} melebihi sisa yang dapat dibayar. "
		"Outstanding {1}, menunggu konfirmasi {2}, sisa {3}."
	).format(
		invoice_name,
		limit.get("outstanding_amount", 0),
		limit.get("pending_confirmation_amount", 0),
		limit.get("available_amount", 0),
	)


def validate_reference_limits(
	invoice_names,
	references,
	current_payment=None,
	exclude_uuid=None,
	lock=True,
):
	names = []
	for invoice in invoice_names or []:
		name = invoice.get("name") if isinstance(invoice, dict) else getattr(invoice, "name", invoice)
		if name:
			names.append(name)
	names = sorted(set(names))
	if not names:
		return {}
	limits = invoice_limits(
		names,
		exclude_payment=current_payment,
		exclude_uuid=exclude_uuid,
		lock=lock,
	)
	allocated = defaultdict(float)
	for row in references or []:
		reference_name = row.get("reference_name") if isinstance(row, dict) else row.reference_name
		amount = row.get("allocated_amount") if isinstance(row, dict) else row.allocated_amount
		if not reference_name:
			continue
		allocated[reference_name] += flt(amount)
	for reference_name, amount in allocated.items():
		limit = limits.get(reference_name)
		if not limit:
			continue
		if flt(amount) > flt(limit.get("available_amount")) + 0.005:
			frappe.throw(_limit_message(reference_name, limit), PaymentExceedsAvailableError)
	return limits


def _payment_reference_rows(doc):
	rows = []
	for row in doc.get("references") or []:
		if row.get("reference_doctype") != "Sales Invoice":
			continue
		if flt(row.get("allocated_amount")) <= 0:
			continue
		rows.append(
			{
				"reference_name": row.get("reference_name"),
				"allocated_amount": flt(row.get("allocated_amount")),
			}
		)
	return rows


def validate_payment_entry_limits(doc):
	if doc.get("payment_type") != "Receive" or doc.get("party_type") != "Customer":
		return
	if doc.get("is_internal_transfer"):
		return
	if doc.get("docstatus") == 2:
		return
	action = getattr(doc, "_action", None)
	if action not in ("save", "submit"):
		return
	if doc.flags.get("ignore_sfa_payment_limit"):
		return
	references = _payment_reference_rows(doc)
	if not references:
		return
	validate_reference_limits(
		[row["reference_name"] for row in references],
		references,
		current_payment=doc.name if doc.name and not doc.is_new() else None,
		exclude_uuid=doc.get("custom_sfa_uuid"),
		lock=True,
	)


def build_daily_summary(receipts, deposits, dates, from_date, to_date):
	by_sales = defaultdict(lambda: {"receipts": [], "deposits": []})
	for row in receipts:
		by_sales[row["sales_person"]]["receipts"].append(row)
	for row in deposits:
		by_sales[row["sales_person"]]["deposits"].append(row)
	result = []
	for sales_person in sorted(by_sales):
		receipts_rows = sorted(
			by_sales[sales_person]["receipts"],
			key=lambda row: (row["posting_date"], row["name"]),
		)
		deposit_rows = sorted(
			by_sales[sales_person]["deposits"],
			key=lambda row: (row["posting_date"], row["name"]),
		)
		queue = deque()
		receipt_idx = 0
		deposit_idx = 0
		balance = 0.0

		def apply_until(day):
			nonlocal receipt_idx, deposit_idx, balance
			while receipt_idx < len(receipts_rows) and receipts_rows[receipt_idx]["posting_date"] <= day:
				row = receipts_rows[receipt_idx]
				amount = flt(row["amount"])
				balance += amount
				queue.append(
					{
						"date": row["posting_date"],
						"name": row["name"],
						"remaining": amount,
						"customer": row.get("customer_name") or row.get("customer"),
					}
				)
				receipt_idx += 1
			while deposit_idx < len(deposit_rows) and deposit_rows[deposit_idx]["posting_date"] <= day:
				row = deposit_rows[deposit_idx]
				remaining_deposit = flt(row["amount"])
				balance -= remaining_deposit
				while remaining_deposit > 0.0001 and queue:
					front = queue[0]
					if front["remaining"] <= remaining_deposit + 0.0001:
						remaining_deposit -= front["remaining"]
						queue.popleft()
					else:
						front["remaining"] -= remaining_deposit
						remaining_deposit = 0
				deposit_idx += 1

		from frappe.utils import add_days

		activity_dates = {
			row["posting_date"]
			for row in receipts_rows + deposit_rows
			if from_date <= row["posting_date"] <= to_date
		}
		apply_until(add_days(from_date, -1))
		for day in dates:
			opening_balance = round(balance, 2)
			apply_until(day)
			day_received = round(
				sum(
					flt(row["amount"])
					for row in receipts_rows
					if row["posting_date"] == day
				),
				2,
			)
			day_deposited = round(
				sum(
					flt(row["amount"])
					for row in deposit_rows
					if row["posting_date"] == day
				),
				2,
			)
			closing_balance = round(balance, 2)
			if day not in activity_dates and not (
				day == to_date and abs(closing_balance) > 0.005
			):
				continue
			oldest = queue[0] if queue else None
			age_days = (day - oldest["date"]).days if oldest else 0
			entry_names = sorted(
				[
					row["name"]
					for row in receipts_rows + deposit_rows
					if row["posting_date"] == day
				]
			)
			result.append(
				{
					"date": day,
					"sales_person": sales_person,
					"cash_account": (
						receipts_rows[0]["account"]
						if receipts_rows
						else (deposit_rows[0]["account"] if deposit_rows else None)
					),
					"opening_balance": opening_balance,
					"cash_received": day_received,
					"deposited": day_deposited,
					"not_deposited": closing_balance,
					"oldest_receipt_date": oldest["date"] if oldest else None,
					"age_days": age_days,
					"payment_entries": ", ".join(entry_names),
				}
			)
	return result
