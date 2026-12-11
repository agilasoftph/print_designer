"""Authorization spec for the image-field catalog.

These tests fail while get_image_docfields returns Image and Attach Image
fields for DocTypes the caller cannot read. They pass when that method either
refuses the caller or omits those fields.

The harness below is the request path for
/api/method/print_designer.print_designer.page.print_designer.print_designer.get_image_docfields
on Frappe v15.130.1 (commit c159607a478244b706e9a4ca1650cadee19a99c1), which is
the version-15 line this app declares. The same gate is in v15 as of
2025-11-08 (commit 60f7223af39e8d265f116c8718f27dc4251a7d43). Query execution
follows frappe.query_builder.utils.patch_query_execute: QueryBuilder.run calls
frappe.db.sql and does not consult Permission.check_permissions.
"""

from __future__ import annotations

import inspect
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))


class _dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


class PermissionError(Exception):
	pass


# Roles and read grants for the callers in this spec.
# DocType and Custom Field reads are System Manager and Administrator only
# (DocType permissions in doctype.json; Custom Field permissions in custom_field.json).
# DocField is a child table with no permissions of its own (docfield.json istable, permissions []).
_ROLES = {
	"Guest": ["Guest"],
	"sales@example.com": ["Sales User", "All", "Guest"],
	"manager@example.com": ["System Manager", "All", "Guest"],
}
_READABLE = {
	"Guest": set(),
	"sales@example.com": {"Sales Invoice"},
	"manager@example.com": {
		"Sales Invoice",
		"Restricted Payroll",
		"DocType",
		"DocField",
		"Custom Field",
	},
}

# Schema rows the catalog reads. Column names match the tables the method queries.
_TABLES = {
	"DocField": [
		{
			"name": "df-logo",
			"parent": "Sales Invoice",
			"fieldname": "company_logo",
			"fieldtype": "Image",
			"label": "Company Logo",
			"options": "",
		},
		{
			"name": "df-photo",
			"parent": "Restricted Payroll",
			"fieldname": "employee_photo",
			"fieldtype": "Attach Image",
			"label": "Employee Photo",
			"options": "",
		},
		{
			"name": "df-notes",
			"parent": "Restricted Payroll",
			"fieldname": "notes",
			"fieldtype": "Data",
			"label": "Notes",
			"options": "",
		},
	],
	"Custom Field": [
		{
			"name": "cf-banner",
			"dt": "Sales Invoice",
			"fieldname": "banner",
			"fieldtype": "Image",
			"label": "Banner",
			"options": "",
		},
		{
			"name": "cf-scan",
			"dt": "Restricted Payroll",
			"fieldname": "secret_scan",
			"fieldtype": "Attach Image",
			"label": "Secret Scan",
			"options": "confidential-folder",
		},
	],
}


class _Predicate:
	def matches(self, row):
		raise NotImplementedError

	def __and__(self, other):
		return _And(self, other)


class _In(_Predicate):
	def __init__(self, column, values):
		self.column = column
		self.values = list(values)

	def matches(self, row):
		return row.get(self.column) in self.values


class _Eq(_Predicate):
	def __init__(self, column, value):
		self.column = column
		self.value = value

	def matches(self, row):
		return row.get(self.column) == self.value


class _And(_Predicate):
	def __init__(self, left, right):
		self.left = left
		self.right = right

	def matches(self, row):
		return self.left.matches(row) and self.right.matches(row)


class _Field:
	def __init__(self, column):
		self.column = column

	def isin(self, values):
		return _In(self.column, values)

	def as_(self, alias):
		return _Aliased(self, alias)

	def __eq__(self, other):
		return _Eq(self.column, other)


class _Aliased:
	def __init__(self, field, alias):
		self.field = field
		self.alias = alias


class _Table:
	def __init__(self, doctype):
		self.doctype = doctype

	def __getattr__(self, column):
		return _Field(column)


