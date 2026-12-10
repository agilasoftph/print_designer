"""Session theft through the Chrome PDF renderer.

These tests fail while the vulnerability is present. They pass once ordinary
document fields are escaped, markup fields are sanitized, the session cookie
copied into Chrome is httpOnly and secure, and the PDF browser is launched
with JavaScript disabled.

The Jinja environment matches Frappe's: ``FrappeSandboxedEnvironment`` is
constructed without ``autoescape``, and Jinja2 leaves that at ``False``.
"""

import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path

from bs4 import BeautifulSoup
from jinja2.sandbox import SandboxedEnvironment

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
MACRO_DIR = PACKAGE_ROOT / "print_designer" / "page" / "print_designer" / "jinja" / "macros"
OLD_TEMPLATE = (
	PACKAGE_ROOT / "print_designer" / "page" / "print_designer" / "jinja" / "old_print_format.html"
)

# Survives Frappe's save-time HTML sanitizer because sanitize_html returns
# JSON unchanged (frappe/utils/html_utils.py is_json short-circuit). A user
# with write permission can store this in a Data, Text, or Small Text field.
JSON_SCRIPT = '{"a":"<script>document.cookie</script>"}'
MARKUP_WITH_SCRIPT = "<b>kept</b><script>document.cookie</script>"
IMAGE_BREAKOUT = "x');\"></div><script>document.cookie</script><div style=\""
SIGNATURE_BREAKOUT = 'x" onerror="document.cookie" x="'
SESSION_ID_PLACEHOLDER = "session-id-placeholder"

# Same branches as frappe.utils.formatters.format_value for the field types
# these templates print. Formatting does not escape or sanitize.
BLOCK_TAGS_PATTERN = re.compile(r"(<br|<div|<p)")


def format_value(value, fieldtype):
	if value is None:
		value = ""
	if fieldtype in ("Text", "Small Text"):
		if not BLOCK_TAGS_PATTERN.search(value):
			return str(value).replace("\n", "<br>")
		return value
	if fieldtype == "Text Editor":
		return f"<div class='ql-snow'>{value}</div>"
	return value


class Document:
	def __init__(self, values, fieldtypes, doctype="Sales Invoice"):
		self.values = values
		self.fieldtypes = fieldtypes
		self.doctype = doctype

	def get(self, fieldname, default=None):
		return self.values.get(fieldname, default)

	def get_formatted(self, fieldname, *args, **kwargs):
		return format_value(self.get(fieldname, ""), self.fieldtypes.get(fieldname, "Data"))


class Row:
	def __init__(self, values, fieldtypes):
		self.values = values
		self.fieldtypes = fieldtypes

	def get(self, fieldname, default=None):
		return self.values.get(fieldname, default)

	def get_formatted(self, fieldname, *args, **kwargs):
		return format_value(self.get(fieldname, ""), self.fieldtypes.get(fieldname, "Data"))


def _environment():
	env = SandboxedEnvironment(autoescape=False)
	env.globals["convert_css"] = lambda css: ""
	env.globals["_"] = lambda value: value if value is not None else ""
	return env


def _render(template_name, imports, source, **context):
	env = _environment()
	env.globals["frappe"] = context.pop("frappe", types.SimpleNamespace())
	env.loader = __import__("jinja2").FileSystemLoader(str(MACRO_DIR))
	template = env.from_string(
		"{% from '" + template_name + "' import " + imports + " with context %}\n" + source
	)
	return template.render(**context)


def render_span(field, doc, row=None):
	element = {"style": {}, "labelStyle": {}}
	field = {
		"is_static": False,
		"doctype": field.get("doctype") or "",
		"parentField": field.get("parentField") or "",
		"fieldname": field["fieldname"],
		"fieldtype": field["fieldtype"],
		"options": field.get("options") or "",
		"is_labelled": False,
		"label": "",
		"suffix": None,
		"nextLine": False,
		"style": {},
		"labelStyle": {},
	}
	frappe_ns = types.SimpleNamespace(
		db=types.SimpleNamespace(get_value=lambda *args, **kwargs: field.get("_linked_value", "")),
		format=lambda value, df=None: format_value(
			value, (df or {}).get("fieldtype", field["fieldtype"])
		),
		get_url=lambda: "http://print.example",
	)
	# linked value is supplied on the field dict for the doctype branch
	if field["doctype"]:
		frappe_ns.db = types.SimpleNamespace(
			get_value=lambda doctype, name, fieldname: doc.get(fieldname, "")
		)
	return _render(
		"spantag.html",
		"span_tag",
		"{{ span_tag(field, element, row) }}",
		field=field,
		element=element,
		doc=doc,
		row=row or {},
		frappe=frappe_ns,
	)


