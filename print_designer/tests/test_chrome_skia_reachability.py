"""Reachability tests for the pinned headless Chrome build.

These tests fail while print_designer downloads Chrome older than
158.0.8127.107 and passes document HTML to that build with --no-sandbox.
They pass once that pin is upgraded. The HTML path itself is expected to
keep working after the upgrade.

Frappe is not installed in this suite. Modules it would import are stubbed.
Template and translation behavior below is the code those versions actually
run: this app's Jinja macros, and frappe 5f99434f translations.py.
"""

import base64
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path

# Chrome advisory: fixed in 158.0.8127.107. Playwright's next published
# Chromium build at or above that version is revision 1257 (Chrome 159.0.8154.33).
# Revision 1254 is Chrome 158.0.8127.18, which is still earlier than the fix.
MINIMUM_CHROME = (158, 0, 8127, 107)
MINIMUM_PLAYWRIGHT_CHROMIUM_BUILD = 1257

APP_ROOT = Path(__file__).resolve().parents[1]
JINJA_APP_ROOT = APP_ROOT / "print_designer"
ATTACKER_MARKUP = '<svg id="attacker-markup" xmlns="http://www.w3.org/2000/svg"></svg>'
EXTERNAL_SVG = "https://files.example/crafted.svg"


class _FormDict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


def _package(name):
	module = sys.modules.get(name)
	if module is None:
		module = types.ModuleType(name)
		sys.modules[name] = module
	module.__path__ = []
	module.__package__ = name
	return module


def _install_frappe_stub():
	if getattr(_install_frappe_stub, "done", False):
		return
	frappe = _package("frappe")
	utils = _package("frappe.utils")
	sync = _package("frappe.utils.synchronization")
	data = _package("frappe.utils.data")
	error = _package("frappe.utils.error")
	jinja_globals = _package("frappe.utils.jinja_globals")
	pdf = _package("frappe.utils.pdf")
	jinja = _package("frappe.utils.jinja")
	monitor = _package("frappe.monitor")
	model = _package("frappe.model")
	document = _package("frappe.model.document")
	custom = _package("frappe.custom")
	doctype = _package("frappe.custom.doctype")
	custom_field_pkg = _package("frappe.custom.doctype.custom_field")
	custom_field = _package("frappe.custom.doctype.custom_field.custom_field")
	property_setter_pkg = _package("frappe.custom.doctype.property_setter")
	property_setter = _package("frappe.custom.doctype.property_setter.property_setter")
	modules = _package("frappe.modules")
	import_file = _package("frappe.modules.import_file")
	translate = _package("frappe.translate")

	def whitelist(*_args, **_kwargs):
		def decorator(fn):
			return fn

		return decorator

	def filelock(*_args, **_kwargs):
		def decorator(fn):
			return fn

		return decorator

	def throw(msg, *_args, **_kwargs):
		raise RuntimeError(msg)

	frappe.utils = utils
	frappe.whitelist = whitelist
	frappe.throw = throw
	frappe.log_error = lambda *_a, **_k: None
	frappe.log = lambda *_a, **_k: None
	frappe.get_common_site_config = lambda: {}
	frappe.parse_json = lambda value: value
	frappe.get_cached_value = lambda *_a, **_k: "wkhtmltopdf"
	frappe.as_unicode = lambda value: str(value)
	frappe.local = types.SimpleNamespace(form_dict=_FormDict(), site="test-site", lang="en")
	frappe.request = None
	frappe.read_file = lambda *_a, **_k: ""
	frappe._ = lambda msg, *_a, **_k: msg

	utils.get_bench_path = lambda: "/tmp/print-designer-bench"
	utils.get_files_path = lambda *_a, **_k: "/tmp/files"
	utils.get_site_path = lambda *parts: "/tmp/site/" + "/".join(parts)
	utils.get_host_name = lambda: "print.example"
	utils.random_string = lambda n: "x" * n
	utils.is_html = lambda _msg: True
	utils.strip_html_tags = lambda _msg: "STRIPPED"

	data.get_url = lambda: "http://print.example"
	data.cint = lambda value: int(value or 0)
	error.log_error = lambda **_k: None
	jinja_globals.is_rtl = lambda: False
	pdf.pdf_body_html = lambda *_a, **_k: ""
	pdf.get_print_format_styles = lambda *_a, **_k: []
	pdf.toggle_visible_pdf = lambda *_a, **_k: None
	jinja.get_jenv = lambda: None
	monitor.add_data_to_monitor = lambda **_k: None
	document.BaseDocument = object
	custom_field.create_custom_fields = lambda *_a, **_k: None
	property_setter.make_property_setter = lambda *_a, **_k: None
	import_file.import_file_by_path = lambda *_a, **_k: None
	translate.get_all_translations = lambda _lang: {}
	sync.filelock = filelock
	websockets = _package("websockets")
	websockets.connect = None

	_install_frappe_stub.done = True