class _Query:
	def __init__(self, table):
		self.table = table
		self._fields = ()
		self._wheres = []
		self._order = None

	def select(self, *fields):
		self._fields = fields
		return self

	def where(self, criterion):
		# pypika QueryBuilder.where ANDs successive criteria.
		self._wheres.append(criterion)
		return self

	def orderby(self, field, *args, **kwargs):
		self._order = field
		return self

	def run(self, *args, as_dict=False, **kwargs):
		# frappe.query_builder.utils.execute_query sends the SQL to frappe.db.sql.
		# Database.sql has no permission check. This runner applies only the
		# criteria the caller put on the query.
		rows = [dict(row) for row in _TABLES[self.table.doctype]]
		for predicate in self._wheres:
			rows = [row for row in rows if predicate.matches(row)]
		if isinstance(self._order, _Field):
			rows.sort(key=lambda row: str(row.get(self._order.column) or ""))
		executed.append({"table": self.table.doctype, "returned": len(rows)})
		if not as_dict:
			return rows
		projected = []
		for row in rows:
			item = _dict()
			for field in self._fields:
				if isinstance(field, _Aliased):
					item[field.alias] = row.get(field.field.column)
				elif isinstance(field, _Field):
					item[field.column] = row.get(field.column)
				else:
					raise AssertionError(f"unsupported select expression: {field!r}")
			projected.append(item)
		return projected


executed = []


class _QueryBuilder:
	def __init__(self):
		self.executed = executed

	def DocType(self, name):
		return _Table(name)

	def from_(self, table):
		return _Query(table)


def _roles_for(username=None):
	user = username or frappe.session.user
	if not user or user == "Guest":
		return ["Guest"]
	return list(_ROLES.get(user, ["All", "Guest"]))


def _has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
	"""DocPerm decision used by the catalog.

	Mirrors frappe.has_permission (frappe/__init__.py): Administrator is allowed,
	and throw=True raises PermissionError when the check fails. Other users are
	allowed only when a role on the DocType grants `ptype`. The grants in this
	file are the ones that decide the catalog outcome.
	"""
	if doc is not None and not doctype:
		doctype = getattr(doc, "doctype", None) or doc.get("doctype")
	user = user or frappe.session.user
	if user == "Administrator":
		allowed = True
	else:
		allowed = doctype in _READABLE.get(user, set()) and ptype in (
			"read",
			"select",
			"write",
			"create",
			"delete",
			"print",
			"email",
			"report",
			"share",
		)
		if ptype == "select" and doctype in _READABLE.get(user, set()):
			allowed = True
	if throw and not allowed:
		raise PermissionError(f"No permission for {doctype}")
	return allowed


def _only_for(roles, message=False):
	# frappe/__init__.py only_for. flags.in_test is left false so the role check
	# runs, which is what a request outside the Frappe test runner does.
	if frappe.local.flags.in_test or frappe.local.session.user == "Administrator":
		return
	if isinstance(roles, str):
		roles = (roles,)
	if set(roles).isdisjoint(_roles_for()):
		if not message:
			raise PermissionError
		raise PermissionError("This action is only allowed for " + ", ".join(roles))


def _throw(msg, exc=Exception, title=None, **kwargs):
	raise exc(msg)


def _whitelist(allow_guest=False, xss_safe=False, methods=None):
	# frappe.whitelist: default methods are GET, POST, PUT, DELETE.
	# allow_guest=False does not add the function to guest_methods.
	if not methods:
		methods = ["GET", "POST", "PUT", "DELETE"]

	def inner(fn):
		whitelisted.append(fn)
		allowed_http_methods[fn] = list(methods)
		if allow_guest:
			guest_methods.append(fn)
		return fn

	return inner


def _is_whitelisted(method):
	# frappe.is_whitelisted: a guest may call only guest_methods.
	# Any other session user may call a whitelisted method.
	is_guest = frappe.session["user"] == "Guest"
	if method not in whitelisted or (is_guest and method not in guest_methods):
		raise PermissionError(f"Function {method.__module__}.{method.__name__} is not whitelisted.")


def _is_valid_http_method(method):
	# frappe.handler.is_valid_http_method
	http_method = frappe.local.request.method
	if http_method not in allowed_http_methods[method]:
		raise PermissionError("Not permitted")


def _call(fn, *args, **kwargs):
	# frappe.call -> get_newargs drops kwargs the function does not accept,
	# including cmd from form_dict, ignore_permissions, and flags.
	signature = inspect.signature(fn)
	varkw = any(
		parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()
	)
	accepted = set(signature.parameters)
	if not varkw:
		kwargs = {key: value for key, value in kwargs.items() if key in accepted}
	kwargs.pop("ignore_permissions", None)
	kwargs.pop("flags", None)
	return fn(*args, **kwargs)


whitelisted = []
guest_methods = []
allowed_http_methods = {}