def render_image(doc, fieldname, value):
	doc.values[fieldname] = value
	element = {
		"image": {
			"file_url": "",
			"fieldname": fieldname,
			"parent": doc.doctype,
			"doctype": doc.doctype,
			"parentField": "",
		},
		"startX": 0,
		"startY": 0,
		"width": 10,
		"height": 10,
		"style": {},
		"classes": [],
	}
	frappe_ns = types.SimpleNamespace(get_url=lambda: "http://print.example")
	return _render(
		"image.html",
		"image",
		"{{ image(element) }}",
		element=element,
		doc=doc,
		frappe=frappe_ns,
	)


def render_old_span(field, doc, row=None):
	text = OLD_TEMPLATE.read_text()
	start = text.index("{% macro page_class")
	end = text.index("{% macro render_element")
	macros = text[start:end]
	env = _environment()
	template = env.from_string(macros + "\n{{ render_spantag(field, element, row) }}")
	element = {"style": {}, "labelStyle": {}}
	return template.render(field=field, element=element, doc=doc, row=row or {})


def active_payloads(html):
	soup = BeautifulSoup(html, "html.parser")
	scripts = [tag for tag in soup.find_all("script")]
	handlers = []
	for tag in soup.find_all(True):
		for attr in tag.attrs:
			if str(attr).lower().startswith("on"):
				handlers.append((tag.name, attr))
	return scripts, handlers


def assert_inert(testcase, html):
	scripts, handlers = active_payloads(html)
	testcase.assertEqual(scripts, [], html)
	testcase.assertEqual(handlers, [], html)


def _load_module(module_name, path):
	spec = importlib.util.spec_from_file_location(module_name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[module_name] = module
	spec.loader.exec_module(module)
	return module


def load_pdf_modules():
	"""Load the real page and generator modules with a Frappe stand-in.

	``page.py`` imports ``print_designer.pdf``, which imports the framework.
	The stand-in supplies only the session and host name those functions read.
	``set_cookies`` and ``start_chromium_process`` are the modules' own code.
	"""
	frappe_mod = types.ModuleType("frappe")
	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.get_host_name = lambda: "print.example"
	frappe_mod.utils = utils_mod
	frappe_mod.session = types.SimpleNamespace(sid=None)
	frappe_mod.local = types.SimpleNamespace()
	frappe_mod.log_error = lambda *args, **kwargs: None
	frappe_mod.throw = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("frappe.throw"))
	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.utils"] = utils_mod

	pdf_mod = types.ModuleType("print_designer.pdf")
	pdf_mod.get_host_url = lambda: "http://print.example/"
	sys.modules.setdefault("print_designer", types.ModuleType("print_designer"))
	sys.modules["print_designer.pdf"] = pdf_mod

	page = _load_module(
		"print_designer.pdf_generator.page_under_test",
		PACKAGE_ROOT / "pdf_generator" / "page.py",
	)
	generator = _load_module(
		"print_designer.pdf_generator.generator_under_test",
		PACKAGE_ROOT / "pdf_generator" / "generator.py",
	)
	return page, generator, frappe_mod


class FakeSession:
	def __init__(self):
		self.calls = []

	def send(self, method, params=None, session_id=None, return_future=False):
		self.calls.append((method, params or {}))
		return {"ok": True}, None

	def start_listener(self, *args, **kwargs):
		return ("listener", None)

	def wait_for_event(self, *args, **kwargs):
		return None

	def remove_listener(self, *args, **kwargs):
		return None


def make_page(page_module):
	page = page_module.Page.__new__(page_module.Page)
	page.session = FakeSession()
	page.session_id = "cdp-session"
	page.frame_id = "frame-1"
	page.target_id = "target-1"
	return page