_install_frappe_stub()

from jinja2.loaders import BaseLoader  # noqa: E402

from print_designer.install import get_chromium_download_url  # noqa: E402
from print_designer.pdf_generator.generator import FrappePDFGenerator  # noqa: E402
from print_designer.pdf_generator.page import Page  # noqa: E402
from print_designer.pdf_generator.pdf import before_request, get_pdf  # noqa: E402
from print_designer.print_designer.page.print_designer.print_designer import (  # noqa: E402
	convert_css,
)


def _(msg: str, lang: str | None = None, context: str | None = None) -> str:
	"""Same body as frappe/utils/translations.py lines 4-37 at 5f99434f."""
	from frappe.translate import get_all_translations
	from frappe.utils import is_html, strip_html_tags

	import frappe

	if not hasattr(frappe.local, "lang"):
		frappe.local.lang = lang or "en"

	if not lang:
		lang = frappe.local.lang

	non_translated_string = msg

	if is_html(msg):
		msg = strip_html_tags(msg)

	msg = frappe.as_unicode(msg).strip()

	translated_string = ""

	all_translations = get_all_translations(lang)
	if context:
		string_key = f"{msg}:{context}"
		translated_string = all_translations.get(string_key)

	if not translated_string:
		translated_string = all_translations.get(msg)

	return translated_string or non_translated_string


class _AppTemplateLoader(BaseLoader):
	def get_source(self, environment, template):
		relative = template
		prefix = "print_designer/"
		if relative.startswith(prefix):
			relative = relative[len(prefix) :]
		path = JINJA_APP_ROOT / relative
		source = path.read_text(encoding="utf-8")
		return source, str(path), lambda: True


def _jinja_env():
	# FrappeSandboxedEnvironment() at frappe 5f99434f jinja.py:56 does not pass
	# autoescape. Jinja2 3.1.6 environment.py:312 defaults autoescape to False.
	from jinja2 import Environment

	env = Environment(loader=_AppTemplateLoader(), autoescape=False)
	env.globals["convert_css"] = convert_css
	env.globals["_"] = _
	return env


def _chrome_version_tuple(url):
	prefix = "https://storage.googleapis.com/chrome-for-testing-public/"
	if not url.startswith(prefix):
		raise AssertionError(f"expected a chrome-for-testing URL, got {url}")
	version = url[len(prefix) :].split("/", 1)[0]
	return tuple(int(part) for part in version.split("."))


def _playwright_build(url):
	prefix = "https://cdn.playwright.dev/dbazure/download/playwright/builds/chromium/"
	if not url.startswith(prefix):
		raise AssertionError(f"expected a Playwright Chromium URL, got {url}")
	return int(url[len(prefix) :].split("/", 1)[0])


def _download_url(platform_key):
	import print_designer.install as install

	original = install.calculate_platform
	install.calculate_platform = lambda: platform_key
	try:
		return get_chromium_download_url()
	finally:
		install.calculate_platform = original


class _RecordingSession:
	def __init__(self):
		self.calls = []
		self.listeners = []

	def send(self, method, params=None, session_id=None, return_future=False):
		self.calls.append({"method": method, "params": params, "return_future": return_future})
		if method == "Page.printToPDF":
			return {"stream": "pdf-stream"}, None
		if method == "IO.read":
			return {"data": b"%PDF-1.4\n", "eof": True}, None
		if method == "IO.close":
			return {}, None
		if method == "CSS.createStyleSheet":
			return {"styleSheetId": "sheet"}, None
		return {}, None

	def start_listener(self, event, callback, session_id, target_id, frame_id):
		self.listeners.append(
			{
				"event": event,
				"callback": callback,
				"session_id": session_id,
				"target_id": target_id,
				"frame_id": frame_id,
			}
		)
		return (event, None)

	def remove_listener(self, *_args, **_kwargs):
		return None

	def wait_for_event(self, *_args, **_kwargs):
		return None


def _new_page():
	page = Page.__new__(Page)
	page.session = _RecordingSession()
	page.session_id = "session"
	page.target_id = "target"
	page.frame_id = "frame"
	page.type = "body"
	page.options = {
		"paperWidth": 8.27,
		"paperHeight": 11.69,
		"marginLeft": 0,
		"marginRight": 0,
		"marginTop": 0,
		"marginBottom": 0,
	}
	return page