frappe = types.ModuleType("frappe")
frappe.whitelist = _whitelist
frappe.is_whitelisted = _is_whitelisted
frappe.is_valid_http_method = _is_valid_http_method
frappe.call = _call
frappe.only_for = _only_for
frappe.has_permission = _has_permission
frappe.get_roles = _roles_for
frappe.throw = _throw
frappe.PermissionError = PermissionError
frappe._dict = _dict
frappe.qb = _QueryBuilder()
frappe.local = types.SimpleNamespace(
	flags=types.SimpleNamespace(in_test=False),
	session=_dict(user="Guest"),
	form_dict=_dict(),
	request=_dict(method="GET"),
)
frappe.session = frappe.local.session
frappe.form_dict = frappe.local.form_dict
frappe.flags = frappe.local.flags

permissions = types.ModuleType("frappe.permissions")
permissions.has_permission = _has_permission
permissions.get_roles = _roles_for
frappe.permissions = permissions

model = types.ModuleType("frappe.model")
document = types.ModuleType("frappe.model.document")


class BaseDocument:
	pass


document.BaseDocument = BaseDocument
model.document = document
utils = types.ModuleType("frappe.utils")
jinja = types.ModuleType("frappe.utils.jinja")
jinja.get_jenv = lambda: None
utils.jinja = jinja

sys.modules["frappe"] = frappe
sys.modules["frappe.permissions"] = permissions
sys.modules["frappe.model"] = model
sys.modules["frappe.model.document"] = document
sys.modules["frappe.utils"] = utils
sys.modules["frappe.utils.jinja"] = jinja

from print_designer.print_designer.page.print_designer import (  # noqa: E402
	print_designer as catalog,
)

CATALOG_METHOD = (
	"print_designer.print_designer.page.print_designer.print_designer.get_image_docfields"
)
RESTRICTED = "Restricted Payroll"
RESTRICTED_FIELDNAMES = {"employee_photo", "secret_scan"}


def invoke_catalog(user):
	"""Call the catalog the way /api/method does for this dotted path.

	frappe/api/v1.py handle_rpc_call sets form_dict.cmd and calls
	frappe.handler.handle, which calls execute_cmd. execute_cmd resolves the
	attribute, checks is_whitelisted and is_valid_http_method, then
	frappe.call with form_dict. hooks.py does not override this method, so
	override_whitelisted_method returns the original path.
	"""
	frappe.local.session.user = user
	frappe.session = frappe.local.session
	frappe.local.form_dict = _dict(cmd=CATALOG_METHOD)
	frappe.form_dict = frappe.local.form_dict
	frappe.local.request = _dict(method="GET")
	method = catalog.get_image_docfields
	_is_whitelisted(method)
	_is_valid_http_method(method)
	return _call(method, **frappe.local.form_dict)


def _restricted_rows(rows):
	return [
		row
		for row in rows
		if row.get("parent") == RESTRICTED
		or row.get("fieldname") in RESTRICTED_FIELDNAMES
		or row.get("options") == "confidential-folder"
	]


class TestImageFieldCatalogAuthorization(unittest.TestCase):
	def setUp(self):
		executed.clear()
		frappe.local.flags.in_test = False

	def test_guest_is_rejected_before_the_catalog_query(self):
		with self.assertRaises(PermissionError):
			invoke_catalog("Guest")
		self.assertEqual(executed, [])

	def test_signed_in_user_cannot_list_image_fields_on_unreadable_doctypes(self):
		"""A Sales User who can read Sales Invoice must not learn image fields on Restricted Payroll.

		Standard DocField rows and Custom Field rows are both in scope. PermissionError
		from a role gate is a pass. A result that still contains the restricted parent,
		field names, or options is a failure, including when a check ran for Sales Invoice
		and the query then returned every image field.
		"""
		try:
			rows = invoke_catalog("sales@example.com")
		except PermissionError:
			return

		self.assertEqual(_restricted_rows(rows), [])

	def test_system_manager_still_receives_standard_and_custom_image_fields(self):
		rows = invoke_catalog("manager@example.com")
		fieldnames = {row["fieldname"] for row in rows}
		parents = {row["parent"] for row in rows}
		self.assertEqual(parents, {"Sales Invoice", RESTRICTED})
		self.assertEqual(
			fieldnames,
			{"company_logo", "employee_photo", "banner", "secret_scan"},
		)
		labels = {row["label"] for row in rows}
		self.assertIn("Employee Photo", labels)
		self.assertIn("Secret Scan", labels)
		options = {row["options"] for row in rows}
		self.assertIn("confidential-folder", options)


if __name__ == "__main__":
	unittest.main()