class TestPrintFieldEscaping(unittest.TestCase):
	def test_document_text_field_script_is_not_executable(self):
		for fieldtype in ("Data", "Text", "Small Text"):
			doc = Document({"customer_name": JSON_SCRIPT}, {"customer_name": fieldtype})
			html = render_span({"fieldname": "customer_name", "fieldtype": fieldtype}, doc)
			assert_inert(self, html)

	def test_child_table_text_field_script_is_not_executable(self):
		row = Row({"description": JSON_SCRIPT}, {"description": "Text"})
		doc = Document({}, {})
		html = render_span(
			{"fieldname": "description", "fieldtype": "Text"},
			doc,
			row=row,
		)
		assert_inert(self, html)

	def test_linked_document_field_script_is_not_executable(self):
		doc = Document({"company_name": JSON_SCRIPT}, {"company_name": "Data"})
		html = render_span(
			{
				"fieldname": "company_name",
				"fieldtype": "Data",
				"doctype": "Company",
				"parentField": "company",
			},
			doc,
		)
		assert_inert(self, html)

	def test_old_schema_text_field_script_is_not_executable(self):
		doc = Document({"customer_name": JSON_SCRIPT}, {"customer_name": "Small Text"})
		field = {
			"is_static": False,
			"doctype": "",
			"fieldname": "customer_name",
			"fieldtype": "Small Text",
			"options": "",
			"is_labelled": False,
			"label": "",
			"suffix": None,
			"nextLine": False,
			"style": {},
			"labelStyle": {},
		}
		html = render_old_span(field, doc)
		assert_inert(self, html)

	def test_text_editor_keeps_formatting_and_drops_script(self):
		doc = Document({"terms": MARKUP_WITH_SCRIPT}, {"terms": "Text Editor"})
		html = render_span({"fieldname": "terms", "fieldtype": "Text Editor"}, doc)
		assert_inert(self, html)
		self.assertIsNotNone(BeautifulSoup(html, "html.parser").find("b"))

	def test_signature_url_cannot_introduce_handlers(self):
		doc = Document({"sig": SIGNATURE_BREAKOUT}, {"sig": "Signature"})
		html = render_span({"fieldname": "sig", "fieldtype": "Signature"}, doc)
		assert_inert(self, html)

	def test_image_field_src_cannot_introduce_handlers(self):
		doc = Document({"photo": SIGNATURE_BREAKOUT}, {})
		html = render_span(
			{"fieldname": "photo_field", "fieldtype": "Image", "options": "photo"},
			doc,
		)
		assert_inert(self, html)

	def test_dynamic_image_css_url_cannot_break_into_markup(self):
		doc = Document({}, {}, doctype="Sales Invoice")
		html = render_image(doc, "company_logo", IMAGE_BREAKOUT)
		assert_inert(self, html)

	def test_rendered_html_loaded_in_chrome_has_no_script(self):
		doc = Document({"customer_name": JSON_SCRIPT}, {"customer_name": "Small Text"})
		html = render_span({"fieldname": "customer_name", "fieldtype": "Small Text"}, doc)
		page_module, _generator, _frappe = load_pdf_modules()
		page = make_page(page_module)
		page.set_content(html)
		document_html = next(
			params["html"]
			for method, params in page.session.calls
			if method == "Page.setDocumentContent"
		)
		assert_inert(self, document_html)


class TestChromeSessionCookie(unittest.TestCase):
	def test_session_cookie_is_http_only_and_secure(self):
		page_module, _generator, frappe_mod = load_pdf_modules()
		frappe_mod.session.sid = SESSION_ID_PLACEHOLDER
		frappe_mod.local.request = object()
		page = make_page(page_module)
		page.set_cookies()
		cookie = next(
			params for method, params in page.session.calls if method == "Network.setCookie"
		)
		self.assertEqual(cookie["name"], "sid")
		self.assertEqual(cookie["value"], SESSION_ID_PLACEHOLDER)
		self.assertIs(cookie.get("httpOnly"), True)
		self.assertIs(cookie.get("secure"), True)


class TestChromeJavascript(unittest.TestCase):
	def test_pdf_browser_launches_with_javascript_disabled(self):
		_page, generator, _frappe = load_pdf_modules()
		generator.FrappePDFGenerator._instance = None
		process = generator.FrappePDFGenerator.__new__(generator.FrappePDFGenerator)
		process._chromium_path = "/tmp/headless_shell"
		process._chromium_process = None
		captured = {}

		def fake_popen(command_args, **kwargs):
			captured["command"] = list(command_args)
			return types.SimpleNamespace(pid=1, stdout=None, stderr=None, terminate=lambda: None)

		generator.subprocess.Popen = fake_popen
		process.start_chromium_process()
		command = captured["command"]
		self.assertIn("--disable-javascript", command)
		generator.FrappePDFGenerator._instance = None


if __name__ == "__main__":
	unittest.main()