def _render_dynamic_text(value):
	class _Doc:
		def get_formatted(self, fieldname, *_args, **_kwargs):
			if fieldname != "description":
				raise AssertionError(fieldname)
			return value

	element = {
		"startY": 0,
		"startX": 0,
		"width": 120,
		"height": 40,
		"isFixedSize": True,
		"classes": [],
		"style": {},
		"dynamicContent": [
			{
				"is_static": False,
				"fieldname": "description",
				"fieldtype": "Text Editor",
				"style": {},
				"is_labelled": False,
			}
		],
	}
	env = _jinja_env()
	template = env.from_string(
		"{% from 'print_designer/page/print_designer/jinja/macros/dynamictext.html' import dynamictext with context %}"
		"{{ dynamictext(element, {}, 'fixed') }}"
	)
	return template.render(
		element=element,
		doc=_Doc(),
		settings={"page": {"width": 800, "marginLeft": 0, "marginRight": 0}},
	)


def _render_image(file_url):
	class _Doc:
		def get(self, _fieldname):
			return None

	element = {
		"startY": 0,
		"startX": 0,
		"width": 80,
		"height": 80,
		"classes": [],
		"style": {},
		"image": {"file_url": file_url},
	}
	env = _jinja_env()
	template = env.from_string(
		"{% from 'print_designer/page/print_designer/jinja/macros/image.html' import image with context %}"
		"{{ image(element) }}"
	)
	return template.render(element=element, doc=_Doc(), frappe=types.SimpleNamespace(get_url=lambda: ""))


