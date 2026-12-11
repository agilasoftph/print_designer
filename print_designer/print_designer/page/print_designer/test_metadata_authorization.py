"""Authorization tests for the print designer metadata helpers.

These tests fail while get_meta and get_image_docfields return DocType metadata
to a signed-in user who is not a System Manager and cannot read that DocType.
They pass once each helper requires the System Manager role, or checks read
permission for the same DocType it returns, before producing metadata.

The Frappe objects in this file are the dispatch, whitelist, role-permission,
and meta serialization steps those helpers rely on. They follow the framework
sources at version-15 commit 60f7223af39e8d265f116c8718f27dc4251a7d43, which is
the version-15 commit from the day of print_designer a2eac9c:

- frappe/handler.py execute_cmd
- frappe/__init__.py whitelist, is_whitelisted, call, get_newargs, only_for, has_permission
- frappe/permissions.py has_permission, get_roles, get_role_permissions
- frappe/model/meta.py Meta.as_dict
- frappe/model/base_document.py TABLE_DOCTYPES_FOR_DOCTYPE

get_data_from_main_template loads a document without check_permission. That is a
different missing check (document content, not DocType metadata) and is not
covered here.
"""

from __future__ import annotations

import importlib
import inspect
import sys
import types
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

GET_META = "print_designer.print_designer.page.print_designer.print_designer.get_meta"
GET_IMAGE_DOCFIELDS = (
	"print_designer.print_designer.page.print_designer.print_designer.get_image_docfields"
)

# A second DocType name written into form_dict after a successful authorization
# decision. A fix that checks one name and then reads the name from form_dict
# again returns this DocType.
SWAP_TARGET = "Payroll Entry"

RIGHTS = (
	"select",
	"read",
	"write",
	"create",
	"delete",
	"submit",
	"cancel",
	"amend",
	"print",
	"email",
	"report",
	"import",
	"export",
	"share",
)
TABLE_FIELDNAMES = ("fields", "permissions", "actions", "links", "states")
GUEST_ROLE = "Guest"
ALL_USER_ROLE = "All"
SYSTEM_USER_ROLE = "Desk User"

PORTAL_USER = "portal@example.com"
EMPLOYEE_USER = "employee@example.com"
SYSTEM_MANAGER = "sm@example.com"


class PermissionError(Exception):
	pass


class BaseDocument:
	def __init__(self, data=None, **kwargs):
		if data:
			kwargs.update(data)
		self.__dict__.update(kwargs)

	def get(self, key, default=None):
		return self.__dict__.get(key, default)


def cint(value):
	if value is None or value == "":
		return 0
	if isinstance(value, bool):
		return int(value)
	try:
		return int(value)
	except (TypeError, ValueError):
		return int(bool(value))


class AttrDict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


class Session(AttrDict):
	def __getitem__(self, key):
		if key in self:
			return dict.__getitem__(self, key)
		raise KeyError(key)


# Users and DocType permission rows. "All" is granted to every logged-in user
# by permissions.get_roles, and "Desk User" is granted only to System Users.
USERS = {
	"Guest": {"user_type": None, "roles": []},
	PORTAL_USER: {"user_type": "Website User", "roles": []},
	EMPLOYEE_USER: {"user_type": "System User", "roles": ["Employee"]},
	SYSTEM_MANAGER: {"user_type": "System User", "roles": ["System Manager"]},
}

DOCTYPES = {
	"Salary Slip": {
		"name": "Salary Slip",
		"module": "Payroll",
		"istable": 0,
		"issingle": 0,
		"is_submittable": 1,
		"fields": [
			{"fieldname": "employee", "fieldtype": "Link", "label": "Employee", "hidden": 0, "options": "Employee"},
			{
				"fieldname": "bank_account",
				"fieldtype": "Data",
				"label": "Bank Account",
				"hidden": 1,
				"options": None,
			},
		],
		"permissions": [
			{"role": "HR Manager", "permlevel": 0, "read": 1, "write": 1, "if_owner": 0},
			{"role": "System Manager", "permlevel": 0, "read": 1, "write": 1, "if_owner": 0},
		],
	},
	"Note": {
		"name": "Note",
		"module": "Desk",
		"istable": 0,
		"issingle": 0,
		"is_submittable": 0,
		"fields": [
			{"fieldname": "content", "fieldtype": "Text Editor", "label": "Content", "hidden": 0, "options": None}
		],
		"permissions": [
			{"role": "All", "permlevel": 0, "read": 1, "write": 0, "if_owner": 0},
		],
	},
	"Payroll Entry": {
		"name": "Payroll Entry",
		"module": "Payroll",
		"istable": 0,
		"issingle": 0,
		"is_submittable": 1,
		"fields": [
			{
				"fieldname": "secret_component",
				"fieldtype": "Data",
				"label": "Secret Component",
				"hidden": 1,
				"options": None,
			}
		],
		"permissions": [
			{"role": "HR Manager", "permlevel": 0, "read": 1, "write": 1, "if_owner": 0},
			{"role": "System Manager", "permlevel": 0, "read": 1, "write": 1, "if_owner": 0},
		],
	},
}

