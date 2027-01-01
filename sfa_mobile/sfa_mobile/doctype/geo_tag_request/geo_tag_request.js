frappe.ui.form.on("Geo Tag Request", {
	refresh(frm) {
		render_coordinate_comparison(frm);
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
						method: "sfa_mobile.api.v1.outlet.review_geo_tag",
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
			review("approve", "Setujui Geo Tag?", "Setujui")
		);
		frm.add_custom_button(__("Tolak"), () =>
			review("reject", "Tolak Geo Tag?", "Tolak")
		);
	},
});

function render_coordinate_comparison(frm) {
	if (!frm.doc.customer) return;
	frappe.db.get_value(
		"Customer",
		frm.doc.customer,
		["custom_sfa_latitude", "custom_sfa_longitude"],
		(r) => {
			if (!r) return;
			const old_lat = r.custom_sfa_latitude;
			const old_lng = r.custom_sfa_longitude;
			const old_text =
				old_lat === null || old_lat === undefined ||
				old_lng === null || old_lng === undefined
					? __("Belum ada koordinat lama")
					: `${Number(old_lat).toFixed(6)}, ${Number(old_lng).toFixed(6)}`;
			const new_text =
				frm.doc.latitude === null || frm.doc.latitude === undefined ||
				frm.doc.longitude === null || frm.doc.longitude === undefined
					? "-"
					: `${Number(frm.doc.latitude).toFixed(6)}, ${Number(frm.doc.longitude).toFixed(6)}`;
			const distance =
				frm.doc.distance_from_existing_m === null ||
				frm.doc.distance_from_existing_m === undefined
					? "-"
					: `${Number(frm.doc.distance_from_existing_m).toFixed(1)} m`;
			const customer_name = frappe.utils.escape_html(
				frm.doc.customer_name || frm.doc.customer
			);
			const parts = [
				`<strong>${__("Koordinat Customer")}:</strong> ${old_text}`,
				`<strong>${__("Koordinat Baru")}:</strong> ${new_text}`,
				`<strong>${__("Jarak")}:</strong> ${distance}`,
			];
			if (frm.doc.review_required) {
				parts.push(
					`<strong>${__("Perlu Review")}:</strong> ${frappe.utils.escape_html(
						frm.doc.review_reasons || "-"
					)}`
				);
			}
			frm.set_intro(
				`${__("Outlet")}: ${customer_name}<br>${parts.join("<br>")}`,
				frm.doc.review_required ? "orange" : "blue"
			);
		}
	);
}
