"""Chromium must not start for a PDF download until print permission is granted.

Run from the repository root:

    PYTHONPATH=. python3 -m unittest print_designer.pdf_generator.test_preauth_chromium_launch

The download method confirms print permission only after Frappe has already run
before_request hooks. These tests drive that order. They fail while a refused
request still launches the headless Chromium process.
"""

import importlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path


DOWNLOAD_PDF_PATH = "/api/method/frappe.utils.print_format.download_pdf"
PRINTVIEW_PATH = "/printview"


def _real_frappe_installed():
	spec = importlib.util.find_spec("frappe")
	if spec is None or not spec.origin:
		return False
	return spec.origin.endswith("frappe/__init__.py") or spec.origin.endswith("frappe/__init__.pyc")


def _install_frappe_stub():
	"""Provide the frappe attributes this app imports.

	get_cached_value follows frappe/__init__.py at v15 commit 60f7223: a missing
	Print Format raises DoesNotExistError inside get_doc, and get_cached_value
	turns that into None. get_common_site_config follows frappe/__init__.py and
	returns the common site config file, or an empty dict when it is absent.
	get_bench_path follows frappe/utils/__init__.py and prefers FRAPPE_BENCH_ROOT.
	"""

	def ensure(name, package=False):
		if name in sys.modules:
			module = sys.modules[name]
		else:
			module = types.ModuleType(name)
			sys.modules[name] = module
		if package:
			module.__path__ = []
		parent, _, attr = name.rpartition(".")
		if parent and parent in sys.modules:
			setattr(sys.modules[parent], attr, module)
		return module

	frappe_mod = ensure("frappe", package=True)
	utils_mod = ensure("frappe.utils", package=True)
	data_mod = ensure("frappe.utils.data")
	pdf_mod = ensure("frappe.utils.pdf")
	error_mod = ensure("frappe.utils.error")
	jinja_mod = ensure("frappe.utils.jinja")
	jinja_globals_mod = ensure("frappe.utils.jinja_globals")
	monitor_mod = ensure("frappe.monitor")
	document_mod = ensure("frappe.model", package=True)
	document_mod = ensure("frappe.model.document")

	class Local:
		pass

	class Session:
		user = "Guest"

	class LocalProxy:
		# frappe/__init__.py binds frappe.request to local("request"), a proxy
		# for the attribute on the werkzeug Local created at frappe/__init__.py:87-178.
		def __init__(self, namespace, name):
			object.__setattr__(self, "_namespace", namespace)
			object.__setattr__(self, "_name", name)

		def _target(self):
			return getattr(object.__getattribute__(self, "_namespace"), object.__getattribute__(self, "_name"))

		def __getattr__(self, key):
			return getattr(self._target(), key)

		def __setattr__(self, key, value):
			setattr(self._target(), key, value)

	namespace = Local()
	namespace.session = Session()
	namespace.flags = types.SimpleNamespace()
	frappe_mod.local = namespace
	frappe_mod.request = LocalProxy(namespace, "request")
	frappe_mod.session = LocalProxy(namespace, "session")
	frappe_mod.flags = LocalProxy(namespace, "flags")

	def whitelist(*_args, **_kwargs):
		def decorator(fn):
			return fn

		return decorator

	def throw(msg=None, exc=None, **_kwargs):
		if isinstance(exc, BaseException):
			raise exc
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(str(msg) if msg is not None else "")
		raise RuntimeError(msg)

	def get_common_site_config(sites_path=None):
		sites_path = sites_path or getattr(frappe_mod.local, "sites_path", None)
		if not sites_path:
			return {}
		config_path = os.path.join(sites_path, "common_site_config.json")
		if os.path.exists(config_path):
			with open(config_path) as config_file:
				return json.load(config_file)
		return {}

	def get_cached_value(doctype, name, fieldname="name", as_dict=False):
		formats = getattr(frappe_mod.local, "print_formats", {})
		if doctype != "Print Format" or not isinstance(name, str) or name not in formats:
			return None
		value = formats[name]
		if isinstance(fieldname, str):
			return value.get(fieldname)
		return [value.get(field) for field in fieldname]

	def get_bench_path():
		return os.environ.get("FRAPPE_BENCH_ROOT") or os.path.realpath(
			os.path.join(os.path.dirname(frappe_mod.__file__ or "."), "..", "..", "..")
		)

	frappe_mod.whitelist = whitelist
	frappe_mod.throw = throw
	frappe_mod.warn = lambda *_args, **_kwargs: None
	frappe_mod.log = lambda *_args, **_kwargs: None
	frappe_mod.log_error = lambda *_args, **_kwargs: None
	frappe_mod.get_common_site_config = get_common_site_config
	frappe_mod.get_cached_value = get_cached_value
	utils_mod.get_bench_path = get_bench_path
	utils_mod.random_string = lambda length=10: "x" * length
	data_mod.cint = lambda value=0: int(value or 0)
	data_mod.get_url = lambda *_args, **_kwargs: "http://print-designer.localhost"
	pdf_mod.get_print_format_styles = lambda *_args, **_kwargs: ""
	pdf_mod.toggle_visible_pdf = lambda *_args, **_kwargs: None
	pdf_mod.pdf_body_html = lambda *_args, **_kwargs: ""
	error_mod.log_error = lambda *_args, **_kwargs: None
	jinja_mod.get_jenv = lambda *_args, **_kwargs: None
	jinja_globals_mod.is_rtl = lambda: False
	monitor_mod.add_data_to_monitor = lambda *_args, **_kwargs: None
	document_mod.BaseDocument = type("BaseDocument", (), {})
	return frappe_mod


