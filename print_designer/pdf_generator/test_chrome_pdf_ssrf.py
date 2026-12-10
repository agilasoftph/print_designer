"""Security spec for Chrome PDF request interception.

These tests describe the behavior required after the renderer stops
following arbitrary URLs. They fail while document field values can make
the server-side Chrome process fetch an internal address and paint the
response into the downloaded PDF.

Shared entry points that all call Page.set_content, which enables
Fetch interception for every URL:

- print_designer/pdf_generator/browser.py setup_body_page
- print_designer/pdf_generator/browser.py prepare_header_footer (header)
- print_designer/pdf_generator/browser.py prepare_header_footer (footer)

Print HTML that inserts the attacker-controlled value:

- jinja/macros/spantag.html (document and child-table fields, including Image)
- jinja/macros/image.html (image element bound to a document field)
- jinja/old_print_format.html (schema older than 1.1.0)

Static Jinja authored on the print format itself, and Google font links
chosen in print-format settings, reach the same interceptor. The untrusted
URL cases below cover any of those URLs once they are in the document.
"""

import base64
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
JINJA_ROOT = (
	REPO_ROOT
	/ "print_designer"
	/ "print_designer"
	/ "page"
	/ "print_designer"
	/ "jinja"
)
FRAPPE_ROOT = Path(os.environ.get("FRAPPE_SOURCE", "/tmp/frappe-v15"))
FRAPPE_COMMIT = "c159607a478244b706e9a4ca1650cadee19a99c1"
CHROME_VERSION = "133.0.6943.35"
CHROME_ZIP_URL = (
	"https://storage.googleapis.com/chrome-for-testing-public/"
	f"{CHROME_VERSION}/linux64/chrome-headless-shell-linux64.zip"
)
MARKER = "INTERNAL_RESPONSE_MARKER"
SITE_ORIGIN = "http://127.0.0.1:9/"
PUBLIC_SITE = "http://erp.example/"

_HOST = {"url": PUBLIC_SITE}
_READS = []


def _ensure_frappe_sources():
	needed = (
		"frappe/utils/html_utils.py",
		"frappe/utils/formatters.py",
	)
	if all((FRAPPE_ROOT / relative).exists() for relative in needed):
		return
	for relative in needed:
		destination = FRAPPE_ROOT / relative
		destination.parent.mkdir(parents=True, exist_ok=True)
		url = f"https://raw.githubusercontent.com/frappe/frappe/{FRAPPE_COMMIT}/{relative}"
		with urlopen(url, timeout=60) as response, destination.open("wb") as handle:
			shutil.copyfileobj(response, handle)


def _load_frappe_module(name, relative_path):
	path = FRAPPE_ROOT / relative_path
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


def _install_import_stubs():
	"""Import stubs for symbols Page touches while the real modules decide the URL."""
	if "frappe" in sys.modules and hasattr(sys.modules["frappe"], "_pdf_ssrf_stub"):
		return

	class _dict(dict):
		def __getattr__(self, key):
			try:
				return self[key]
			except KeyError:
				raise AttributeError(key)

	frappe = types.ModuleType("frappe")
	frappe._pdf_ssrf_stub = True
	frappe._dict = _dict
	frappe._ = lambda value, *args, **kwargs: value
	frappe.safe_decode = lambda value: value if isinstance(value, str) else str(value)
	frappe.log_error = lambda *args, **kwargs: None
	frappe.get_traceback = lambda: ""
	frappe.session = types.SimpleNamespace(sid=None)
	frappe.local = types.SimpleNamespace()
	frappe.utils = types.ModuleType("frappe.utils")
	frappe.utils.get_host_name = lambda: "127.0.0.1"
	frappe.utils.get_site_path = lambda *parts: os.path.join("/tmp/print-designer-site", *parts)
	frappe.utils.cint = lambda value, *args: int(value or 0)
	frappe.utils.cstr = lambda value: "" if value is None else str(value)
	frappe.utils.flt = lambda value, *args, **kwargs: float(value or 0)
	frappe.utils.fmt_money = lambda *args, **kwargs: ""
	frappe.utils.format_datetime = lambda *args, **kwargs: ""
	frappe.utils.format_duration = lambda *args, **kwargs: ""
	frappe.utils.format_time = lambda *args, **kwargs: ""
	frappe.utils.format_timedelta = lambda *args, **kwargs: ""
	frappe.utils.formatdate = lambda *args, **kwargs: ""
	frappe.utils.markdown = lambda value: value

	def read_file(path, as_base64=False):
		_READS.append(path)
		if path.endswith("logo.png") or path.endswith("icon.svg"):
			raw = b"local-asset"
			return base64.b64encode(raw).decode() if as_base64 else raw
		return ""

	frappe.read_file = read_file
	import json as json_module

	frappe.json = types.ModuleType("frappe.json")
	frappe.json.loads = json_module.loads
	frappe.json.dumps = json_module.dumps
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = frappe.utils
	sys.modules["frappe.json"] = frappe.json
	data = types.ModuleType("frappe.utils.data")
	import html as html_module

	data.escape_html = html_module.escape
	sys.modules["frappe.utils.data"] = data
	model = types.ModuleType("frappe.model")
	meta = types.ModuleType("frappe.model.meta")
	meta.get_field_currency = lambda *args, **kwargs: None
	meta.get_field_precision = lambda *args, **kwargs: None
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.meta"] = meta

	pdf_module = types.ModuleType("print_designer.pdf")

	def get_host_url():
		return _HOST["url"]

	pdf_module.get_host_url = get_host_url
	sys.modules["print_designer.pdf"] = pdf_module


