from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from frappe.utils import get_datetime, get_system_timezone


def parse_client_datetime(value):
	"""Parse client datetimes (ISO 8601 with optional offset/Z) into naive system-timezone datetime.

	MariaDB DATETIME columns reject tz-aware values ('+00:00'), so timezone info must be dropped.
	"""
	if value in (None, ""):
		return None
	parsed = get_datetime(value)
	if parsed is None:
		return None
	if parsed.tzinfo is not None:
		try:
			parsed = parsed.astimezone(ZoneInfo(get_system_timezone()))
		except ZoneInfoNotFoundError:
			parsed = parsed.astimezone(timezone.utc)
		parsed = parsed.replace(tzinfo=None)
	return parsed
