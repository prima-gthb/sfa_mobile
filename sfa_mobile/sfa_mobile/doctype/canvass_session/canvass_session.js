frappe.ui.form.on("Canvass Session", {
	refresh(frm) {
		if (frm.doc.status !== "Closed") return;
		const can_reconcile =
			frappe.user.has_role("Accounts User") ||
			frappe.session.user === "Administrator";
		if (!can_reconcile) return;
		if (
			frm.doc.user === frappe.session.user ||
			frm.doc.owner === frappe.session.user
		) {
			return;
		}
		frm.add_custom_button(__("Rekonsiliasi"), () => {
			frappe.call({
				method: "sfa_mobile.api.v1.canvass.session_reconcile_preview",
				args: { name: frm.doc.name },
				freeze: true,
				callback: (res) => {
					const preview = (res.message && res.message.preview) || {};
					show_reconcile_confirm(frm, preview);
				},
			});
		});
	},
});

function format_reconcile_amount(value) {
	return frappe.format(Number(value || 0), { fieldtype: "Currency" });
}

function format_draft_rows(rows, describe) {
	if (!rows || !rows.length) return __("Tidak ada");
	return rows
		.map((row) => frappe.utils.escape_html(describe(row)))
		.join(", ");
}

function show_reconcile_confirm(frm, preview) {
	const draft_invoices = format_draft_rows(
		preview.draft_invoices,
		(row) => row.name
	);
	const draft_returns = format_draft_rows(
		preview.draft_returns,
		(row) => row.name
	);
	const draft_payments = format_draft_rows(
		preview.draft_payments,
		(row) => `${row.name} (${format_reconcile_amount(row.received_amount || row.paid_amount)})`
	);
	const stock_rows = format_draft_rows(
		preview.vehicle_stock,
		(row) => `${row.item_code}: ${row.actual_qty} ${row.uom || ""}`
	);
	const message = [
		`<strong>${__("Kas Seharusnya")}:</strong> ${format_reconcile_amount(preview.cash_expected)}`,
		`<strong>${__("Setoran")}:</strong> ${format_reconcile_amount(preview.deposited_amount)}`,
		`<strong>${__("Selisih")}:</strong> ${format_reconcile_amount(preview.variance_amount)}`,
		`<strong>${__("Draft Invoice")}:</strong> ${draft_invoices}`,
		`<strong>${__("Draft Retur")}:</strong> ${draft_returns}`,
		`<strong>${__("Draft Pembayaran")}:</strong> ${draft_payments}`,
		`<strong>${__("Sisa Stok Kendaraan")}:</strong> ${stock_rows}`,
	].join("<br>");

	frappe.confirm(
		message,
		() => {
			frappe.call({
				method: "sfa_mobile.api.v1.canvass.session_reconcile",
				args: {
					name: frm.doc.name,
					notes: frm.doc.reconcile_notes || undefined,
				},
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		},
		null,
		__("Rekonsiliasi"),
		__("Batal")
	);
}
