/**
 * Spec for the print designer route confirmation dialog.
 *
 * These tests fail while print_designer.js places the desk route segment
 * inside the HTML string passed to frappe.confirm. They pass once that
 * segment is rendered as text (escaped, or built with text nodes) so an
 * image error handler in the route cannot run.
 *
 * The page script under test is the product file. The desk route decode,
 * the missing-document lookup result, and frappe.confirm's HTML append are
 * the Frappe v15.130.1 steps that sit on either side of it:
 *   frappe/public/js/frappe/router.js decode_component / parse
 *   frappe/client.py get_value (empty dict when no row matches)
 *   frappe/handler.py (that value is the response "message")
 *   frappe/public/js/frappe/ui/messages.js frappe.confirm
 *   frappe/public/js/frappe/ui/dialog.js Dialog.$body
 *   bootstrap 4.6.2 modal _showElement (detached modal is appended to body)
 *
 * Two confirmation strings share the interpolation: the "not found" message
 * and the "not made using Print Designer" message. Both are covered.
 * ElementStore.js and PropertiesPanelState.js also call frappe.confirm, but
 * those messages are fixed strings with no route input, so they are not
 * part of this bug.
 */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { once } from "node:events";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import puppeteer from "puppeteer-core";

const here = path.dirname(fileURLToPath(import.meta.url));
const pageScriptPath = path.resolve(
	here,
	"../../print_designer/print_designer/page/print_designer/print_designer.js"
);
const pageScript = readFileSync(pageScriptPath, "utf8");
const jqueryPath = path.resolve(here, "node_modules/jquery/dist/jquery.js");

const CHROME = process.env.CHROME_PATH || "/usr/local/bin/google-chrome";

function decodeComponent(segment) {
	// frappe.router.decode_component, Frappe v15.130.1 router.js
	try {
		return decodeURIComponent(segment);
	} catch (e) {
		if (e instanceof URIError) {
			return segment;
		}
		throw e;
	}
}

function routeFromDeskPath(pathname) {
	// frappe.router.strip_prefix + parse, Frappe v15.130.1 router.js
	let route = pathname;
	if (route.substr(0, 1) == "/") route = route.substr(1);
	if (route == "app") route = route.substr(4);
	if (route.startsWith("app/")) route = route.substr(4);
	if (route.substr(0, 1) == "/") route = route.substr(1);
	if (route.substr(0, 1) == "#") route = route.substr(1);
	if (route.substr(0, 1) == "!") route = route.substr(1);
	const parts = route.split("/");
	if (!parts) return [];
	return parts.map(decodeComponent);
}

function deskPath(payload) {
	return "/app/print-designer/" + encodeURIComponent(payload);
}

