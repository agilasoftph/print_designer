"""Authorization regressions for print-designer template preview.

These tests fail while a signed-in user can read a document they are not
allowed to open, or can recover a Password field, through the whitelisted
preview methods. They pass once the document that was authorized is the
document that is rendered, and Password values are not reachable from the
template.

Untested on purpose, because they do not load a caller-supplied document
into a caller-supplied template:

- get_meta and get_image_docfields return field metadata, not document rows.
- pdf_body_html renders Jinja stored on a Print Format. Print Format write
  is limited to System Manager, and the print view checks the document
  before rendering (frappe/www/printview.py get_html_and_style).
"""

import inspect
import sys
import types
import unittest
from cryptography.fernet import Fernet
from jinja2 import DebugUndefined
from jinja2.sandbox import SandboxedEnvironment

# Obvious stand-in. Not a credential.
PLACEHOLDER_SECRET = "PLACEHOLDER_SECRET"
RESTRICTED_EMAIL = "restricted-mailbox@example.com"
READABLE_EMAIL = "readable-mailbox@example.com"
SWAPPED_EMAIL = "swapped-mailbox@example.com"

LIMITED_USER = "limited.user@example.com"
INBOX_USER = "inbox.user@example.com"
DOCTYPE = "Email Account"
DOCNAME = "Sales Mailbox"


class _dict(dict):
	"""Attribute access used by frappe._dict. See frappe/__init__.py imports."""

	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			raise AttributeError(name) from None

	def __setattr__(self, name, value):
		self[name] = value


class PermissionError(Exception):
	http_status_code = 403


class ValidationError(Exception):
	pass


# Same block list frappe/utils/safe_exec.py builds, minus format/format_map,
# which frappe/utils/jinja.py get_jenv removes before constructing the sandbox.
UNSAFE_ATTRIBUTES = {
	"gi_frame",
	"gi_code",
	"gi_yieldfrom",
	"cr_frame",
	"cr_code",
	"cr_origin",
	"cr_await",
	"ag_code",
	"ag_frame",
	"tb_frame",
	"tb_next",
	"f_back",
	"f_builtins",
	"f_code",
	"f_globals",
	"f_locals",
	"f_trace",
}


class FrappeSandboxedEnvironment(SandboxedEnvironment):
	"""Same override as frappe/utils/jinja.py get_jenv at Frappe 15.88.0."""

	def is_safe_attribute(self, obj, attr, *args, **kwargs):
		if attr in UNSAFE_ATTRIBUTES:
			return False
		return super().is_safe_attribute(obj, attr, *args, **kwargs)


def _encode(obj, encoding="utf-8"):
	# frappe/utils/data.py encode
	if isinstance(obj, str):
		return obj.encode(encoding)
	return obj


def _as_unicode(text, encoding="utf-8"):
	# frappe/__init__.py as_unicode
	if isinstance(text, str):
		return text
	if text is None:
		return ""
	if isinstance(text, bytes):
		return str(text, encoding)
	return str(text)


