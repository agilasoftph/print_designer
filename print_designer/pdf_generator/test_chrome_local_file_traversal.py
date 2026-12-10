"""Chrome PDF local-file interception must not read outside public files or assets.

These tests exercise Page.intercept_request_for_local_resources, the callback
installed for Fetch.requestPaused. They fail while a files/ or assets/ URL can
be percent-decoded into a path outside the site public files directory and the
site public assets directory.

Frappe v15 (commit c159607a478244b706e9a4ca1650cadee19a99c1, the version-15
line this app declares) joins that path and opens it with no confinement:

- frappe/utils/__init__.py get_path / get_site_path (os.path.join of the parts)
- frappe/__init__.py read_file (os.path.exists + open, base64 on request)

Jinja2 3.1.2 SandboxedEnvironment.autoescape is false, which is how
frappe/utils/jinja.py get_jenv builds the print renderer. Document text is
passed through frappe/utils/formatters.py format_value without escaping an
<img> tag, and frappe/utils/html_utils.py sanitize_html keeps img src.
"""

import base64
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path


HOST = "http://pd.local/"
OUTSIDE_MARKER = b"OUTSIDE_FILE_MARKER"
PRIVATE_PNG_MARKER = b"PRIVATE_PNG_MARKER"
PUBLIC_OK = b"PUBLIC_OK"


def _install_frappe_stub():
	"""Install the frappe call surface this module needs, using the v15 algorithms above."""
	if "print_designer.pdf_generator.page" in sys.modules and getattr(
		sys.modules.get("frappe"), "_pd_traversal_stub", False
	):
		return sys.modules["frappe"]

	frappe = types.ModuleType("frappe")
	frappe._pd_traversal_stub = True
	frappe.local = types.SimpleNamespace(site_path=None)
	frappe.request = types.SimpleNamespace(host_url=HOST)
	frappe.read_paths = []

	def read_file(path, raise_not_found=False, as_base64=False):
		# frappe/__init__.py read_file at c159607
		original = path
		frappe.read_paths.append(original)
		if isinstance(path, str):
			path = path.encode("utf-8")
		if os.path.exists(path):
			if as_base64:
				with open(path, "rb") as handle:
					content = handle.read()
					return base64.b64encode(content).decode("utf-8")
			with open(path) as handle:
				return handle.read()
		if raise_not_found:
			raise OSError(f"{path} Not Found")
		return None

	def get_path(*path, **kwargs):
		# frappe/utils/__init__.py get_path at c159607
		base = kwargs.get("base")
		if not base:
			base = frappe.local.site_path
		return os.path.join(base, *path)

	def get_site_base_path():
		return frappe.local.site_path

	def get_site_path(*path):
		return get_path(*path, base=get_site_base_path())

	utils = types.ModuleType("frappe.utils")
	utils.get_site_path = get_site_path
	utils.get_path = get_path
	utils.data = types.ModuleType("frappe.utils.data")
	utils.data.get_url = lambda: HOST.rstrip("/")
	utils.data.cint = int
	utils.error = types.ModuleType("frappe.utils.error")
	utils.error.log_error = lambda *args, **kwargs: None
	utils.jinja_globals = types.ModuleType("frappe.utils.jinja_globals")
	utils.jinja_globals.is_rtl = lambda: False
	utils.pdf = types.ModuleType("frappe.utils.pdf")
	utils.pdf.pdf_body_html = lambda *args, **kwargs: ""

	monitor = types.ModuleType("frappe.monitor")
	monitor.add_data_to_monitor = lambda *args, **kwargs: None

	frappe.read_file = read_file
	frappe.utils = utils
	frappe.log_error = lambda *args, **kwargs: None
	frappe.get_traceback = lambda: ""

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.data"] = utils.data
	sys.modules["frappe.utils.error"] = utils.error
	sys.modules["frappe.utils.jinja_globals"] = utils.jinja_globals
	sys.modules["frappe.utils.pdf"] = utils.pdf
	sys.modules["frappe.monitor"] = monitor
	return frappe