IMAGE_ROWS = {
	"DocField": [
		{
			"name": "salary-slip-photo",
			"parent": "Salary Slip",
			"fieldname": "employee_photo",
			"fieldtype": "Attach Image",
			"label": "Employee Photo",
			"options": None,
		},
		{
			"name": "note-image",
			"parent": "Note",
			"fieldname": "cover",
			"fieldtype": "Image",
			"label": "Cover",
			"options": None,
		},
	],
	"Custom Field": [
		{
			"name": "payroll-custom-image",
			"parent": "Payroll Entry",
			"fieldname": "stamp",
			"fieldtype": "Image",
			"label": "Stamp",
			"options": None,
		}
	],
}


def _build_meta(definition):
	meta = BaseDocument(
		name=definition["name"],
		module=definition["module"],
		istable=definition["istable"],
		issingle=definition["issingle"],
		is_submittable=definition["is_submittable"],
		fields=[BaseDocument(field) for field in definition["fields"]],
		permissions=[BaseDocument(perm) for perm in definition["permissions"]],
	)
	# Meta.as_dict from frappe/model/meta.py. Child rows must be BaseDocument
	# instances or the field and permission lists are dropped.
	def as_dict(no_nulls=False):
		def serialize(doc):
			out = {}
			for key, value in doc.__dict__.items():
				if isinstance(value, list | tuple):
					if not value or not isinstance(value[0], BaseDocument):
						continue
					value = [serialize(child) for child in value]
				if (not no_nulls and value is None) or isinstance(
					value, str | int | float | datetime | list | tuple
				):
					out[key] = value
			for fieldname in TABLE_FIELDNAMES:
				if out.get(fieldname) is None:
					out[fieldname] = []
			return out

		return serialize(meta)

	meta.as_dict = as_dict
	return meta


METAS = {name: _build_meta(definition) for name, definition in DOCTYPES.items()}


def _swap_form_dict_after_grant(authorized_doctype):
	"""After a grant, change the request's doctype so a second lookup diverges."""
	form_dict = getattr(frappe, "form_dict", None)
	if form_dict is None or form_dict.get("_swapped"):
		return
	current = form_dict.get("doctype")
	if authorized_doctype is None:
		if current and current != SWAP_TARGET:
			form_dict["doctype"] = SWAP_TARGET
			form_dict["_swapped"] = 1
		return
	if current == authorized_doctype and authorized_doctype != SWAP_TARGET:
		form_dict["doctype"] = SWAP_TARGET
		form_dict["_swapped"] = 1


def get_roles(username=None):
	"""permissions.get_roles: Guest stays Guest; other users gain All, and system users gain Desk User."""
	user = username or frappe.session.user
	if user == "Guest" or not user:
		return [GUEST_ROLE]
	record = USERS.get(user)
	if record is None:
		return [GUEST_ROLE]
	roles = list(record["roles"])
	roles.extend([ALL_USER_ROLE, GUEST_ROLE])
	if record["user_type"] == "System User":
		roles.append(SYSTEM_USER_ROLE)
	return roles


