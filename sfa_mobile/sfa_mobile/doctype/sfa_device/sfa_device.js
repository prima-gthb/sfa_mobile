frappe.ui.form.on("SFA Device", {
	refresh(frm) {
		if (frm.doc.status === "Pending") {
			frm.add_custom_button(__("Setujui Perangkat"), () => {
				frm.set_value("status", "Active");
				frm.save();
			});
		}
		if (frm.doc.status === "Active") {
			frm.add_custom_button(__("Cabut Perangkat"), () => {
				frm.set_value("status", "Revoked");
				frm.save();
			});
		}
	},
});
