import uuid

import frappe
from frappe.utils import now_datetime
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from sfa_mobile.api.v1 import attendance as attendance_api
from sfa_mobile.api.v1 import auth as auth_api
from sfa_mobile.api.v1 import canvass as canvass_api
from sfa_mobile.api.v1 import diagnostics as diagnostics_api
from sfa_mobile.api.v1 import location as location_api
from sfa_mobile.api.v1 import outlet as outlet_api
from sfa_mobile.api.v1 import supervision as supervision_api
from sfa_mobile.api.v1 import sync as sync_api
from sfa_mobile.tests.base import SFATestCase, sync_owner_fields
from sfa_mobile.utils.security import validate_sfa_mobile_request


class SFAFieldReadinessTestCase(SFATestCase):
	def setUp(self):
		super().setUp()
		self._cleanup_test_devices()
		self.addCleanup(self._cleanup_test_devices)

	def _cleanup_test_devices(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"SFA Device", filters={"user": self.user_sales1}, pluck="name"
		):
			frappe.delete_doc("SFA Device", name, ignore_permissions=True, force=True)
		for name in frappe.get_all(
			"OAuth Bearer Token",
			filters={"user": self.user_sales1, "access_token": ["like", "tok-%"]},
			pluck="name",
		):
			frappe.delete_doc("OAuth Bearer Token", name, ignore_permissions=True, force=True)

	def _set_request(
		self, path="/api/method/sfa_mobile.api.v1.auth.me", headers=None, method="POST"
	):
		previous = getattr(frappe.local, "request", None)
		self.addCleanup(setattr, frappe.local, "request", previous)
		builder = EnvironBuilder(path=path, method=method, headers=headers or {})
		frappe.local.request = Request(builder.get_environ())

	def _make_token(self, user=None, client="sfa-mobile"):
		user = user or self.user_sales1
		access = f"tok-{uuid.uuid4().hex}"
		doc = frappe.get_doc(
			{
				"doctype": "OAuth Bearer Token",
				"user": user,
				"client": client,
				"access_token": access,
				"refresh_token": f"ref-{uuid.uuid4().hex}",
				"scopes": "all",
				"expires_in": 3600,
				"status": "Active",
			}
		)
		doc.insert(ignore_permissions=True)
		return access, doc.name

	def _headers(self, token, device_id="device-1", app_version="1.1.2", **extra):
		headers = {
			"Authorization": f"Bearer {token}",
			"X-SFA-Device-Id": device_id,
			"X-SFA-App-Version": app_version,
			"X-SFA-Platform": "android",
			"User-Agent": "sfa-mobile-test",
		}
		headers.update(extra)
		return headers

	def test_device_binding_replacement_and_token_revocation(self):
		frappe.set_user("Administrator")
		token1, token1_name = self._make_token(client="sfa-mobile")
		frappe.set_user(self.user_sales1)

		self._set_request(headers=self._headers(token1, device_id="device-1"))
		validate_sfa_mobile_request()
		bindings = frappe.get_all(
			"SFA Device",
			filters={"user": self.user_sales1, "device_id": "device-1"},
			fields=["name", "status", "approved_by", "approved_at"],
		)
		self.assertEqual(len(bindings), 1)
		self.assertEqual(bindings[0].status, "Active")
		self.assertIsNotNone(bindings[0].approved_at)
		self.assertIsNone(bindings[0].approved_by)
		first_binding = bindings[0].name

		# Device yang sama boleh lanjut; versi aplikasi terbarui.
		self._set_request(
			headers=self._headers(token1, device_id="device-1", app_version="1.1.3")
		)
		validate_sfa_mobile_request()
		self.assertEqual(
			frappe.db.get_value("SFA Device", first_binding, "app_version"), "1.1.3"
		)

		# Perangkat kedua harus menunggu persetujuan admin.
		self._set_request(headers=self._headers(token1, device_id="device-2"))
		with self.assertRaises(frappe.PermissionError):
			validate_sfa_mobile_request()
		pending = frappe.db.get_value(
			"SFA Device",
			{"user": self.user_sales1, "device_id": "device-2"},
			"name",
		)
		self.assertTrue(pending)
		self.assertEqual(frappe.db.get_value("SFA Device", pending, "status"), "Pending")

		# Perangkat pending berikutnya juga ditolak sampai disetujui.
		token2, token2_name = self._make_token(client="sfa-mobile")
		self._set_request(headers=self._headers(token2, device_id="device-2"))
		with self.assertRaises(frappe.PermissionError):
			validate_sfa_mobile_request()

		# Token lama masih aktif sebelum admin menyetujui perangkat baru.
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token1_name, "status"), "Active")
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token2_name, "status"), "Active")

		frappe.set_user("Administrator")
		approval = frappe.get_doc("SFA Device", pending)
		approval.status = "Active"
		approval.save()
		self.assertEqual(approval.status, "Active")
		self.assertEqual(approval.approved_by, "Administrator")
		self.assertEqual(frappe.db.get_value("SFA Device", first_binding, "status"), "Revoked")
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token1_name, "status"), "Revoked")
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token2_name, "status"), "Revoked")

		# Perangkat lama tetap ditolak; perangkat baru harus login ulang.
		frappe.set_user(self.user_sales1)
		self._set_request(headers=self._headers(token1, device_id="device-1"))
		with self.assertRaises(frappe.PermissionError):
			validate_sfa_mobile_request()

		# Perangkat yang disetujui bisa dipakai setelah token baru.
		frappe.set_user("Administrator")
		token3, token3_name = self._make_token(client="sfa-mobile")
		frappe.set_user(self.user_sales1)
		self._set_request(headers=self._headers(token3, device_id="device-2"))
		validate_sfa_mobile_request()

		# Admin mencabut perangkat aktif: token ikut dicabut dan perangkat ditolak.
		frappe.set_user("Administrator")
		revoked = frappe.get_doc("SFA Device", pending)
		revoked.status = "Revoked"
		revoked.save()
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token3_name, "status"), "Revoked")
		frappe.set_user(self.user_sales1)
		self._set_request(headers=self._headers(token3, device_id="device-2"))
		with self.assertRaises(frappe.PermissionError):
			validate_sfa_mobile_request()

	def test_min_app_version_and_required_device_headers(self):
		frappe.set_user("Administrator")
		settings = frappe.get_single("SFA Settings")
		old_min = settings.min_app_version
		settings.min_app_version = "1.2.0"
		settings.save()
		self.addCleanup(self._restore_min_version, old_min)

		token, _token_name = self._make_token(client="sfa-mobile")
		frappe.set_user(self.user_sales1)

		self._set_request(headers=self._headers(token, app_version="1.1.9"))
		with self.assertRaises(frappe.ValidationError):
			validate_sfa_mobile_request()
		self._set_request(
			headers={
				"Authorization": f"Bearer {token}",
				"X-SFA-Device-Id": "device-1",
				"X-SFA-App-Version": "",
			}
		)
		with self.assertRaises(frappe.ValidationError):
			validate_sfa_mobile_request()
		self._set_request(
			headers={
				"Authorization": f"Bearer {token}",
				"X-SFA-App-Version": "1.2.0",
			}
		)
		with self.assertRaises(frappe.PermissionError):
			validate_sfa_mobile_request()

		self._set_request(headers=self._headers(token, app_version="1.2.0"))
		validate_sfa_mobile_request()
		self.assertTrue(
			frappe.db.exists(
				"SFA Device",
				{"user": self.user_sales1, "device_id": "device-1", "status": "Active"},
			)
		)

	def _restore_min_version(self, value):
		frappe.set_user("Administrator")
		settings = frappe.get_single("SFA Settings")
		settings.min_app_version = value
		settings.save()

	def test_mobile_desk_only_endpoints_and_non_whitelisted_supervision(self):
		self.assertNotIn(supervision_api.summary, frappe.whitelisted)
		self.assertNotIn(supervision_api.team, frappe.whitelisted)

		frappe.set_user("Administrator")
		token, _token_name = self._make_token(client="sfa-mobile")
		frappe.set_user(self.user_sales1)
		for path in (
			"/api/method/sfa_mobile.api.v1.supervision.summary",
			"/api/method/sfa_mobile.api.v1.outlet.review_request",
			"/api/method/sfa_mobile.api.v1.outlet.review_geo_tag",
			"/api/method/sfa_mobile.api.v1.billing.submit_payment",
			"/api/method/sfa_mobile.api.v1.canvass.session_reconcile",
			"/api/method/sfa_mobile.api.v1.canvass.session_reconcile_preview",
			"/api/method/sfa_mobile.api.v1.outlet.geo_tag_coordinate_mismatches",
			"/api/method/sfa_mobile.api.v1.monitoring.summary",
		):
			self._set_request(path=path, headers=self._headers(token))
			with self.assertRaises(frappe.PermissionError):
				validate_sfa_mobile_request()

		# Endpoint operasional lapangan tetap diperbolehkan untuk client mobile.
		self._set_request(
			path="/api/method/sfa_mobile.api.v1.order.create_draft",
			headers=self._headers(token),
		)
		validate_sfa_mobile_request()

	def test_mobile_token_cannot_bypass_controls_via_generic_rest_or_desk_methods(self):
		frappe.set_user("Administrator")
		token, _token_name = self._make_token(client="sfa-mobile")
		frappe.set_user(self.user_sales1)

		blocked_requests = (
			("/api/resource/Customer", "POST"),
			("/api/v1/resource/Customer", "POST"),
			("/api/resource/Customer/CUST-1", "PUT"),
			("/api/v2/document/Customer/CUST-1", "PATCH"),
			("/api/resource/Customer/CUST-1", "DELETE"),
			("/api/resource/Sales Order/SO-1", "POST"),
			("/api/v2/document/Sales Order/SO-1/method/submit", "GET"),
			("/api/v2/document/Sales Order/SO-1/copy", "GET"),
			("/api/method/frappe.client.set_value", "POST"),
			("/api/method/frappe.model.workflow.apply_workflow", "POST"),
			("/api/method/frappe.desk.form.save.savedocs", "POST"),
			("/api/method/run_doc_method", "POST"),
			("/api/v2/method/run_doc_method", "POST"),
			("/api/v2/mcp", "POST"),
		)
		for path, method in blocked_requests:
			self._set_request(path=path, method=method, headers=self._headers(token))
			with self.assertRaises(frappe.PermissionError, msg=f"{method} {path}"):
				validate_sfa_mobile_request()

		allowed_requests = (
			("/api/resource/Customer", "GET"),
			("/api/v2/document/Customer/CUST-1", "GET"),
			("/api/method/upload_file", "POST"),
			("/api/v2/method/upload_file", "POST"),
			("/api/method/frappe.integrations.oauth2.revoke_token", "POST"),
		)
		for path, method in allowed_requests:
			self._set_request(path=path, method=method, headers=self._headers(token))
			validate_sfa_mobile_request()

	def test_location_point_offline_via_sync_push(self):
		frappe.set_user(self.user_sales1)
		location_api.give_consent(consent_given=1, consent_version="v1")
		attendance_api.checkin(
			latitude=-5.14,
			longitude=119.43,
			accuracy=8,
			device_id="dev-1",
			photo=self.make_photo(self.user_sales1, "att-field"),
		)

		point_uuid = str(uuid.uuid4())
		op = {
			"op_uuid": point_uuid,
			"type": "location_point",
			**sync_owner_fields(),
			"payload": {
				"point_uuid": point_uuid,
				"recorded_at": str(now_datetime()),
				"latitude": -5.14,
				"longitude": 119.43,
				"accuracy": 10,
				"device_id": "dev-1",
			},
		}
		res = sync_api.push(operations=[op])["data"]
		self.assertEqual(res["results"][0]["status"], "success")
		self.assertEqual(res["summary"]["success"], 1)
		self.assertEqual(
			frappe.db.count("Location Log", {"point_uuid": point_uuid}), 1
		)
		replay = sync_api.push(operations=[op])["data"]
		self.assertEqual(replay["results"][0]["status"], "exists")
		self.assertEqual(
			frappe.db.count("Location Log", {"point_uuid": point_uuid}), 1
		)

		# Titik di luar jendela absensi ditolak dan menjadi failed di antrean.
		outside_uuid = str(uuid.uuid4())
		outside_op = {
			"op_uuid": outside_uuid,
			"type": "location_point",
			**sync_owner_fields(),
			"payload": {
				"point_uuid": outside_uuid,
				"recorded_at": "2020-01-01 08:00:00",
				"latitude": -5.14,
				"longitude": 119.43,
				"accuracy": 10,
				"device_id": "dev-1",
			},
		}
		failed = sync_api.push(operations=[outside_op])["data"]
		self.assertEqual(failed["results"][0]["status"], "failed")
		self.assertEqual(failed["summary"]["failed"], 1)

	def test_client_error_log_is_sanitized(self):
		frappe.set_user(self.user_sales1)
		res = diagnostics_api.log_client_error(
			message="Token=secret123 password=hunter2 email sales@example.com phone 081234567890",
			stack="Bearer abcdef12345678 Failure",
			context="access_token=abc",
		)
		self.assertEqual(res["status"], "success")
		name = res["data"]["name"]
		self.addCleanup(self._delete_error_log, name)
		error_text = frappe.db.get_value("Error Log", name, "error")
		self.assertNotIn("secret123", error_text)
		self.assertNotIn("hunter2", error_text)
		self.assertNotIn("sales@example.com", error_text)
		self.assertNotIn("081234567890", error_text)
		self.assertNotIn("abcdef12345678", error_text)
		self.assertIn("[REDACTED]", error_text)
		self.assertIn("[EMAIL]", error_text)
		self.assertIn("[PHONE]", error_text)

	def _delete_error_log(self, name):
		frappe.set_user("Administrator")
		if frappe.db.exists("Error Log", name):
			frappe.delete_doc("Error Log", name, ignore_permissions=True, force=True)

	def test_config_includes_min_app_version(self):
		frappe.set_user(self.user_sales1)
		config = auth_api.app_config()["data"]["settings"]
		self.assertIn("min_app_version", config)