function harnessHtml({ pathname, lookup }) {
	const config = JSON.stringify({ pathname, lookup });
	return `<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body>
<div id="body"></div>
<script id="case" type="application/json">${config}</script>
<script src="/jquery.js"></script>
<script>
	const config = JSON.parse(document.getElementById("case").textContent);
	function decodeComponent(segment) {
		try {
			return decodeURIComponent(segment);
		} catch (e) {
			if (e instanceof URIError) return segment;
			throw e;
		}
	}
	function routeFromDeskPath(pathname) {
		let route = pathname;
		if (route.substr(0, 1) == "/") route = route.substr(1);
		if (route == "app") route = route.substr(4);
		if (route.startsWith("app/")) route = route.substr(4);
		if (route.substr(0, 1) == "/") route = route.substr(1);
		if (route.substr(0, 1) == "#") route = route.substr(1);
		if (route.substr(0, 1) == "!") route = route.substr(1);
		const parts = route.split("/");
		if (!parts) return [];
		return parts.map(decodeComponent);
	}
	window.__xssFired = 0;
	window.frappe = {
		pages: {},
		boot: {},
		workspaces: {},
		router: { current_route: routeFromDeskPath(config.pathname), routes: {} },
		get_route: function () { return frappe.router.current_route; },
		db: {
			get_value: function () {
				return Promise.resolve(config.lookup);
			}
		},
		ui: {}
	};
	window.__ = function (value) { return value; };
	// Dialog.$body is a div inside the modal wrapper (dialog.js).
	// show() follows bootstrap 4.6.2 Modal._showElement: a modal that is
	// not yet in the document is appended to document.body.
	frappe.ui.Dialog = class Dialog {
		constructor() {
			this.$wrapper = $('<div class="modal fade"></div>');
			this.modal_body = $('<div class="modal-body"></div>').appendTo(this.$wrapper);
			this.$body = $("<div></div>").appendTo(this.modal_body);
			this.body = this.$body.get(0);
		}
		show() {
			if (!this.$wrapper[0].parentNode || this.$wrapper[0].parentNode.nodeType !== Node.ELEMENT_NODE) {
				document.body.appendChild(this.$wrapper[0]);
			}
			this.display = true;
		}
		hide() {
			this.display = false;
		}
	};
	// frappe.confirm, Frappe v15.130.1 messages.js
	frappe.confirm = function (message, confirm_action, reject_action, primary_label, secondary_label) {
		var d = new frappe.ui.Dialog({
			title: __("Confirm", null, "Title of confirmation dialog"),
			primary_action_label: __(primary_label || "Yes", null, "Approve confirmation dialog"),
			primary_action: () => {
				confirm_action && confirm_action();
				d.hide();
			},
			secondary_action_label: __(secondary_label || "No", null, "Dismiss confirmation dialog"),
			secondary_action: () => d.hide(),
		});
		d.$body.append('<p class="frappe-confirm-message">' + message + '</p>');
		d.show();
		d.confirm_dialog = true;
		if (reject_action) {
			d.onhide = () => {
				if (!d.primary_action_fulfilled) {
					reject_action();
				}
			};
		}
		return d;
	};
	const pageEl = document.createElement("div");
	pageEl.id = "page-print-designer";
	frappe.pages["print-designer"] = pageEl;
</script>
<script id="page-script"></script>
<script>
	const shownPage = frappe.pages["print-designer"];
	shownPage.on_page_show(shownPage);
	window.__dialogResult = new Promise((resolve) => {
		const started = Date.now();
		const finish = (msg) => {
			const handlers = msg
				? Array.from(msg.querySelectorAll("*")).filter((el) => {
					return Array.from(el.attributes).some((attr) => attr.name.toLowerCase().startsWith("on"));
				})
				: [];
			resolve({
				xssFired: window.__xssFired === 1,
				hasImg: !!(msg && msg.querySelector("img")),
				handlerCount: handlers.length,
				dialogText: msg ? msg.textContent : null
			});
		};
		const tick = () => {
			const msg = document.querySelector(".frappe-confirm-message");
			if (msg) {
				// Give the image error handler time to run after the modal is in the document.
				setTimeout(() => finish(document.querySelector(".frappe-confirm-message")), 300);
				return;
			}
			if (Date.now() - started > 2000) {
				finish(null);
				return;
			}
			setTimeout(tick, 20);
		};
		setTimeout(tick, 0);
	});
</script>
</body>
</html>`;
}

function installPageScript(html) {
	const marker = '<script id="page-script"></script>';
	const replacement =
		'<script id="page-script">' + pageScript.replace(/<\/script/gi, "<\\/script") + "</script>";
	if (!html.includes(marker)) {
		throw new Error("harness marker missing");
	}
	return html.replace(marker, replacement);
}