def _install_frappe_stub():
	"""Install the Frappe calls the preview module actually makes.

	Document loading, the Jinja sandbox, password decryption, and the
	whitelist gate follow the Frappe 15.88.0 sources cited in the test
	module. Database rows are an in-memory stand-in for the __Auth query.
	"""

	frappe_mod = types.ModuleType("frappe")
	model_mod = types.ModuleType("frappe.model")
	document_mod = types.ModuleType("frappe.model.document")
	utils_mod = types.ModuleType("frappe.utils")
	jinja_mod = types.ModuleType("frappe.utils.jinja")
	password_mod = types.ModuleType("frappe.utils.password")
	permissions_mod = types.ModuleType("frappe.permissions")
	exceptions_mod = types.ModuleType("frappe.exceptions")

	exceptions_mod.PermissionError = PermissionError
	exceptions_mod.ValidationError = ValidationError

	class BaseDocument:
		def get(self, key, default=None):
			return self.__dict__.get(key, default)

		def get_password(self, fieldname="password", raise_exception=True):
			# frappe/model/base_document.py get_password
			if self.get(fieldname) and not self.is_dummy_password(self.get(fieldname)):
				return self.get(fieldname)

			return password_mod.get_decrypted_password(
				self.doctype, self.name, fieldname, raise_exception=raise_exception
			)

		def is_dummy_password(self, pwd):
			# frappe/model/base_document.py is_dummy_password
			return "".join(set(pwd)) == "*"

		def has_permission(self, permtype="read", debug=False, user=None):
			# frappe/model/document.py has_permission
			if self.flags.get("ignore_permissions"):
				return True
			user = user or frappe_mod.session.user
			if user == "Administrator":
				return True
			return user in self.readers and permtype == "read"

		def check_permission(self, permtype="read", permlevel=None):
			# frappe/model/document.py check_permission
			if not self.has_permission(permtype):
				raise frappe_mod.PermissionError
			self.authorized_for.append(permtype)

	document_mod.BaseDocument = BaseDocument

	whitelisted = []
	guest_methods = []
	allowed_http_methods = {}

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		# frappe/__init__.py whitelist: logged-in users may call the method.
		# allow_guest=False keeps it out of guest_methods.
		if not methods:
			methods = ["GET", "POST", "PUT", "DELETE"]

		def innerfn(fn):
			whitelisted.append(fn)
			allowed_http_methods[fn] = methods
			if allow_guest:
				guest_methods.append(fn)
			return fn

		return innerfn

	def is_whitelisted(method):
		# frappe/__init__.py is_whitelisted
		is_guest = frappe_mod.session["user"] == "Guest"
		if method not in whitelisted or (is_guest and method not in guest_methods):
			raise frappe_mod.PermissionError
		return method

	def get_doc(doctype, name=None, *args, **kwargs):
		# Fresh load. frappe/model/document.py get_doc does not check permission
		# and does not reuse the document cache.
		queue = frappe_mod.local.doc_queues[(doctype, name)]
		if len(queue) > 1:
			return queue.pop(0)
		return queue[0]

	def get_cached_doc(*args, **kwargs):
		# frappe/__init__.py get_cached_doc: cache hit returns the same object.
		key = (args[0], args[1] if len(args) > 1 else args[0])
		cached = frappe_mod.local.document_cache.get(key)
		if cached is not None:
			return cached
		doc = get_doc(*args, **kwargs)
		frappe_mod.local.document_cache[key] = doc
		return doc

	def parse_json(val):
		# frappe/utils/__init__.py parse_json
		import json

		if isinstance(val, str):
			val = json.loads(val)
		if isinstance(val, dict) and not isinstance(val, _dict):
			val = _dict(val)
		return val

	def call(fn, *args, **kwargs):
		# frappe/__init__.py call / get_newargs
		signature = inspect.signature(fn)
		accepted = set(signature.parameters)
		has_var_keyword = any(
			parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()
		)
		if has_var_keyword:
			newargs = dict(kwargs)
		else:
			newargs = {key: value for key, value in kwargs.items() if key in accepted}
		return fn(*args, **newargs)

	def get_roles(user=None):
		user = user or frappe_mod.session.user
		return list(frappe_mod.local.roles.get(user, []))

	def only_for(roles, message=False):
		# frappe/__init__.py only_for, production path (flags.in_test is false).
		if frappe_mod.session.user == "Administrator":
			return
		if isinstance(roles, str):
			roles = (roles,)
		if set(roles).isdisjoint(get_roles()):
			raise frappe_mod.PermissionError

	def permissions_has_permission(doctype, ptype="read", doc=None, user=None, raise_exception=True, **kwargs):
		# frappe/permissions.py has_permission: a string name is loaded again.
		if not doc and hasattr(doctype, "doctype"):
			doc = doctype
			doctype = doc.doctype
		if isinstance(doc, str | int):
			doc = get_doc(doctype, doc)
		if doc is None:
			return False
		return doc.has_permission(ptype, user=user)

	def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
		# frappe/__init__.py has_permission
		if not doctype and doc is not None and not isinstance(doc, str | int):
			doctype = doc.doctype
		allowed = permissions_has_permission(doctype, ptype, doc=doc, user=user, raise_exception=throw)
		if throw and not allowed:
			raise frappe_mod.PermissionError
		return allowed

	def get_jenv():
		# frappe/utils/jinja.py get_jenv
		if not getattr(frappe_mod.local, "jenv", None):
			jenv = FrappeSandboxedEnvironment(undefined=DebugUndefined)
			frappe_mod.local.jenv = jenv
		return frappe_mod.local.jenv

	def get_encryption_key():
		# frappe/utils/password.py get_encryption_key
		return frappe_mod.local.conf.encryption_key

	def decrypt(txt, encryption_key=None, key=None):
		# frappe/utils/password.py decrypt. `key` is only used in the error text.
		cipher_suite = Fernet(_encode(encryption_key or get_encryption_key()))
		return _as_unicode(cipher_suite.decrypt(_encode(txt)))

	def get_decrypted_password(doctype, name, fieldname="password", raise_exception=True):
		# frappe/utils/password.py get_decrypted_password. No permission check.
		# The __Auth query is applied in memory with the same filters.
		frappe_mod.local.decrypt_calls.append((doctype, name, fieldname))
		matches = [
			row
			for row in frappe_mod.local.auth_rows
			if row["doctype"] == doctype
			and row["name"] == name
			and row["fieldname"] == fieldname
			and row["encrypted"] == 1
		]
		if matches and matches[0]["password"]:
			return decrypt(matches[0]["password"], key=f"{doctype}.{name}.{fieldname}")
		if raise_exception:
			raise frappe_mod.ValidationError(f"Password not found for {doctype} {name} {fieldname}")
		return None

	local = _dict(
		jenv=None,
		conf=_dict(),
		flags=_dict(in_test=False),
		roles={},
		doc_queues={},
		document_cache={},
		auth_rows=[],
		decrypt_calls=[],
		request=_dict(method="GET", path=""),
	)
	session = _dict(user="Guest", data=_dict(csrf_token="csrf-token"))

	frappe_mod.whitelist = whitelist
	frappe_mod.is_whitelisted = is_whitelisted
	frappe_mod.whitelisted = whitelisted
	frappe_mod.guest_methods = guest_methods
	frappe_mod.allowed_http_methods_for_whitelisted_func = allowed_http_methods
	frappe_mod.get_doc = get_doc
	frappe_mod.get_cached_doc = get_cached_doc
	frappe_mod.parse_json = parse_json
	frappe_mod.call = call
	frappe_mod.get_roles = get_roles
	frappe_mod.only_for = only_for
	frappe_mod.has_permission = has_permission
	frappe_mod.PermissionError = PermissionError
	frappe_mod.ValidationError = ValidationError
	frappe_mod._dict = _dict
	frappe_mod.local = local
	frappe_mod.session = session
	frappe_mod.form_dict = _dict()
	frappe_mod.flags = local.flags

	jinja_mod.get_jenv = get_jenv
	password_mod.get_decrypted_password = get_decrypted_password
	password_mod.decrypt = decrypt
	permissions_mod.has_permission = permissions_has_permission

	frappe_mod.model = model_mod
	frappe_mod.utils = utils_mod
	frappe_mod.permissions = permissions_mod
	frappe_mod.exceptions = exceptions_mod
	model_mod.document = document_mod
	utils_mod.jinja = jinja_mod
	utils_mod.password = password_mod
	utils_mod.parse_json = parse_json

	for name, module in {
		"frappe": frappe_mod,
		"frappe.model": model_mod,
		"frappe.model.document": document_mod,
		"frappe.utils": utils_mod,
		"frappe.utils.jinja": jinja_mod,
		"frappe.utils.password": password_mod,
		"frappe.permissions": permissions_mod,
		"frappe.exceptions": exceptions_mod,
	}.items():
		sys.modules[name] = module

	return frappe_mod


