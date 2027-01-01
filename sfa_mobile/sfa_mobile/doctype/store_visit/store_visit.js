frappe.ui.form.on("Store Visit", {
	refresh(frm) {
		if (frm.doc.status !== "Checked In") return;
		const canForceClose =
			frappe.user.has_role("Sales Manager") ||
			frappe.user.has_role("System Manager");
		if (!canForceClose) return;
		frm.add_custom_button(__("Tutup Kunjungan (Lupa Check-out)"), () => {
			frappe.prompt(
				[
					{
						fieldname: "reason",
						fieldtype: "Small Text",
						label: __("Alasan Penutupan"),
						reqd: 1,
					},
				],
				(values) => {
					frappe.call({
						method: "sfa_mobile.api.v1.visit.force_close",
						args: { name: frm.doc.name, reason: values.reason },
						freeze: true,
						callback: () => frm.reload_doc(),
					});
				},
				__("Tutup Kunjungan"),
				__("Tutup")
			);
		});
	},
});