class ChromeSkiaReachabilityTest(unittest.TestCase):
	def test_document_markup_is_rasterized_by_patched_chrome(self):
		html = _render_dynamic_text(ATTACKER_MARKUP)
		self.assertIn(ATTACKER_MARKUP, html)
		self.assertNotIn("&lt;svg", html)

		page = _new_page()
		for part in ("body", "header", "footer"):
			page.type = part
			page.set_content(f"<section id='{part}'>{html}</section>")

		document_commands = [
			call
			for call in page.session.calls
			if call["method"] == "Page.setDocumentContent"
		]
		self.assertEqual(len(document_commands), 3)
		for call in document_commands:
			self.assertIn(ATTACKER_MARKUP, call["params"]["html"])

		page.generate_pdf(raw=True)
		print_calls = [call for call in page.session.calls if call["method"] == "Page.printToPDF"]
		self.assertEqual(len(print_calls), 1)

		launched = []

		def capture_popen(command, **_kwargs):
			launched.append(command)
			return types.SimpleNamespace(
				stdout=types.SimpleNamespace(readline=lambda: ""),
				stderr=types.SimpleNamespace(readline=lambda: ""),
				terminate=lambda: None,
			)

		generator = object.__new__(FrappePDFGenerator)
		generator._chromium_path = os.path.join(
			"/tmp/print-designer-bench", "chromium", "chrome-linux", "headless_shell"
		)
		original_popen = subprocess.Popen
		subprocess.Popen = capture_popen
		try:
			generator.start_chromium_process()
		finally:
			subprocess.Popen = original_popen

		self.assertEqual(len(launched), 1)
		command = launched[0]
		self.assertEqual(command[0], generator._chromium_path)
		self.assertIn("--no-sandbox", command)

		for platform_key in ("linux64", "mac-arm64", "mac-x64", "win32", "win64"):
			version = _chrome_version_tuple(_download_url(platform_key))
			self.assertGreaterEqual(
				version,
				MINIMUM_CHROME,
				f"{platform_key} still downloads Chrome {version}",
			)

	def test_linux_arm_playwright_build_is_patched(self):
		for platform_key in (
			"ubuntu22.04-arm64",
			"ubuntu24.04-arm64",
			"debian11-arm64",
			"debian12-arm64",
		):
			build = _playwright_build(_download_url(platform_key))
			self.assertGreaterEqual(
				build,
				MINIMUM_PLAYWRIGHT_CHROMIUM_BUILD,
				f"{platform_key} still downloads Playwright Chromium build {build}",
			)

	def test_caller_can_select_chrome_for_a_wkhtmltopdf_format(self):
		import frappe

		import print_designer.pdf_generator.pdf as pdf_module

		created = []

		class _Generator:
			def __init__(self):
				created.append(True)

		original = pdf_module.FrappePDFGenerator
		pdf_module.FrappePDFGenerator = _Generator
		frappe.local.form_dict = _FormDict()
		frappe.request = types.SimpleNamespace(
			path="/api/method/frappe.utils.print_format.download_pdf",
			args={"pdf_generator": "chrome", "format": "Standard"},
		)
		frappe.get_cached_value = lambda *_a, **_k: "wkhtmltopdf"
		try:
			before_request()
		finally:
			pdf_module.FrappePDFGenerator = original
		self.assertEqual(frappe.local.form_dict.pdf_generator, "chrome")
		self.assertEqual(created, [True])

	def test_get_pdf_forwards_only_chrome_html(self):
		import print_designer.pdf_generator.pdf as pdf_module

		seen = {}

		class _Generator:
			def __init__(self):
				seen["generator"] = True

		class _Browser:
			def __init__(self, generator, print_format, html, options):
				seen["html"] = html
				seen["print_format"] = print_format
				seen["options"] = options

		class _Transformer:
			def __init__(self, browser):
				seen["browser"] = browser

			def transform_pdf(self, output=None):
				seen["output"] = output
				return b"pdf"

		originals = (
			pdf_module.FrappePDFGenerator,
			pdf_module.Browser,
			pdf_module.PDFTransformer,
		)
		pdf_module.FrappePDFGenerator = _Generator
		pdf_module.Browser = _Browser
		pdf_module.PDFTransformer = _Transformer
		try:
			self.assertIsNone(get_pdf("Standard", ATTACKER_MARKUP, {}, None, pdf_generator=None))
			self.assertNotIn("html", seen)
			result = get_pdf(
				"Standard",
				ATTACKER_MARKUP,
				{"page-size": "A4"},
				"output",
				pdf_generator="chrome",
			)
		finally:
			(
				pdf_module.FrappePDFGenerator,
				pdf_module.Browser,
				pdf_module.PDFTransformer,
			) = originals

		self.assertEqual(result, b"pdf")
		self.assertEqual(seen["html"], ATTACKER_MARKUP)
		self.assertEqual(seen["print_format"], "Standard")
		self.assertTrue(seen["generator"])

	def test_untranslated_print_string_keeps_markup(self):
		# frappe.utils.is_html is stubbed to True and strip_html_tags returns
		# "STRIPPED". translations.py still returns the original string when
		# the catalog has no entry.
		self.assertEqual(_(ATTACKER_MARKUP), ATTACKER_MARKUP)
		self.assertNotEqual(_(ATTACKER_MARKUP), "STRIPPED")

	def test_image_url_and_fetched_svg_reach_chrome(self):
		import frappe

		html = _render_image(EXTERNAL_SVG)
		self.assertIn(EXTERNAL_SVG, html)

		frappe.request = types.SimpleNamespace(host_url="http://print.example/")
		svg = b"<svg id='file-svg'></svg>"
		frappe.read_file = lambda path, as_base64=False: (
			base64.b64encode(svg).decode() if as_base64 else svg
		)

		page = _new_page()
		page.set_content(html)
		listener = next(
			item for item in page.session.listeners if item["event"] == "Fetch.requestPaused"
		)

		listener["callback"](
			None,
			{"params": {"requestId": "external", "request": {"url": EXTERNAL_SVG}}},
		)
		continued = [
			call
			for call in page.session.calls
			if call["method"] == "Fetch.continueRequest" and call["params"]["requestId"] == "external"
		]
		self.assertEqual(len(continued), 1)

		listener["callback"](
			None,
			{
				"params": {
					"requestId": "local-svg",
					"request": {"url": "http://print.example/files/crafted.svg?v=1"},
				}
			},
		)
		fulfilled = [
			call
			for call in page.session.calls
			if call["method"] == "Fetch.fulfillRequest" and call["params"]["requestId"] == "local-svg"
		]
		self.assertEqual(len(fulfilled), 1)
		body = fulfilled[0]["params"]["body"]
		self.assertEqual(base64.b64decode(body), svg)
		self.assertEqual(
			fulfilled[0]["params"]["responseHeaders"],
			[{"name": "Content-Type", "value": "image/svg+xml"}],
		)

	def test_debug_launch_is_also_unsandboxed(self):
		import frappe

		frappe.local.site = "test-site"
		launched = []

		def capture_popen(command, **_kwargs):
			launched.append(command)
			return types.SimpleNamespace(terminate=lambda: None)

		generator = object.__new__(FrappePDFGenerator)
		generator._chromium_path = "/tmp/unused"
		original_popen = subprocess.Popen
		subprocess.Popen = capture_popen
		try:
			generator.start_chromium_process(debug=True)
		finally:
			subprocess.Popen = original_popen

		self.assertIn("--no-sandbox", launched[0])


if __name__ == "__main__":
	unittest.main()