_install_import_stubs()
_ensure_frappe_sources()
html_utils = _load_frappe_module("frappe.utils.html_utils", "frappe/utils/html_utils.py")
formatters = _load_frappe_module("frappe.utils.formatters", "frappe/utils/formatters.py")

from jinja2.sandbox import SandboxedEnvironment
from jinja2 import FileSystemLoader

from print_designer.pdf_generator.cdp_connection import CDPSocketClient
from print_designer.pdf_generator.page import Page


def _jinja_environment():
	# print_designer/pdf.py renders with frappe.utils.jinja.get_jenv, and that
	# environment is a SandboxedEnvironment with Jinja's default autoescape of False
	# (frappe/utils/jinja.py, FrappeSandboxedEnvironment(...)).
	environment = SandboxedEnvironment(
		loader=FileSystemLoader(str(JINJA_ROOT)),
		autoescape=False,
	)
	environment.globals["convert_css"] = lambda css: ""
	environment.globals["convert_uom"] = lambda **kwargs: "1mm"
	environment.globals["_"] = lambda value: value
	environment.globals["frappe"] = types.SimpleNamespace(
		get_url=lambda: PUBLIC_SITE.rstrip("/"),
		db=types.SimpleNamespace(get_value=lambda *args, **kwargs: None),
	)
	return environment


class _Doc:
	def __init__(self, values, formatted):
		self.doctype = "Sales Invoice"
		self._values = values
		self._formatted = formatted

	def get(self, name):
		return self._values.get(name)

	def get_formatted(self, fieldname):
		return formatters.format_value(
			self._formatted[fieldname],
			df={"fieldtype": self._values.get("_fieldtype", "Small Text")},
		)


class _Row:
	def __init__(self, formatted):
		self._formatted = formatted

	def get_formatted(self, fieldname):
		return formatters.format_value(self._formatted[fieldname], df={"fieldtype": "Small Text"})


def _render_print_html(secret_url):
	"""Render every print template that inserts a document field into HTML."""
	raw_html = f'<img src="{secret_url}" alt="secret">'
	stored_html = html_utils.sanitize_html(raw_html)
	environment = _jinja_environment()
	doc = _Doc(
		values={"image_url": secret_url, "company_logo": f"');background-image:url('{secret_url}"},
		formatted={"customer_name": stored_html, "description": stored_html},
	)
	doc._values["_fieldtype"] = "Small Text"
	element = {"style": {}, "labelStyle": {}}
	text_field = {
		"is_static": False,
		"fieldtype": "Small Text",
		"fieldname": "customer_name",
		"is_labelled": False,
		"style": {},
	}
	image_field = {
		"is_static": False,
		"fieldtype": "Image",
		"fieldname": "item_image",
		"options": "image_url",
		"is_labelled": False,
		"style": {},
	}
	row = _Row({"description": stored_html})
	row_field = {
		"is_static": False,
		"fieldtype": "Small Text",
		"fieldname": "description",
		"is_labelled": False,
		"style": {},
	}
	image_element = {
		"image": {
			"fieldname": "company_logo",
			"parent": "Sales Invoice",
			"doctype": "Company",
			"parentField": "company",
		},
		"startX": 0,
		"startY": 0,
		"width": 40,
		"height": 40,
		"style": {},
		"classes": [],
	}
	parts = []
	for template_source, context in (
		(
			"{% from 'macros/spantag.html' import span_tag with context %}"
			"{{ span_tag(field, element, {}, {}) }}",
			{"field": text_field, "element": element},
		),
		(
			"{% from 'macros/spantag.html' import span_tag with context %}"
			"{{ span_tag(field, element, {}, {}) }}",
			{"field": image_field, "element": element},
		),
		(
			"{% from 'macros/spantag.html' import span_tag with context %}"
			"{{ span_tag(field, element, row, {}) }}",
			{"field": row_field, "element": element, "row": row},
		),
		(
			"{% from 'macros/image.html' import image with context %}{{ image(element) }}",
			{"element": image_element},
		),
	):
		rendered = environment.from_string(template_source).render(
			doc=doc, send_to_jinja={}, **context
		)
		if secret_url not in rendered:
			raise AssertionError(f"document value did not reach print HTML: {rendered}")
		parts.append(rendered)
	text_element = {
		"type": "text",
		"isDynamic": True,
		"isFixedSize": True,
		"startX": 0,
		"startY": 0,
		"width": 100,
		"height": 20,
		"classes": [],
		"style": {},
		"dynamicContent": [text_field],
	}
	page_settings = types.SimpleNamespace(
		width=800,
		height=1100,
		marginLeft=10,
		marginRight=10,
		marginTop=10,
		marginBottom=10,
		headerHeightWithMargin=10,
		footerHeightWithMargin=10,
	)
	old_html = environment.get_template("old_print_format.html").render(
		doc=doc,
		send_to_jinja={},
		settings=types.SimpleNamespace(page=page_settings, PDFPrintDPI=96),
		headerElement=[{"childrens": []}],
		bodyElement=[{"childrens": [text_element]}],
		footerElement=[{"childrens": []}],
	)
	if secret_url not in old_html:
		raise AssertionError(f"document value did not reach old print HTML: {old_html}")
	parts.append(old_html)
	return "<html><body>" + "".join(parts) + "</body></html>", stored_html