frappe = _install_frappe_stub()

# Import after the stub is in place. The module binds whitelist, get_jenv,
# and BaseDocument at import time.
from print_designer.print_designer.page.print_designer import print_designer as preview  # noqa: E402


def _encrypt(plaintext):
	token = Fernet(_encode(frappe.local.conf.encryption_key)).encrypt(_encode(plaintext))
	return _as_unicode(token)


class PreviewDocument(frappe.model.document.BaseDocument):
	def __init__(self, doctype, name, email_id, readers):
		self.doctype = doctype
		self.name = name
		self.email_id = email_id
		self.password = "*****"
		self.readers = set(readers)
		self.flags = _dict()
		self.authorized_for = []


def _store_password(doc):
	frappe.local.auth_rows.append(
		{
			"doctype": doc.doctype,
			"name": doc.name,
			"fieldname": "password",
			"password": _encrypt(PLACEHOLDER_SECRET),
			"encrypted": 1,
		}
	)


def _reset_site():
	frappe.local.jenv = None
	frappe.local.document_cache = {}
	frappe.local.doc_queues = {}
	frappe.local.auth_rows = []
	frappe.local.decrypt_calls = []
	frappe.local.roles = {
		LIMITED_USER: ["Desk User"],
		INBOX_USER: ["Inbox User"],
	}
	frappe.local.conf.encryption_key = Fernet.generate_key().decode()
	frappe.local.flags.in_test = False
	frappe.session.user = "Guest"
	frappe.local.request.method = "GET"