async function listen() {
	const jquery = readFileSync(jqueryPath);
	const server = createServer((req, res) => {
		const url = new URL(req.url, "http://127.0.0.1");
		if (url.pathname === "/jquery.js") {
			res.setHeader("content-type", "text/javascript");
			res.end(jquery);
			return;
		}
		const encoded = url.searchParams.get("case");
		if (!encoded) {
			res.statusCode = 404;
			res.end("missing case");
			return;
		}
		const spec = JSON.parse(Buffer.from(encoded, "base64url").toString("utf8"));
		res.setHeader("content-type", "text/html; charset=utf-8");
		res.end(installPageScript(harnessHtml(spec)));
	});
	server.listen(0, "127.0.0.1");
	await once(server, "listening");
	return server;
}

async function openCase(browser, server, spec) {
	const { port } = server.address();
	const token = Buffer.from(JSON.stringify(spec), "utf8").toString("base64url");
	const page = await browser.newPage();
	const errors = [];
	page.on("pageerror", (err) => errors.push(String(err)));
	const response = await page.goto(`http://127.0.0.1:${port}/?case=${token}`, { waitUntil: "networkidle0" });
	const result = await page.evaluate(() => window.__dialogResult);
	if (!result) {
		const html = await page.content();
		throw new Error(
			`dialog result missing (status ${response && response.status()})\n` +
				errors.join("\n") +
				"\n" +
				html.slice(0, 2000)
		);
	}
	await page.close();
	if (errors.length && !result.dialogText) {
		throw new Error(errors.join("\n"));
	}
	return result;
}

test("percent-encoded image handler in a missing print format name does not run", async () => {
	const payload = '<img src="x" onerror="window.__xssFired=1">';
	const pathname = deskPath(payload);
	assert.deepEqual(routeFromDeskPath(pathname), ["print-designer", payload]);
	const browser = await puppeteer.launch({
		executablePath: CHROME,
		headless: true,
		args: ["--no-sandbox", "--disable-dev-shm-usage"],
	});
	const server = await listen();
	try {
		const result = await openCase(browser, server, {
			pathname,
			// frappe.client.get_value returns {} when the name matches no row.
			lookup: { message: {} },
		});
		assert.ok(result.dialogText, "confirmation dialog was not shown for a missing print format");
		assert.equal(result.hasImg, false);
		assert.equal(result.handlerCount, 0);
		assert.equal(result.xssFired, false);
	} finally {
		await browser.close();
		server.close();
	}
});

test("image handler that closes the bold tag does not run for a missing print format", async () => {
	const payload = '</b><img src="x" onerror="window.__xssFired=1"><b>';
	const browser = await puppeteer.launch({
		executablePath: CHROME,
		headless: true,
		args: ["--no-sandbox", "--disable-dev-shm-usage"],
	});
	const server = await listen();
	try {
		const result = await openCase(browser, server, {
			pathname: deskPath(payload),
			lookup: { message: {} },
		});
		assert.ok(result.dialogText, "confirmation dialog was not shown for a missing print format");
		assert.equal(result.hasImg, false);
		assert.equal(result.handlerCount, 0);
		assert.equal(result.xssFired, false);
	} finally {
		await browser.close();
		server.close();
	}
});

test("image handler does not run when the format exists but was not made in Print Designer", async () => {
	const payload = '<img src="x" onerror="window.__xssFired=1">';
	const browser = await puppeteer.launch({
		executablePath: CHROME,
		headless: true,
		args: ["--no-sandbox", "--disable-dev-shm-usage"],
	});
	const server = await listen();
	try {
		const result = await openCase(browser, server, {
			pathname: deskPath(payload),
			// print_designer == 0 is a number, so the second message template is used,
			// and 0 is falsy so the dialog is shown instead of the designer.
			lookup: { message: { print_designer: 0 } },
		});
		assert.ok(
			result.dialogText,
			"confirmation dialog was not shown for a non-designer print format"
		);
		assert.match(result.dialogText, /not made using Print Designer/);
		assert.equal(result.hasImg, false);
		assert.equal(result.handlerCount, 0);
		assert.equal(result.xssFired, false);
	} finally {
		await browser.close();
		server.close();
	}
});
