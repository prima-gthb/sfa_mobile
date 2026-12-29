import frappe
from frappe.oauth import OAuthWebRequestValidator
from frappe.tests import IntegrationTestCase

from sfa_mobile.setup import (
	OAUTH_ALLOWED_ROLES,
	OAUTH_CLIENT_ID,
	OAUTH_REDIRECT_URI,
	ensure_oauth_client,
)


class TestOAuthSetup(IntegrationTestCase):
	def test_oauth_client_is_public_pkce_client(self):
		client = frappe.get_doc("OAuth Client", OAUTH_CLIENT_ID)
		self.assertEqual(client.name, OAUTH_CLIENT_ID)
		self.assertEqual(client.client_id, OAUTH_CLIENT_ID)
		self.assertEqual(client.token_endpoint_auth_method, "None")
		self.assertEqual(client.grant_type, "Authorization Code")
		self.assertEqual(client.response_type, "Code")
		self.assertEqual(int(client.skip_authorization or 0), 1)
		self.assertEqual(client.default_redirect_uri, OAUTH_REDIRECT_URI)
		self.assertIn(OAUTH_REDIRECT_URI, (client.redirect_uris or "").splitlines())
		self.assertEqual(client.scopes, "all")

		assigned = {row.role for row in client.allowed_roles}
		expected = {role for role in OAUTH_ALLOWED_ROLES if frappe.db.exists("Role", role)}
		self.assertEqual(assigned, expected)
		for role in ("Sales User", "Canvasser", "Sales Manager"):
			self.assertIn(role, assigned)

	def test_redirect_uri_validation(self):
		validator = OAuthWebRequestValidator()
		self.assertTrue(
			validator.confirm_redirect_uri(OAUTH_CLIENT_ID, None, OAUTH_REDIRECT_URI, None)
		)
		self.assertFalse(
			validator.confirm_redirect_uri(
				OAUTH_CLIENT_ID, None, "https://evil.example/callback", None
			)
		)

	def test_ensure_oauth_client_is_idempotent(self):
		first = ensure_oauth_client()
		second = ensure_oauth_client()
		self.assertEqual(first.name, OAUTH_CLIENT_ID)
		self.assertEqual(second.name, OAUTH_CLIENT_ID)
		self.assertEqual(
			frappe.db.count("OAuth Client", {"client_id": OAUTH_CLIENT_ID}),
			1,
		)
