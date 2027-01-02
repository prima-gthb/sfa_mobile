const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script_path = path.join(
	__dirname,
	"..",
	"sfa_mobile",
	"doctype",
	"canvass_session",
	"canvass_session.js"
);

function load_form_script(options = {}) {
	const handlers = {};
	const buttons = [];
	const calls = [];
	const messages = [];
	const dialogs = [];
	const state = { reloaded: 0, pending_responses: [] };
	const roles = new Set(options.roles || ["Accounts User"]);
	const session_user = options.session_user || "accounts@example.com";

	class Dialog {
		constructor(opts) {
			this.opts = opts;
			this.hidden = false;
			this.primary_btn = {
				disabled: false,
				prop: (name, value) => {
					if (name === "disabled") this.primary_btn.disabled = Boolean(value);
				},
			};
			dialogs.push(this);
		}
		get_primary_btn() {
			return this.primary_btn;
		}
		show() {
			this.shown = true;
		}
		hide() {
			this.hidden = true;
			if (typeof this.opts.on_hide === "function") this.opts.on_hide();
		}
	}

	const frappe = {
		ui: {
			form: {
				on: (doctype, value) => {
					handlers[doctype] = value;
				},
			},
			Dialog,
		},
		user: {
			has_role: (role) => roles.has(role),
		},
		session: { user: session_user },
		db: {
			get_value: (...args) => {
				const callback = args[args.length - 1];
				if (typeof callback === "function") callback({ name: "Cash" });
			},
		},
		call: (opts) => {
			calls.push(opts);
			state.pending_responses.push(opts);
		},
		msgprint: (value) => messages.push(value),
		show_alert: () => {},
		confirm: (message, on_confirm) => on_confirm && on_confirm(),
		prompt: () => {
			throw new Error("frappe.prompt should not be used for late deposit");
		},
		format: (value) => String(value),
		utils: {
			escape_html: (value) => String(value ?? ""),
			get_random: () => "random-id",
			get_form_link: () => "",
		},
	};
	const sandbox = {
		frappe,
		__: (text, args) => {
			if (!Array.isArray(args)) return text;
			return args.reduce(
				(result, value, index) => result.replaceAll(`{${index}}`, value),
				text
			);
		},
		window: {},
		console,
	};
	vm.runInNewContext(fs.readFileSync(script_path, "utf8"), sandbox, {
		filename: script_path,
	});

	const frm = {
		doc: {
			name: "CS-UI-1",
			status: "Closed",
			user: options.owner || "canvasser@example.com",
			owner: options.owner || "canvasser@example.com",
			reconcile_notes: "",
		},
		add_custom_button: (label, callback) => buttons.push({ label, callback }),
		reload_doc: () => {
			state.reloaded += 1;
		},
	};
	handlers["Canvass Session"].refresh(frm);
	return { buttons, calls, messages, dialogs, state, frm };
}

test("late deposit button appears for Accounts User who is not session owner", () => {
	const ui = load_form_script();
	const labels = ui.buttons.map((row) => row.label);
	assert.ok(labels.includes("Setoran Susulan"));
});

test("late deposit form sends one idempotent request and reports overpayment", () => {
	const ui = load_form_script();
	const button = ui.buttons.find((row) => row.label === "Setoran Susulan");
	assert.ok(button, "Setoran Susulan button missing");
	button.callback();
	assert.equal(ui.dialogs.length, 1);
	const dialog = ui.dialogs[0];
	const fieldnames = dialog.opts.fields.map((field) => field.fieldname);
	for (const expected of ["mode_of_payment", "amount", "reference_no", "reason"]) {
		assert.ok(fieldnames.includes(expected), `missing field ${expected}`);
	}
	const values = {
		mode_of_payment: "Cash",
		amount: 1000,
		reference_no: "DEP-LATE-1",
		reason: "Setoran susulan",
	};
	dialog.opts.primary_action(values);
	dialog.opts.primary_action(values);
	assert.equal(ui.calls.length, 1);
	assert.equal(
		ui.calls[0].method,
		"sfa_mobile.api.v1.canvass.session_late_deposit"
	);
	assert.equal(ui.calls[0].args.name, "CS-UI-1");
	assert.ok(ui.calls[0].args.uuid);
	assert.equal(ui.calls[0].args.reason, "Setoran susulan");
	assert.deepEqual(
		JSON.parse(
			JSON.stringify(
				ui.calls[0].args.deposits.map((row) => ({
					mode_of_payment: row.mode_of_payment,
					amount: row.amount,
					reference_no: row.reference_no,
				}))
			)
		),
		[
			{
				mode_of_payment: "Cash",
				amount: 1000,
				reference_no: "DEP-LATE-1",
			},
		]
	);
	ui.calls[0].callback({
		message: {
			data: {
				overpaid: true,
				requires_decision: true,
				overpayment_amount: 500,
				variance_amount: -500,
			},
		},
	});
	assert.equal(ui.state.reloaded, 1);
	const shown = ui.messages.map((message) => JSON.stringify(message)).join(" ");
	assert.match(shown, /Kelebihan setor/i);
	assert.match(shown, /perlu diputuskan/i);
	assert.match(shown, /500/);
});

test("late deposit dialog is not opened twice on rapid double click", () => {
	const ui = load_form_script();
	const button = ui.buttons.find((row) => row.label === "Setoran Susulan");
	assert.ok(button, "Setoran Susulan button missing");
	button.callback();
	button.callback();
	assert.equal(ui.dialogs.length, 1);
});

test("late deposit button hidden for session owner or non Accounts User", () => {
	const owner_ui = load_form_script({ owner: "accounts@example.com" });
	assert.ok(!owner_ui.buttons.some((row) => row.label === "Setoran Susulan"));
	const canvasser_ui = load_form_script({ roles: ["Sales User"] });
	assert.ok(!canvasser_ui.buttons.some((row) => row.label === "Setoran Susulan"));
});
