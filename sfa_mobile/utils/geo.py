from math import asin, cos, radians, sin, sqrt

import frappe
from frappe import _


def haversine_meters(lat1, lng1, lat2, lng2):
	if None in (lat1, lng1, lat2, lng2):
		return None
	r = 6371000.0
	p = radians(1.0)
	phi1, phi2 = radians(float(lat1)), radians(float(lat2))
	dphi = radians(float(lat2) - float(lat1))
	dlambda = radians(float(lng2) - float(lng1))
	a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2) ** 2
	return 2 * r * asin(sqrt(a))


def haversine_km(lat1, lng1, lat2, lng2):
	meters = haversine_meters(lat1, lng1, lat2, lng2)
	return None if meters is None else meters / 1000.0


def has_coordinates(latitude, longitude):
	if latitude is None or longitude is None:
		return False
	try:
		lat = float(latitude)
		lng = float(longitude)
	except (TypeError, ValueError):
		return False
	return not (lat == 0 and lng == 0)


def validate_coordinates(latitude, longitude):
	try:
		lat = float(latitude)
		lng = float(longitude)
	except (TypeError, ValueError):
		frappe.throw(_("Koordinat tidak valid."), frappe.ValidationError)
	if not (-90 <= lat <= 90 and -180 <= lng <= 180):
		frappe.throw(_("Koordinat di luar rentang yang valid."), frappe.ValidationError)
	return lat, lng