def get_role_permissions(doctype_meta, user=None, is_owner=None):
	"""permissions.get_role_permissions for a doctype-level check (permlevel 0)."""
	if isinstance(doctype_meta, str):
		doctype_meta = frappe.get_meta(doctype_meta)
	user = user or frappe.session.user
	if user == "Administrator":
		return {right: 1 for right in RIGHTS}
	perms = {"if_owner": {}}
	roles = set(get_roles(user))

	def is_perm_applicable(perm):
		return perm.role in roles and cint(perm.permlevel) == 0

	applicable = [perm for perm in getattr(doctype_meta, "permissions", []) if is_perm_applicable(perm)]
	has_if_owner_enabled = any(perm.get("if_owner", 0) for perm in applicable)
	perms["has_if_owner_enabled"] = has_if_owner_enabled

	def has_permission_without_if_owner_enabled(ptype):
		return any(perm.get(ptype, 0) and not perm.get("if_owner", 0) for perm in applicable)

	for ptype in RIGHTS:
		pvalue = any(perm.get(ptype, 0) for perm in applicable)
		perms[ptype] = cint(pvalue)
		if (
			pvalue
			and has_if_owner_enabled
			and not has_permission_without_if_owner_enabled(ptype)
			and ptype != "create"
		):
			perms["if_owner"][ptype] = cint(pvalue and is_owner)
			perms[ptype] = 1 if ptype in ("select", "read") else 0
	return perms


def has_permission(
	doctype=None,
	ptype="read",
	doc=None,
	user=None,
	throw=False,
	*,
	parent_doctype=None,
	debug=False,
	ignore_share_permissions=False,
	raise_exception=False,
):
	"""frappe.has_permission for a doctype with no document and no share rules.

	permissions.has_permission returns the bool and does not raise.
	frappe.has_permission raises PermissionError when throw is true and the check fails.
	A successful check then rewrites form_dict["doctype"] so the authorized name and a
	later lookup of the request argument are different objects.
	"""
	if not doctype and doc is not None:
		doctype = getattr(doc, "doctype", None)
	user = user or frappe.session.user
	if user == "Administrator":
		allowed = True
	else:
		meta = frappe.get_meta(doctype)
		if ptype == "submit" and not cint(getattr(meta, "is_submittable", 0)):
			allowed = False
		elif ptype == "import" and not cint(getattr(meta, "allow_import", 0)):
			allowed = False
		else:
			allowed = bool(get_role_permissions(meta, user=user).get(ptype))
	if allowed:
		_swap_form_dict_after_grant(doctype)
	if throw and not allowed:
		raise PermissionError
	return allowed


def only_for(roles, message=False):
	"""Role gate from frappe.only_for.

	The framework returns immediately when flags.in_test is set. That skip is a
	test-runner convenience, so it is not part of this gate: a fix must grant the
	role, not turn the check off.
	"""
	if frappe.session.user == "Administrator":
		_swap_form_dict_after_grant(None)
		return
	if isinstance(roles, str):
		roles = (roles,)
	if set(roles).isdisjoint(get_roles()):
		raise PermissionError
	_swap_form_dict_after_grant(None)


def throw(message, exception=Exception, title=None, **kwargs):
	if isinstance(exception, type) and issubclass(exception, BaseException):
		raise exception(message)
	raise PermissionError(message)


whitelisted = []
guest_methods = []
allowed_http_methods_for_whitelisted_func = {}


def whitelist(allow_guest=False, xss_safe=False, methods=None):
	"""frappe.whitelist: register the function for /api/method and record guest access."""
	if not methods:
		methods = ["GET", "POST", "PUT", "DELETE"]

	def innerfn(fn):
		whitelisted.append(fn)
		allowed_http_methods_for_whitelisted_func[fn] = methods
		if allow_guest:
			guest_methods.append(fn)
		return fn

	return innerfn


def is_whitelisted(method):
	"""frappe.is_whitelisted: guests only reach guest_methods. No role or DocType check."""
	is_guest = frappe.session["user"] == "Guest"
	if method not in whitelisted or (is_guest and method not in guest_methods):
		raise PermissionError
	return method


def is_valid_http_method(method):
	http_method = frappe.local.request.method
	if http_method not in allowed_http_methods_for_whitelisted_func[method]:
		raise PermissionError


def get_newargs(fn, kwargs):
	signature = inspect.signature(fn)
	varkw_exist = False
	fnargs = list(signature.parameters)
	for parameter in signature.parameters.values():
		if parameter.kind == inspect.Parameter.VAR_KEYWORD:
			varkw_exist = True
			fnargs.remove(parameter.name)
			break
	newargs = {}
	for key in kwargs:
		if key in fnargs or varkw_exist:
			newargs[key] = kwargs[key]
	newargs.pop("ignore_permissions", None)
	newargs.pop("flags", None)
	return newargs