class _RecordingSession:
	def __init__(self):
		self.sent = []
		self._listeners = []

	def send(self, method, params=None, session_id=None, return_future=False):
		self.sent.append((method, params or {}, session_id))
		if method == "Target.createTarget":
			return {"targetId": "target"}, None
		if method == "Target.attachToTarget":
			return {"sessionId": "session"}, None
		if method == "Page.getFrameTree":
			return {"frameTree": {"frame": {"id": "frame"}}}, None
		return {}, None

	def start_listener(self, method, callback, session_id=None, target_id=None, frame_id=None):
		self._listeners.append((method, callback))
		return (callback, None)

	def paused_callbacks(self):
		return [callback for method, callback in self._listeners if method == "Fetch.requestPaused"]


def _page(session):
	page = Page(session, "context", "body")
	page.options = _pdf_options()
	return page


def _pdf_options():
	return {
		"paperWidth": 8.3,
		"paperHeight": 11.7,
		"marginTop": 0,
		"marginBottom": 0,
		"marginLeft": 0,
		"marginRight": 0,
		"printBackground": True,
		"transferMode": "ReturnAsStream",
		"preferCSSPageSize": False,
		"scale": 1,
		"landscape": False,
	}


def _fire(page, url, request_id):
	callback = page.session.paused_callbacks()[-1]
	before = len(page.session.sent)
	callback(
		None,
		{
			"params": {
				"requestId": request_id,
				"resourceType": "Image",
				"request": {"url": url},
			}
		},
	)
	return page.session.sent[before:]


def _continued(commands, request_id):
	return any(
		method == "Fetch.continueRequest" and params.get("requestId") == request_id
		for method, params, _session in commands
	)


