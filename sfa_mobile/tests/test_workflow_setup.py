import frappe
from frappe.tests import IntegrationTestCase

from sfa_mobile import setup


class TestWorkflowSetup(IntegrationTestCase):
	def test_ensure_workflow_reactivates_existing_inactive_workflow(self):
		frappe.set_user("Administrator")
		workflow = setup.ensure_sales_order_workflow()
		self.assertEqual(workflow.name, setup.WORKFLOW_NAME)
		self.assertEqual(workflow.is_active, 1)

		other = frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": f"SFA Test Other Workflow {frappe.generate_hash(length=6)}",
				"document_type": "Sales Order",
				"workflow_state_field": "workflow_state",
				"is_active": 1,
				"states": [
					{"state": "Draf", "doc_status": "0", "allow_edit": "Sales User"},
					{"state": "Disetujui", "doc_status": "1", "allow_edit": "Sales Manager"},
				],
				"transitions": [
					{
						"state": "Draf",
						"action": "Setujui",
						"next_state": "Disetujui",
						"allowed": "Sales Manager",
						"allow_self_approval": 0,
					},
				],
			}
		)
		other.insert()
		self.assertEqual(
			frappe.db.get_value("Workflow", workflow.name, "is_active"), 0
		)
		self.assertEqual(frappe.db.get_value("Workflow", other.name, "is_active"), 1)

		ensured = setup.ensure_sales_order_workflow()
		self.assertEqual(ensured.name, setup.WORKFLOW_NAME)
		self.assertEqual(
			frappe.db.get_value("Workflow", workflow.name, "is_active"), 1
		)
		self.assertEqual(frappe.db.get_value("Workflow", other.name, "is_active"), 0)
		self.assertEqual(
			frappe.db.count(
				"Workflow",
				{"workflow_name": setup.WORKFLOW_NAME, "document_type": "Sales Order"},
			),
			1,
		)