if not _real_frappe_installed():
	_install_frappe_stub()

import frappe  # noqa: E402

from print_designer.hooks import after_request as AFTER_REQUEST_HOOKS  # noqa: E402
from print_designer.hooks import before_request as BEFORE_REQUEST_HOOKS  # noqa: E402
from print_designer.hooks import pdf_generator as PDF_GENERATOR_HOOK  # noqa: E402
from print_designer.pdf_generator.generator import FrappePDFGenerator  # noqa: E402
from print_designer.pdf_generator import generator as generator_module  # noqa: E402
from print_designer.pdf_generator import pdf as pdf_module  # noqa: E402


class _FormDict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


class _Request:
	def __init__(self, path, args):
		self.path = path
		self.method = "GET"
		self.headers = {}
		self.args = dict(args)


def _hook_paths(value):
	if not value:
		return []
	if isinstance(value, str):
		return [value]
	return list(value)


def _print_format_value(doctype, name, fieldname="name", as_dict=False):
	# Missing names follow get_cached_value: DoesNotExistError becomes None.
	formats = getattr(frappe.local, "print_formats", {})
	if doctype != "Print Format" or not isinstance(name, str) or name not in formats:
		return None
	value = formats[name]
	if isinstance(fieldname, str):
		return value.get(fieldname)
	return [value.get(field) for field in fieldname]


def _call_hook(hook_path):
	module_name, function_name = hook_path.rsplit(".", 1)
	function = getattr(importlib.import_module(module_name), function_name)
	# frappe.call drops keyword arguments the target does not accept.
	return function()