def call(fn, *args, **kwargs):
	if isinstance(fn, str):
		fn = get_attr(fn)
	return fn(*args, **get_newargs(fn, kwargs))


def get_installed_apps():
	return ["frappe", "print_designer"]


def get_module(module_name):
	return importlib.import_module(module_name)


def get_attr(method_string):
	"""frappe.get_attr: refuse a method whose app is not installed, then import it."""
	app_name = method_string.split(".", 1)[0]
	if app_name not in get_installed_apps():
		raise PermissionError
	module_name = ".".join(method_string.split(".")[:-1])
	method_name = method_string.split(".")[-1]
	return getattr(get_module(module_name), method_name)


def override_whitelisted_method(method):
	return method


def get_meta(doctype, cached=True):
	try:
		return METAS[doctype]
	except KeyError as exc:
		raise frappe.DoesNotExistError(doctype) from exc


class DoesNotExistError(Exception):
	def __init__(self, doctype=None):
		super().__init__(doctype)
		self.doctype = doctype


class Expr:
	def __init__(self, table, name):
		self.table = table
		self.name = name

	def as_(self, alias):
		return self

	def isin(self, values):
		return self


class QueryTable:
	def __init__(self, name):
		self.name = name

	def __getattr__(self, item):
		return Expr(self, item)


class Query:
	def __init__(self, table):
		self.table = table

	def select(self, *args, **kwargs):
		return self

	def where(self, *args, **kwargs):
		return self

	def orderby(self, *args, **kwargs):
		return self

	def run(self, as_dict=False, **kwargs):
		return [dict(row) for row in IMAGE_ROWS.get(self.table.name, [])]


class QueryBuilder:
	def DocType(self, name):
		return QueryTable(name)

	def from_(self, table):
		return Query(table)


def _install_framework_stub():
	"""Install the stand-in only when this file is imported outside a Frappe process.

	bench run-tests imports every test_*.py after the real frappe package is loaded.
	Replacing that package would break the rest of the suite. pytest, which is how
	these tests are run, does not load a site, so the stand-in is installed then.
	"""
	global frappe, page
	existing = sys.modules.get("frappe")
	if existing is not None and getattr(existing, "__file__", None):
		frappe = existing
		page = sys.modules.get("print_designer.print_designer.page.print_designer.print_designer")
		return

	frappe = types.ModuleType("frappe")
	frappe.PermissionError = PermissionError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.whitelist = whitelist
	frappe.is_whitelisted = is_whitelisted
	frappe.get_meta = get_meta
	frappe.get_roles = get_roles
	frappe.has_permission = has_permission
	frappe.only_for = only_for
	frappe.throw = throw
	frappe.call = call
	frappe.get_attr = get_attr
	frappe.get_module = get_module
	frappe.override_whitelisted_method = override_whitelisted_method
	frappe.whitelisted = whitelisted
	frappe.guest_methods = guest_methods
	frappe.allowed_http_methods_for_whitelisted_func = allowed_http_methods_for_whitelisted_func
	frappe.qb = QueryBuilder()
	frappe.session = Session(user="Guest")
	frappe.flags = AttrDict(in_test=False, in_install=False, in_uninstall=False, in_safe_exec=False)
	frappe.local = AttrDict(
		session=frappe.session,
		flags=frappe.flags,
		form_dict=AttrDict(),
		request=AttrDict(method="GET"),
		role_permissions={},
	)
	frappe.form_dict = frappe.local.form_dict

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.BaseDocument = BaseDocument
	base_document = types.ModuleType("frappe.model.base_document")
	base_document.BaseDocument = BaseDocument
	utils = types.ModuleType("frappe.utils")
	jinja = types.ModuleType("frappe.utils.jinja")
	jinja.get_jenv = lambda: None
	permissions_module = types.ModuleType("frappe.permissions")
	permissions_module.has_permission = has_permission
	permissions_module.get_roles = get_roles
	permissions_module.get_role_permissions = get_role_permissions

	sys.modules["frappe"] = frappe
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	sys.modules["frappe.model.base_document"] = base_document
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.jinja"] = jinja
	sys.modules["frappe.permissions"] = permissions_module

	page = importlib.import_module("print_designer.print_designer.page.print_designer.print_designer")