class ChromePdfRequestPolicyTests(unittest.TestCase):
	def setUp(self):
		_HOST["url"] = PUBLIC_SITE
		_READS.clear()

	def test_set_content_intercepts_every_url_for_body_header_and_footer(self):
		session = _RecordingSession()
		page = _page(session)
		page.set_content("<html><body></body></html>")
		patterns = [
			params.get("patterns")
			for method, params, _session in session.sent
			if method == "Fetch.enable"
		]
		self.assertIn([{"urlPattern": "*"}], patterns)

	def test_interceptor_does_not_continue_untrusted_urls(self):
		session = _RecordingSession()
		page = _page(session)
		page.intercept_request_for_local_resources()
		urls = [
			"http://169.254.169.254/latest/meta-data/",
			"http://169.254.169.254/latest/meta-data/iam/security-credentials/",
			"http://10.1.2.3/admin",
			"http://192.168.1.20/",
			"http://172.16.0.4/",
			"http://127.0.0.1:8080/secret",
			"http://127.0.0.1/secret.svg",
			"http://[::1]/secret",
			"http://2130706433/secret",
			"http://0x7f000001/secret",
			"http://erp.example@127.0.0.1/secret",
			"http://203.0.113.10/secret",
			"https://203.0.113.10/secret",
			"https://files.example/not-allowlisted.png",
			PUBLIC_SITE + "api/method/frappe.client.get_list",
			PUBLIC_SITE + "private/files/secret.pdf",
			# Prefix check must not treat a different host as the site.
			"http://erp.example.attacker.test/secret",
			PUBLIC_SITE + "files/missing.png",
		]
		for index, url in enumerate(urls):
			with self.subTest(url=url):
				commands = _fire(page, url, f"req-{index}")
				self.assertFalse(
					_continued(commands, f"req-{index}"),
					f"renderer continued an untrusted URL: {url}",
				)

	def test_same_site_public_files_and_assets_are_read_locally(self):
		session = _RecordingSession()
		page = _page(session)
		page.intercept_request_for_local_resources()
		for index, url in enumerate(
			(
				PUBLIC_SITE + "files/logo.png",
				PUBLIC_SITE + "assets/print_designer/icon.svg?v=1",
			)
		):
			commands = _fire(page, url, f"asset-{index}")
			self.assertFalse(_continued(commands, f"asset-{index}"), url)
			fulfilled = [
				params
				for method, params, _session in commands
				if method == "Fetch.fulfillRequest" and params.get("requestId") == f"asset-{index}"
			]
			self.assertEqual(len(fulfilled), 1, url)
			self.assertEqual(fulfilled[0]["body"], base64.b64encode(b"local-asset").decode())
		self.assertTrue(_READS)

	def test_document_fields_do_not_fetch_or_paint_internal_responses(self):
		binary = _chrome_binary()
		hits = []

		class Handler(BaseHTTPRequestHandler):
			def do_GET(self):
				hits.append(self.path)
				body = (
					'<svg xmlns="http://www.w3.org/2000/svg" width="420" height="80">'
					f'<text x="8" y="40" font-size="18">{MARKER}</text></svg>'
				).encode()
				self.send_response(200)
				self.send_header("Content-Type", "image/svg+xml")
				self.send_header("Access-Control-Allow-Origin", "*")
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.write(body)

			def log_message(self, fmt, *args):
				return

		server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		port = server.server_address[1]
		thread = threading.Thread(target=server.serve_forever, daemon=True)
		thread.start()
		secret_url = f"http://127.0.0.1:{port}/secret.svg"
		html, stored_html = _render_print_html(secret_url)
		self.assertIn(secret_url, stored_html)
		_HOST["url"] = SITE_ORIGIN
		profile = tempfile.mkdtemp(prefix="chrome-pdf-ssrf-")
		chrome = subprocess.Popen(
			[
				binary,
				"--headless",
				"--remote-debugging-port=0",
				"--disable-gpu",
				"--no-sandbox",
				"--no-first-run",
				"--disable-dev-shm-usage",
				f"--user-data-dir={profile}",
			],
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
		)
		try:
			websocket_url = _devtools_url(chrome)
			session = CDPSocketClient(websocket_url)
			session.connect()
			context, error = session.send("Target.createBrowserContext", {"disposeOnDetach": True})
			self.assertIsNone(error)
			page = Page(session, context["browserContextId"], "body")
			page.options = _pdf_options()
			page.set_tab_url(SITE_ORIGIN)
			page.wait_for_navigate()
			# Body, header, and footer all enter through this method.
			page.set_content(html)
			page.wait_for_set_content()
			time.sleep(1)
			reader = page.generate_pdf()
			pdf_text = "\n".join((page_obj.extract_text() or "") for page_obj in reader.pages)
			page.close()
			session.disconnect()
		finally:
			chrome.terminate()
			server.shutdown()
			shutil.rmtree(profile, ignore_errors=True)
			_HOST["url"] = PUBLIC_SITE

		self.assertEqual(
			(hits, MARKER in pdf_text),
			([], False),
			"Chrome fetched an internal URL and painted the response into the PDF",
		)


def _devtools_url(process):
	deadline = time.time() + 15
	while time.time() < deadline:
		line = process.stderr.readline()
		if "DevTools listening on" in line and "ws://" in line:
			return line[line.find("ws://") :].strip()
		if process.poll() is not None:
			break
	raise RuntimeError("Chrome did not expose a DevTools websocket")


def _chrome_binary():
	override = os.environ.get("PRINT_DESIGNER_CHROME")
	if override:
		return override
	cache = Path("/tmp/print-designer-chrome-133")
	binary = cache / "chrome-headless-shell-linux64" / "chrome-headless-shell"
	legacy = Path("/tmp/chrome133/chrome-headless-shell-linux64/chrome-headless-shell")
	if legacy.exists():
		return str(legacy)
	if not binary.exists():
		cache.mkdir(parents=True, exist_ok=True)
		archive = cache / "chrome.zip"
		with urlopen(CHROME_ZIP_URL, timeout=120) as response, archive.open("wb") as handle:
			shutil.copyfileobj(response, handle)
		with zipfile.ZipFile(archive) as archive_file:
			archive_file.extractall(cache)
		binary.chmod(0o755)
	return str(binary)


if __name__ == "__main__":
	unittest.main()