class PreauthChromiumLaunchTest(unittest.TestCase):
	def setUp(self):
		self.temp_dir = tempfile.TemporaryDirectory()
		root = Path(self.temp_dir.name)
		self.bench_path = root / "bench"
		self.sites_path = root / "sites"
		self.launch_log = root / "chromium-launches.log"
		self.sites_path.mkdir()
		(self.sites_path / "common_site_config.json").write_text("{}\n")
		relative_executable = FrappePDFGenerator.EXECUTABLE_PATHS[platform.system().lower()]
		self.chromium_path = self.bench_path.joinpath("chromium", *relative_executable)
		self.chromium_path.parent.mkdir(parents=True)
		self.chromium_path.write_text(
			"#!/usr/bin/env python3\n"
			"import os, sys, time\n"
			"log = os.environ['PD_CHROMIUM_LAUNCH_LOG']\n"
			"with open(log, 'a', encoding='utf-8') as handle:\n"
			"    handle.write(' '.join(sys.argv) + '\\n')\n"
			"time.sleep(60)\n"
		)
		self.chromium_path.chmod(0o755)
		self.previous_bench_root = os.environ.get("FRAPPE_BENCH_ROOT")
		self.previous_launch_log = os.environ.get("PD_CHROMIUM_LAUNCH_LOG")
		os.environ["FRAPPE_BENCH_ROOT"] = str(self.bench_path)
		os.environ["PD_CHROMIUM_LAUNCH_LOG"] = str(self.launch_log)
		frappe.local.sites_path = str(self.sites_path)
		frappe.local.print_formats = {
			"Standard": {"pdf_generator": "wkhtmltopdf"},
			"Chrome Format": {"pdf_generator": "chrome"},
		}
		self.events = []
		self.spawned_argv = []
		self.live_cmdlines = []
		self.processes = []
		self._real_popen = generator_module.subprocess.Popen
		generator_module.subprocess.Popen = self._tracking_popen
		FrappePDFGenerator._instance = None
		self.permitted = set()
		self._original_get_cached_value = frappe.get_cached_value
		frappe.get_cached_value = _print_format_value

	def tearDown(self):
		generator_module.subprocess.Popen = self._real_popen
		frappe.get_cached_value = self._original_get_cached_value
		FrappePDFGenerator._instance = None
		for process in self.processes:
			if process.poll() is None:
				process.terminate()
				try:
					process.wait(timeout=2)
				except subprocess.TimeoutExpired:
					process.kill()
		if self.previous_bench_root is None:
			os.environ.pop("FRAPPE_BENCH_ROOT", None)
		else:
			os.environ["FRAPPE_BENCH_ROOT"] = self.previous_bench_root
		if self.previous_launch_log is None:
			os.environ.pop("PD_CHROMIUM_LAUNCH_LOG", None)
		else:
			os.environ["PD_CHROMIUM_LAUNCH_LOG"] = self.previous_launch_log
		self.temp_dir.cleanup()

	def _tracking_popen(self, *args, **kwargs):
		argv = list(args[0] if args else kwargs.get("args") or [])
		self.events.append("spawn")
		self.spawned_argv.append(argv)
		process = self._real_popen(*args, **kwargs)
		self.processes.append(process)
		cmdline = ""
		for _ in range(50):
			cmdline_path = Path(f"/proc/{process.pid}/cmdline")
			if cmdline_path.exists():
				cmdline = cmdline_path.read_bytes().replace(b"\x00", b" ").decode().strip()
				if "--headless" in cmdline:
					break
			if process.poll() is not None:
				break
			time.sleep(0.01)
		self.live_cmdlines.append(cmdline)
		return process

	def _form_dict(self, args):
		if hasattr(frappe, "_dict"):
			return frappe._dict(args)
		return _FormDict(args)

	def _print_allowed(self, user, doctype, name):
		# validate_print_permission allows the request only when the same document
		# has both read and print permission. Guest has neither unless granted here.
		return (user, doctype, name) in self.permitted

	def _service(self, path, query, user="Guest"):
		"""Replay the request stages that decide this launch.

		init_request authenticates (no cookie becomes Guest) and then calls
		before_request hooks. The router reaches download_pdf afterwards, and
		that method calls validate_print_permission before get_print.
		after_request hooks run in the request finalizer.
		"""
		frappe.session.user = user
		frappe.local.request = _Request(path, query)
		frappe.local.form_dict = self._form_dict(query)
		for hook_path in _hook_paths(BEFORE_REQUEST_HOOKS):
			_call_hook(hook_path)

		refused = path != DOWNLOAD_PDF_PATH
		doctype = query.get("doctype")
		name = query.get("name")
		if path == DOWNLOAD_PDF_PATH and (not doctype or not name or not self._print_allowed(user, doctype, name)):
			refused = True

		if refused:
			self.events.append("refused")
		else:
			self.events.append("granted")
			generator_name = frappe.local.form_dict.get("pdf_generator") or "wkhtmltopdf"
			if generator_name == "chrome":
				original_browser = pdf_module.Browser

				class _BrowserStoppedAfterLaunch:
					def __init__(self, *_args, **_kwargs):
						raise RuntimeError("stop after the generator launches")

				pdf_module.Browser = _BrowserStoppedAfterLaunch
				try:
					for hook_path in _hook_paths(PDF_GENERATOR_HOOK):
						module_name, function_name = hook_path.rsplit(".", 1)
						function = getattr(importlib.import_module(module_name), function_name)
						try:
							function(
								print_format=query.get("format"),
								html="<html></html>",
								options={},
								output=None,
								pdf_generator=generator_name,
							)
						except RuntimeError as exc:
							if str(exc) != "stop after the generator launches":
								raise
				finally:
					pdf_module.Browser = original_browser

		for hook_path in _hook_paths(AFTER_REQUEST_HOOKS):
			_call_hook(hook_path)

	def _assert_launch_policy(self, expect_spawn):
		if "spawn" in self.events:
			self.assertEqual(len(self.live_cmdlines), len(self.spawned_argv))
			for argv, cmdline in zip(self.spawned_argv, self.live_cmdlines, strict=True):
				self.assertEqual(argv[0], str(self.chromium_path))
				self.assertIn("--headless", argv)
				self.assertIn(str(self.chromium_path), cmdline)
				self.assertIn("--headless", cmdline)
		decision = next(event for event in self.events if event in ("granted", "refused"))
		early = [
			index
			for index, event in enumerate(self.events)
			if event == "spawn" and index < self.events.index(decision)
		]
		detail = f"events={self.events} cmdlines={self.live_cmdlines}"
		if decision == "refused":
			self.assertFalse(self.spawned_argv, "refused download launched Chromium: " + detail)
			self.assertFalse(early, detail)
			return
		self.assertFalse(early, "Chromium launched before print permission: " + detail)
		if expect_spawn:
			self.assertTrue(self.spawned_argv, "permitted chrome download did not launch Chromium: " + detail)
		else:
			self.assertFalse(self.spawned_argv, detail)

	def test_guest_chrome_query_without_document_does_not_launch(self):
		self._service(DOWNLOAD_PDF_PATH, {"pdf_generator": "chrome"})
		self._assert_launch_policy(expect_spawn=False)

	def test_guest_chrome_query_for_unpermitted_document_does_not_launch(self):
		self._service(
			DOWNLOAD_PDF_PATH,
			{
				"doctype": "Sales Invoice",
				"name": "SINV-0001",
				"format": "Standard",
				"pdf_generator": "chrome",
			},
		)
		self._assert_launch_policy(expect_spawn=False)

	def test_chrome_query_overrides_non_chrome_format_before_permission(self):
		self._service(
			DOWNLOAD_PDF_PATH,
			{"doctype": "Sales Invoice", "name": "SINV-0001", "format": "Standard", "pdf_generator": "chrome"},
		)
		self._assert_launch_policy(expect_spawn=False)

	def test_chrome_format_without_query_does_not_launch_for_guest(self):
		self._service(
			DOWNLOAD_PDF_PATH,
			{"doctype": "Sales Invoice", "name": "SINV-0001", "format": "Chrome Format"},
		)
		self._assert_launch_policy(expect_spawn=False)

	def test_user_permitted_for_another_document_does_not_launch(self):
		self.permitted.add(("alice@example.com", "Note", "NOTE-0001"))
		self._service(
			DOWNLOAD_PDF_PATH,
			{
				"doctype": "Sales Invoice",
				"name": "SINV-0001",
				"format": "Chrome Format",
				"pdf_generator": "chrome",
			},
			user="alice@example.com",
		)
		self._assert_launch_policy(expect_spawn=False)

	def test_repeated_guest_requests_do_not_launch(self):
		for _ in range(2):
			self._service(DOWNLOAD_PDF_PATH, {"pdf_generator": "chrome"})
		self._assert_launch_policy(expect_spawn=False)
		self.assertEqual(self.events.count("refused"), 2)

	def test_printview_does_not_launch_chromium(self):
		self._service(PRINTVIEW_PATH, {"doctype": "Sales Invoice", "name": "SINV-0001", "pdf_generator": "chrome"})
		self._assert_launch_policy(expect_spawn=False)

	def test_wkhtmltopdf_download_does_not_launch_chromium(self):
		self.permitted.add(("alice@example.com", "Sales Invoice", "SINV-0001"))
		self._service(
			DOWNLOAD_PDF_PATH,
			{
				"doctype": "Sales Invoice",
				"name": "SINV-0001",
				"format": "Standard",
				"pdf_generator": "wkhtmltopdf",
			},
			user="alice@example.com",
		)
		self._assert_launch_policy(expect_spawn=False)

	def test_permitted_chrome_download_launches_only_after_permission(self):
		self.permitted.add(("alice@example.com", "Sales Invoice", "SINV-0001"))
		self._service(
			DOWNLOAD_PDF_PATH,
			{
				"doctype": "Sales Invoice",
				"name": "SINV-0001",
				"format": "Chrome Format",
				"pdf_generator": "chrome",
			},
			user="alice@example.com",
		)
		self._assert_launch_policy(expect_spawn=True)

	def test_permitted_chrome_format_without_query_launches_only_after_permission(self):
		self.permitted.add(("alice@example.com", "Sales Invoice", "SINV-0001"))
		self._service(
			DOWNLOAD_PDF_PATH,
			{"doctype": "Sales Invoice", "name": "SINV-0001", "format": "Chrome Format"},
			user="alice@example.com",
		)
		self._assert_launch_policy(expect_spawn=True)


if __name__ == "__main__":
	unittest.main()
