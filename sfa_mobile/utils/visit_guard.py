import frappe
from frappe import _


def lock_user_visits(user):
	if not user:
		return
	frappe.db.sql("SELECT name FROM `tabUser` WHERE name = %s FOR UPDATE", (user,))


def find_active_visit(user, exclude_name=None):
	if not user:
		return None
	rows = frappe.db.sql(
		"""
		SELECT name, customer, customer_name
		FROM `tabStore Visit`
		WHERE user = %s
		  AND status = 'Checked In'
		  AND name != %s
		ORDER BY checkin_time DESC
		LIMIT 1
		FOR UPDATE
		""",
		(user, exclude_name or ""),
		as_dict=True,
	)
	return rows[0] if rows else None


def ensure_no_active_visit(user, exclude_name=None):
	lock_user_visits(user)
	active = find_active_visit(user, exclude_name=exclude_name)
	if active:
		frappe.throw(
			_(
				"Masih ada kunjungan berstatus Checked In: {0} ({1}). "
				"Lakukan check-out atau minta Sales Manager menutup kunjungan terlebih dahulu."
			).format(active.name, active.customer_name or active.customer),
			frappe.ValidationError,
		)
	return active