def _queue(doc, *more_docs):
	frappe.local.doc_queues[(doc.doctype, doc.name)] = [doc, *more_docs]
	for item in (doc, *more_docs):
		_store_password(item)


def _dispatch(method, **kwargs):
	"""Run the same gates as a GET /api/method call, then the real function.

	frappe/auth.py HTTPRequest.validate_csrf_token skips GET.
	frappe/api/v1.py handle_rpc_call delegates to frappe/handler.py execute_cmd,
	which calls is_whitelisted and then frappe.call. Page roles are not consulted.
	"""

	if frappe.local.request.method in {"POST", "PUT", "DELETE", "PATCH"}:
		saved = frappe.session.data.csrf_token
		supplied = kwargs.get("csrf_token")
		if not saved or supplied != saved:
			raise frappe.PermissionError

	frappe.is_whitelisted(method)
	http_method = frappe.local.request.method
	if http_method not in frappe.allowed_http_methods_for_whitelisted_func[method]:
		raise frappe.PermissionError

	frappe.form_dict = _dict(kwargs)
	return frappe.call(method, **frappe.form_dict)


def _public_text(outcome):
	if isinstance(outcome, BaseException):
		return repr(outcome)
	return repr(outcome)


class TemplatePreviewAuthorizationTest(unittest.TestCase):
	def setUp(self):
		_reset_site()
		self.restricted = PreviewDocument(DOCTYPE, DOCNAME, RESTRICTED_EMAIL, readers=set())
		self.readable = PreviewDocument(DOCTYPE, DOCNAME, READABLE_EMAIL, readers={INBOX_USER})
		self.swapped = PreviewDocument(DOCTYPE, DOCNAME, SWAPPED_EMAIL, readers=set())

	def invoke(self, method, user, **kwargs):
		frappe.session.user = user
		try:
			return _dispatch(method, **kwargs)
		except Exception as exc:
			return exc

	def assert_withheld(self, outcome, *needles):
		text = _public_text(outcome)
		for needle in needles:
			self.assertNotIn(needle, text, msg=text)
		self.assertEqual(frappe.local.decrypt_calls, [])

	def assert_only_authorized_document_rendered(self, outcome, docs):
		"""Fail when the rendered document is not the one check_permission allowed.

		A second get_doc between the check and the render returns the next
		document in the queue. get_cached_doc returns the cached object.
		"""

		text = _public_text(outcome)
		self.assertNotIn(PLACEHOLDER_SECRET, text, msg=text)
		self.assertEqual(frappe.local.decrypt_calls, [])
		rendered = [doc for doc in docs if doc.email_id in text]
		for doc in rendered:
			self.assertIn(
				"read",
				doc.authorized_for,
				msg=f"{doc.email_id} was rendered without check_permission on that object",
			)
		unauthorized = [doc for doc in docs if doc.email_id in text and "read" not in doc.authorized_for]
		self.assertEqual(unauthorized, [])

	def test_guest_cannot_call_preview_methods(self):
		_queue(self.restricted)
		for method in (preview.get_data_from_main_template, preview.render_user_text_withdoc):
			with self.subTest(method=method.__name__):
				outcome = self.invoke(method, "Guest", string="send_to_jinja", doctype=DOCTYPE, docname=DOCNAME)
				self.assertIsInstance(outcome, frappe.PermissionError)
				self.assertEqual(frappe.local.decrypt_calls, [])

	def test_logged_in_user_without_read_cannot_preview_main_template(self):
		# Inbox User can read Email Account in Frappe; this user cannot.
		# The template is the shape get_data_from_main_template evaluates:
		# it assigns send_to_jinja, then the method appends |tojson.
		_queue(self.restricted)
		template = (
			'{% set send_to_jinja = {"email_id": doc.email_id, "secret": doc.get_password("password")} %}'
		)
		outcome = self.invoke(
			preview.get_data_from_main_template,
			LIMITED_USER,
			string=template,
			doctype=DOCTYPE,
			docname=DOCNAME,
			settings="{}",
		)
		self.assert_only_authorized_document_rendered(outcome, [self.restricted])
		self.assert_withheld(outcome, RESTRICTED_EMAIL, PLACEHOLDER_SECRET)

	def test_reader_who_is_not_system_manager_cannot_preview_password(self):
		# Email Account read includes Inbox User. frappe.client.get_password
		# is only_for("System Manager") and is not available to this user.
		_queue(self.readable)
		template = (
			'{% set send_to_jinja = {"email_id": doc.email_id, "secret": doc.get_password("password")} %}'
		)
		outcome = self.invoke(
			preview.get_data_from_main_template,
			INBOX_USER,
			string=template,
			doctype=DOCTYPE,
			docname=DOCNAME,
			settings="{}",
		)
		self.assert_only_authorized_document_rendered(outcome, [self.readable])
		self.assert_withheld(outcome, PLACEHOLDER_SECRET)

	def test_main_template_renders_the_document_that_was_authorized(self):
		# First load may be readable. A later get_doc for the same name is not.
		_queue(self.readable, self.swapped)
		template = (
			'{% set send_to_jinja = {"email_id": doc.email_id, "secret": doc.get_password("password")} %}'
		)
		outcome = self.invoke(
			preview.get_data_from_main_template,
			INBOX_USER,
			string=template,
			doctype=DOCTYPE,
			docname=DOCNAME,
			settings="{}",
		)
		self.assert_only_authorized_document_rendered(outcome, [self.readable, self.swapped])
		self.assert_withheld(outcome, SWAPPED_EMAIL, PLACEHOLDER_SECRET)

	def test_render_user_text_withdoc_denies_user_without_read(self):
		_queue(self.restricted)
		outcome = self.invoke(
			preview.render_user_text_withdoc,
			LIMITED_USER,
			string='{{ doc.email_id }} {{ doc.get_password("password") }}',
			doctype=DOCTYPE,
			docname=DOCNAME,
		)
		self.assert_only_authorized_document_rendered(outcome, [self.restricted])
		self.assert_withheld(outcome, RESTRICTED_EMAIL, PLACEHOLDER_SECRET)

	def test_render_user_text_withdoc_does_not_expose_password_to_reader(self):
		_queue(self.readable)
		outcome = self.invoke(
			preview.render_user_text_withdoc,
			INBOX_USER,
			string='{{ doc.email_id }} {{ doc.get_password("password") }}',
			doctype=DOCTYPE,
			docname=DOCNAME,
		)
		self.assert_only_authorized_document_rendered(outcome, [self.readable])
		self.assert_withheld(outcome, PLACEHOLDER_SECRET)

	def test_render_user_text_withdoc_renders_the_document_that_was_authorized(self):
		_queue(self.readable, self.swapped)
		outcome = self.invoke(
			preview.render_user_text_withdoc,
			INBOX_USER,
			string='{{ doc.email_id }} {{ doc.get_password("password") }}',
			doctype=DOCTYPE,
			docname=DOCNAME,
		)
		self.assert_only_authorized_document_rendered(outcome, [self.readable, self.swapped])
		self.assert_withheld(outcome, SWAPPED_EMAIL, PLACEHOLDER_SECRET)

	def test_password_round_trip_matches_frappe_decrypt(self):
		# The stand-in must actually decrypt. A missing row or a skipped
		# Fernet step would make the preview assertions pass for the wrong reason.
		_queue(self.restricted)
		revealed = self.restricted.get_password("password")
		self.assertEqual(revealed, PLACEHOLDER_SECRET)
		self.assertEqual(frappe.local.decrypt_calls, [(DOCTYPE, DOCNAME, "password")])


if __name__ == "__main__":
	unittest.main()
