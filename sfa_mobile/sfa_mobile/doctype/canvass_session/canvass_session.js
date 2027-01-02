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
		frm.add_custom_button(__("Setoran Susulan"), () => {
			if (frm.__sfa_late_deposit_dialog_open) return;
			frm.__sfa_late_deposit_dialog_open = true;
			show_late_deposit_dialog(frm);
		});
	},
});

function generate_late_deposit_uuid() {
	if (window.crypto && typeof window.crypto.randomUUID === "function") {
		return window.crypto.randomUUID();
	}
	if (window.crypto && typeof window.crypto.getRandomValues === "function") {
		const bytes = new Uint8Array(16);
		window.crypto.getRandomValues(bytes);
		bytes[6] = (bytes[6] & 0x0f) | 0x40;
		bytes[8] = (bytes[8] & 0x3f) | 0x80;
		const hex = Array.from(bytes)
			.map((byte) => byte.toString(16).padStart(2, "0"))
			.join("");
		return [
			hex.slice(0, 8),
			hex.slice(8, 12),
			hex.slice(12, 16),
			hex.slice(16, 20),
			hex.slice(20),
		].join("-");
	}
	return `late-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function show_late_deposit_dialog(frm) {
	const uuid = generate_late_deposit_uuid();
	const dialog = new frappe.ui.Dialog({
		title: __("Setoran Susulan"),
		fields: [
			{
				fieldname: "mode_of_payment",
				fieldtype: "Link",
				options: "Mode of Payment",
				label: __("Mode of Payment"),
				reqd: 1,
			},
			{
				fieldname: "amount",
				fieldtype: "Currency",
				label: __("Jumlah"),
				reqd: 1,
			},
			{
				fieldname: "reference_no",
				fieldtype: "Data",
				label: __("Referensi"),
				reqd: 1,
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Alasan"),
				reqd: 1,
			},
		],
		primary_action_label: __("Simpan Setoran"),
		primary_action(values) {
			if (frm.__sfa_late_deposit_submitting) return;
			frm.__sfa_late_deposit_submitting = true;
			dialog.get_primary_btn().prop("disabled", true);
			frappe.call({
				method: "sfa_mobile.api.v1.canvass.session_late_deposit",
				args: {
					name: frm.doc.name,
					uuid: uuid,
					reason: values.reason,
					deposits: [
						{
							mode_of_payment: values.mode_of_payment,
							amount: values.amount,
							reference_no: values.reference_no,
						},
					],
				},
				freeze: true,
				callback: (res) => {
					const data = (res.message && res.message.data) || {};
					frm.__sfa_late_deposit_submitting = false;
					dialog.hide();
					show_late_deposit_result(data);
					frm.reload_doc();
				},
				error: () => {
					frm.__sfa_late_deposit_submitting = false;
					dialog.get_primary_btn().prop("disabled", false);
				},
			});
		},
		on_hide() {
			frm.__sfa_late_deposit_dialog_open = false;
			frm.__sfa_late_deposit_submitting = false;
		},
	});
	dialog.show();
}

function show_late_deposit_result(data) {
	if (!data.requires_decision && !data.overpaid) return;
	const amount = format_reconcile_amount(
		data.overpayment_amount || Math.abs(Number(data.variance_amount || 0))
	);
	frappe.msgprint({
		title: __("Kelebihan Setor"),
		indicator: "orange",
		message: __(
			"Kelebihan setor sebesar {0} perlu diputuskan oleh pemilik bisnis atau tim keuangan.",
			[`<strong>${amount}</strong>`]
		),
	});
}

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
