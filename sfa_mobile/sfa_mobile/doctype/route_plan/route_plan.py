import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate

DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def day_name(dt):
	return DAYS[getdate(dt).weekday()]


def week_of_month(dt):
	return min(4, ((getdate(dt).day - 1) // 7) + 1)


class RoutePlan(Document):
	def validate(self):
		if not self.company:
			frappe.throw(_("company wajib diisi."), frappe.ValidationError)
		if not self.sales_person:
			frappe.throw(_("sales_person wajib diisi."), frappe.ValidationError)
		if not self.week_start_date:
			frappe.throw(_("week_start_date wajib diisi."), frappe.ValidationError)
		self.week_start_date = getdate(self.week_start_date)
		self.week_end_date = getdate(self.week_end_date) if self.week_end_date else add_days(self.week_start_date, 6)
		if self.week_end_date < self.week_start_date:
			frappe.throw(_("week_end_date tidak boleh sebelum week_start_date."), frappe.ValidationError)
		if self.week_end_date > add_days(self.week_start_date, 6):
			frappe.throw(_("Rentang Route Plan maksimal 7 hari."), frappe.ValidationError)
		self.week_of_month = cint(self.week_of_month) or week_of_month(self.week_start_date)
		if not (1 <= cint(self.week_of_month) <= 4):
			frappe.throw(_("week_of_month harus 1–4."), frappe.ValidationError)
		if not self.stops:
			frappe.throw(_("Route Plan harus memiliki minimal 1 stop."), frappe.ValidationError)
		self._validate_stops()
		self.total_outlets = len(self.stops)
		self.total_distance_km = round(sum(flt(stop.distance_from_prev_km) for stop in self.stops), 3)

	def _validate_stops(self):
		seen = set()
		for stop in self.stops:
			if not stop.visit_date:
				frappe.throw(_("visit_date wajib diisi untuk setiap stop."), frappe.ValidationError)
			stop.visit_date = getdate(stop.visit_date)
			if not (self.week_start_date <= stop.visit_date <= self.week_end_date):
				frappe.throw(
					_("visit_date stop {0} di luar rentang minggu rute.").format(stop.idx),
					frappe.ValidationError,
				)
			stop.day_of_week = day_name(stop.visit_date)
			stop.week_of_month = cint(stop.week_of_month) or self.week_of_month
			if not stop.customer:
				frappe.throw(_("customer wajib diisi untuk setiap stop."), frappe.ValidationError)
			key = (stop.customer, str(stop.visit_date))
			if key in seen:
				frappe.throw(
					_("Customer {0} duplikat pada tanggal {1}.").format(stop.customer, stop.visit_date),
					frappe.ValidationError,
				)
			seen.add(key)
			if not stop.status:
				stop.status = "Planned"
