frappe.ui.form.on("Outlet Request", {
	refresh(frm) {
		render_review_info(frm);
		if (frm.doc.status !== "Pending") return;
		const can_review =
			frappe.user.has_role("Sales Manager") ||
			frappe.session.user === "Administrator";
		if (!can_review) return;

		const review = (action, title, primary_label) => {
			frappe.prompt(
				[
					{
						fieldname: "review_notes",
						fieldtype: "Small Text",
						label: __("Catatan Review"),
						reqd: action === "reject" ? 1 : 0,
					},
				],
				(values) => {
					frappe.call({
						method: "sfa_mobile.api.v1.outlet.review_request",
						args: {
							name: frm.doc.name,
							action: action,
							review_notes: values.review_notes || null,
						},
						freeze: true,
						callback: () => frm.reload_doc(),
					});
				},
				__(title),
				__(primary_label)
			);
		};

		frm.add_custom_button(__("Setujui"), () =>
			review("approve", "Setujui Outlet Baru?", "Setujui")
		);
		frm.add_custom_button(__("Tolak"), () =>
			review("reject", "Tolak Outlet Baru?", "Tolak")
		);
	},
});

function render_review_info(frm) {
	const lines = [];
	if (frm.doc.review_required) {
		lines.push(
			`<strong>${__("Perlu Review")}:</strong> ${frappe.utils.escape_html(
				frm.doc.review_reasons || "-"
			)}`
		);
	}
	if (frm.doc.status === "Approved") {
		const links = [];
		if (frm.doc.customer) {
			links.push(
				`${__("Customer")}: ${frappe.utils.get_form_link(
					"Customer",
					frm.doc.customer,
					true
				)}`
			);
		}
		if (frm.doc.address) {
			links.push(
				`${__("Address")}: ${frappe.utils.get_form_link(
					"Address",
					frm.doc.address,
					true
				)}`
			);
		}
		if (frm.doc.contact) {
			links.push(
				`${__("Contact")}: ${frappe.utils.get_form_link(
					"Contact",
					frm.doc.contact,
					true
				)}`
			);
		}
		if (links.length) lines.push(links.join("<br>"));
	}
	if (lines.length) {
		frm.set_intro(
			lines.join("<br>"),
			frm.doc.review_required ? "orange" : "blue"
		);
	}
}