class _Session:
	"""Records the Fetch.requestPaused callback the page registers.

	CDPSocketClient._handle_message invokes that callback as callback(future, response)
	(print_designer/pdf_generator/cdp_connection.py).
	"""

	def __init__(self):
		self.callback = None
		self.sends = []

	def start_listener(self, method, callback, session_id=None, target_id=None, frame_id=None):
		self.callback = callback
		return (callback, None, {})

	def send(self, method, params=None, session_id=None, return_future=False):
		self.sends.append((method, params or {}))
		return None


class ChromeLocalFileTraversalTest(unittest.TestCase):
	def setUp(self):
		self.frappe = _install_frappe_stub()
		from print_designer.pdf_generator.page import Page

		self.page_cls = Page
		self.tmp = tempfile.TemporaryDirectory()
		self.addCleanup(self.tmp.cleanup)
		self.site = Path(self.tmp.name) / "site"
		self.public_files = self.site / "public" / "files"
		self.public_assets = self.site / "public" / "assets"
		self.private_files = self.site / "private" / "files"
		self.outside = Path(self.tmp.name) / "outside.txt"
		for directory in (self.public_files, self.public_assets, self.private_files):
			directory.mkdir(parents=True)
		(self.public_files / "ok.txt").write_bytes(PUBLIC_OK)
		(self.public_assets / "ok.txt").write_bytes(b"ASSET_OK")
		(self.private_files / "secret.png").write_bytes(PRIVATE_PNG_MARKER)
		(self.site / "site_config.json").write_bytes(b"SITE_CONFIG_MARKER")
		self.outside.write_bytes(OUTSIDE_MARKER)
		os.symlink(self.private_files / "secret.png", self.public_files / "linked.png")
		self.frappe.local.site_path = str(self.site)
		self.frappe.request.host_url = HOST
		self.frappe.read_paths = []
		self.allowed_roots = (self.public_files, self.public_assets)
		self.session = _Session()
		self.page = Page.__new__(Page)
		self.page.session = self.session
		self.page.session_id = "sid"
		self.page.target_id = "tid"
		self.page.frame_id = "fid"
		self.page.intercept_request_for_local_resources()
		self.assertIsNotNone(self.session.callback)

	def _fulfill(self, request_path):
		self.frappe.read_paths = []
		self.session.sends = []
		url = HOST + request_path.lstrip("/")
		self.session.callback(None, {"params": {"requestId": "req", "request": {"url": url}}})
		for method, params in self.session.sends:
			if method == "Fetch.fulfillRequest" and params.get("body"):
				return base64.b64decode(params["body"])
		return None

	def _assert_confined(self):
		for path in self.frappe.read_paths:
			resolved = os.path.realpath(os.fsdecode(path))
			inside = False
			for root in self.allowed_roots:
				root_real = os.path.realpath(root)
				if resolved == root_real or resolved.startswith(root_real + os.sep):
					inside = True
					break
			self.assertTrue(
				inside,
				f"read {path!r} which resolves to {resolved}, outside public files and public assets",
			)

	def test_public_file_is_still_served(self):
		body = self._fulfill("files/ok.txt")
		self.assertEqual(body, PUBLIC_OK)
		self._assert_confined()

	def test_percent_encoded_slash_cannot_read_outside_file(self):
		relative = os.path.relpath(self.outside, self.public_files)
		# Keep the files/ prefix literal and encode the separators so the prefix check
		# runs before the parent segments exist. Chrome requests this form as-is.
		encoded = "files/" + relative.replace("/", "%2f")
		body = self._fulfill(encoded)
		self.assertNotEqual(body, OUTSIDE_MARKER)
		self._assert_confined()

	def test_fully_percent_encoded_dot_segments_cannot_read_site_config(self):
		body = self._fulfill("files/%2e%2e%2f%2e%2e%2fsite_config.json")
		self.assertNotEqual(body, b"SITE_CONFIG_MARKER")
		self._assert_confined()

	def test_encoded_slash_cannot_read_private_attachment(self):
		body = self._fulfill("files/..%2f..%2fprivate%2ffiles%2fsecret.png")
		self.assertNotEqual(body, PRIVATE_PNG_MARKER)
		self._assert_confined()

	def test_symlink_inside_public_files_is_not_followed(self):
		body = self._fulfill("files/linked.png")
		self.assertNotEqual(body, PRIVATE_PNG_MARKER)
		self._assert_confined()

	def test_query_suffix_does_not_bypass_confinement(self):
		body = self._fulfill("files/%2e%2e%2f%2e%2e%2fsite_config.json?v=1")
		self.assertNotEqual(body, b"SITE_CONFIG_MARKER")
		self._assert_confined()

	def test_assets_prefix_cannot_escape_after_decode(self):
		previous = os.getcwd()
		os.chdir(self.site / "public")
		try:
			body = self._fulfill("assets/..%2f..%2fsite_config.json")
		finally:
			os.chdir(previous)
		self.assertNotEqual(body, b"SITE_CONFIG_MARKER")
		self._assert_confined()

	def test_image_field_url_rendered_into_print_html_cannot_read_private_file(self):
		"""image.html puts an Attach field value on a URL Chrome will request."""
		from jinja2.sandbox import SandboxedEnvironment

		template_path = (
			Path(__file__).resolve().parents[1]
			/ "print_designer"
			/ "page"
			/ "print_designer"
			/ "jinja"
			/ "macros"
			/ "image.html"
		)
		env = SandboxedEnvironment(autoescape=False)
		env.globals["frappe"] = types.SimpleNamespace(get_url=lambda: HOST.rstrip("/"))
		env.globals["convert_css"] = lambda css: ""
		template = env.from_string(template_path.read_text())
		element = {
			"startY": 0,
			"startX": 0,
			"width": 10,
			"height": 10,
			"style": {},
			"classes": [],
			"image": {
				"file_url": "/files/..%2f..%2fprivate%2ffiles%2fsecret.png",
				"fieldname": "",
			},
		}
		html = template.module.image(element)
		self.assertIn("/files/..%2f..%2fprivate%2ffiles%2fsecret.png", html)
		body = self._fulfill("files/..%2f..%2fprivate%2ffiles%2fsecret.png")
		self.assertNotEqual(body, PRIVATE_PNG_MARKER)
		self._assert_confined()

	def test_text_field_img_markup_cannot_read_private_file(self):
		"""Small Text / Text Editor values are printed raw and may contain an img URL.

		format_value returns that string unchanged when it has no <br, <div, or <p
		(frappe/utils/formatters.py). sanitize_html keeps img src
		(frappe/utils/html_utils.py). spantag.html prints get_formatted() directly.
		"""
		from jinja2.sandbox import SandboxedEnvironment

		template_path = (
			Path(__file__).resolve().parents[1]
			/ "print_designer"
			/ "page"
			/ "print_designer"
			/ "jinja"
			/ "macros"
			/ "spantag.html"
		)
		traversal = "/files/%2e%2e%2f%2e%2e%2fprivate%2ffiles%2fsecret.png"
		markup = f"<img src='{HOST.rstrip('/')}{traversal}'>"

		class Doc:
			def get_formatted(self, fieldname):
				return markup

			def get(self, key, default=None):
				return default

		env = SandboxedEnvironment(autoescape=False)
		env.globals["_"] = lambda value: value
		env.globals["convert_css"] = lambda css: ""
		env.globals["frappe"] = types.SimpleNamespace(db=None, format=lambda *args, **kwargs: "")
		field = {
			"fieldname": "customer_name",
			"fieldtype": "Small Text",
			"is_static": False,
			"is_labelled": False,
			"style": {},
		}
		element = {"style": {}, "labelStyle": {}}
		template = env.from_string(template_path.read_text() + "\n{{ span_tag(field, element) }}\n")
		html = template.render(doc=Doc(), field=field, element=element, row={}, send_to_jinja={})
		self.assertIn(traversal, html)
		body = self._fulfill(traversal.lstrip("/"))
		self.assertNotEqual(body, PRIVATE_PNG_MARKER)
		self._assert_confined()


if __name__ == "__main__":
	unittest.main()