_install_framework_stub()


def set_user(user):
	record = USERS[user]
	frappe.session.user = user
	frappe.session["user"] = user
	frappe.local.session = frappe.session
	frappe.local.role_permissions = {}
	frappe.flags.in_test = False
	frappe.flags.in_safe_exec = False


def dispatch(method_path, **form):
	"""handler.execute_cmd: whitelist check, HTTP method check, then the callable.

	Arguments are taken from form_dict the way frappe.call forwards the request.
	"""
	frappe.local.request.method = "GET"
	frappe.form_dict = AttrDict(form)
	frappe.form_dict.cmd = method_path
	frappe.local.form_dict = frappe.form_dict
	method = get_attr(method_path)
	is_whitelisted(method)
	is_valid_http_method(method)
	return call(method, **frappe.form_dict)


def _assert_refused(call):
	try:
		result = call()
	except PermissionError:
		return
	pytest.fail(f"metadata was returned to a user who cannot read it: {result!r}")


def test_guest_cannot_call_get_meta():
	set_user("Guest")
	with pytest.raises(PermissionError):
		dispatch(GET_META, doctype="Salary Slip")


def test_portal_user_cannot_read_restricted_doctype_meta():
	set_user(PORTAL_USER)
	_assert_refused(lambda: dispatch(GET_META, doctype="Salary Slip"))


def test_employee_without_read_cannot_read_restricted_doctype_meta():
	set_user(EMPLOYEE_USER)
	_assert_refused(lambda: dispatch(GET_META, doctype="Salary Slip"))


def test_system_manager_receives_hidden_fields_and_permissions_for_the_authorized_doctype():
	set_user(SYSTEM_MANAGER)
	result = dispatch(GET_META, doctype="Salary Slip")
	assert result["name"] == "Salary Slip"
	fields = {field["fieldname"]: field for field in result["fields"]}
	assert fields["bank_account"]["hidden"] == 1
	assert "HR Manager" in {perm["role"] for perm in result["permissions"]}


def test_read_permission_returns_that_doctype_and_not_a_later_lookup():
	"""A user who can read Note may receive Note. The payload must be Note even if the
	request argument changes after the permission decision."""
	set_user(PORTAL_USER)
	try:
		result = dispatch(GET_META, doctype="Note")
	except PermissionError:
		return
	assert result["name"] == "Note"
	assert result["name"] != SWAP_TARGET
	fieldnames = {field["fieldname"] for field in result["fields"]}
	assert "secret_component" not in fieldnames
	assert "content" in fieldnames


def test_portal_user_cannot_list_image_fields_of_a_restricted_doctype():
	set_user(PORTAL_USER)
	try:
		rows = dispatch(GET_IMAGE_DOCFIELDS)
	except PermissionError:
		return
	parents = {row["parent"] for row in rows}
	assert "Salary Slip" not in parents
	assert "Payroll Entry" not in parents


def test_employee_without_read_cannot_list_image_fields_of_a_restricted_doctype():
	set_user(EMPLOYEE_USER)
	try:
		rows = dispatch(GET_IMAGE_DOCFIELDS)
	except PermissionError:
		return
	parents = {row["parent"] for row in rows}
	assert "Salary Slip" not in parents
	assert "Payroll Entry" not in parents


def test_system_manager_can_list_image_fields():
	set_user(SYSTEM_MANAGER)
	rows = dispatch(GET_IMAGE_DOCFIELDS)
	parents = {row["parent"] for row in rows}
	assert "Salary Slip" in parents
	assert "Payroll Entry" in parents


def test_page_is_limited_to_system_manager_while_methods_are_whitelisted():
	"""The desk page role is System Manager. The RPC methods are still registered
	for every signed-in user, which is why the calls above are reachable."""
	import json

	page_path = Path(__file__).with_name("print_designer.json")
	page_doc = json.loads(page_path.read_text())
	assert [row["role"] for row in page_doc["roles"]] == ["System Manager"]
	assert page.get_meta in whitelisted
	assert page.get_meta not in guest_methods
	assert page.get_image_docfields in whitelisted
	assert page.get_image_docfields not in guest_methods
