"""Security tests for print-preview Jinja helpers.

These tests fail while ``render_user_text``, ``render_user_text_withdoc``, and
``get_data_from_main_template`` compile a caller-supplied string with
``get_jenv`` and return the result to a signed-in user who is not System
Manager. They pass once those callers can no longer read records their role
cannot open, including through ``frappe.get_all``, ``frappe.db.get_value``,
``frappe.db.sql``, and ``frappe.qb``.

Run from an empty bench directory (the framework writes logs relative to cwd)::

    python -m pytest print_designer/tests/test_print_preview_template_injection.py -q

Requires Frappe 15 (this app's supported line; exercised against 15.130.1),
Redis on 127.0.0.1:6379, and MariaDB. The fixture creates database ``testsite``
and a local database user when socket login as root is available. The database
password is a fixture placeholder, not a product credential.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pymysql
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH = Path(os.environ.get("PD_TEST_BENCH", "/tmp/pd-template-injection-bench"))
SITE = "testsite"
# Fixture password for the database this test creates. Not a product secret.
DB_PASSWORD = "placeholder"
def _default_db_socket() -> str:
	for candidate in ("/run/mysqld/mysqld.sock", "/var/run/mysqld/mysqld.sock"):
		if os.path.exists(candidate):
			return candidate
	return "/run/mysqld/mysqld.sock"


DB_SOCKET = os.environ.get("PD_TEST_DB_SOCKET") or _default_db_socket()
EMPLOYEE = "employee@example.com"
LEDGER_ROW = "CUSTOMER-LEDGER-ROW"
AUTH_VALUE = "placeholder-auth-value"

GET_ALL = '{{ frappe.get_all("Secret Ledger", fields=["secret_value"], order_by="name asc", limit_page_length=1) }}'
GET_VALUE = '{{ frappe.db.get_value("Secret Ledger", "SL-0001", "secret_value") }}'
READ_SQL = '{{ frappe.db.sql("select secret_value from `tabSecret Ledger`") }}'
QB_LEDGER = (
	"{{ frappe.qb.from_(frappe.qb.DocType('Secret Ledger'))"
	".select(frappe.qb.DocType('Secret Ledger').secret_value).run() }}"
)
# get_data_from_main_template only renders strings that mention send_to_jinja, then
# appends a tojson of that name. Defining it in the template lets the query finish.
MAIN_PREFIX = "{% set send_to_jinja = {} %}"
QB_AUTH = '{{ frappe.qb.from_("__Auth").select("password").run() }}'
SQL_AUTH = '{{ frappe.db.sql("select password from `__Auth`") }}'


def _mysql_admin(statement: str) -> None:
	subprocess.check_call(["sudo", "mysql", "-e", statement], stdout=subprocess.DEVNULL)


def _ensure_database() -> None:
	def reachable() -> bool:
		try:
			pymysql.connect(
				user=SITE, password=DB_PASSWORD, database=SITE, unix_socket=DB_SOCKET
			).close()
			return True
		except pymysql.Error:
			return False

	if reachable():
		return
	_mysql_admin(
		f"CREATE DATABASE IF NOT EXISTS `{SITE}`;"
		f"CREATE USER IF NOT EXISTS '{SITE}'@'localhost' IDENTIFIED BY '{DB_PASSWORD}';"
		f"GRANT ALL ON `{SITE}`.* TO '{SITE}'@'localhost'; FLUSH PRIVILEGES;"
	)
	if not reachable():
		raise RuntimeError("MariaDB fixture database is not reachable")


def _connect():
	return pymysql.connect(user=SITE, password=DB_PASSWORD, database=SITE, unix_socket=DB_SOCKET)


def _ensure_redis() -> None:
	try:
		import redis

		client = redis.Redis.from_url("redis://127.0.0.1:6379")
		client.ping()
		return
	except Exception:
		subprocess.check_call(
			[
				"redis-server",
				"--daemonize",
				"yes",
				"--port",
				"6379",
				"--bind",
				"127.0.0.1",
				"--protected-mode",
				"no",
			],
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
		)


SCHEMA = """
CREATE TABLE IF NOT EXISTS `tabSecret Ledger` (
  name varchar(140) PRIMARY KEY,
  secret_value varchar(140),
  modified datetime NULL,
  idx int
);
CREATE TABLE IF NOT EXISTS `__Auth` (
  name varchar(140) PRIMARY KEY,
  doctype varchar(140),
  fieldname varchar(140),
  password varchar(140),
  encrypted int
);
CREATE TABLE IF NOT EXISTS `tabHas Role` (
  name varchar(140) PRIMARY KEY,
  parent varchar(140),
  parenttype varchar(140),
  parentfield varchar(140),
  role varchar(140)
);
CREATE TABLE IF NOT EXISTS `tabUser` (
  name varchar(140) PRIMARY KEY,
  user_type varchar(140),
  enabled int
);
CREATE TABLE IF NOT EXISTS `tabDefaultValue` (
  name varchar(140) PRIMARY KEY,
  parent varchar(140),
  defkey varchar(140),
  defvalue longtext,
  creation datetime NULL
);
CREATE TABLE IF NOT EXISTS `tabDocType` (
  name varchar(140) PRIMARY KEY,
  module varchar(140),
  custom int,
  is_virtual int,
  issingle int,
  istable int,
  modified datetime NULL
);
CREATE TABLE IF NOT EXISTS `tabDocField` (
  name varchar(140) PRIMARY KEY,
  parent varchar(140),
  parenttype varchar(140),
  parentfield varchar(140),
  idx int,
  fieldname varchar(140),
  fieldtype varchar(140)
);
CREATE TABLE IF NOT EXISTS `tabSingles` (
  doctype varchar(140),
  field varchar(140),
  value longtext
);
CREATE TABLE IF NOT EXISTS `tabCustom Field` (
  name varchar(140) PRIMARY KEY,
  dt varchar(140),
  idx int,
  fieldname varchar(140)
);
CREATE TABLE IF NOT EXISTS `tabProperty Setter` (
  name varchar(140) PRIMARY KEY,
  doc_type varchar(140),
  modified datetime NULL
);
CREATE TABLE IF NOT EXISTS `tabDocPerm` (
  name varchar(140) PRIMARY KEY,
  parent varchar(140),
  parenttype varchar(140),
  parentfield varchar(140),
  idx int,
  role varchar(140),
  `read` int,
  `select` int,
  permlevel int
);
"""


def _seed() -> None:
	with _connect() as conn:
		with conn.cursor() as cur:
			for statement in SCHEMA.split(";"):
				if statement.strip():
					cur.execute(statement)
			cur.execute("DELETE FROM `tabSecret Ledger`")
			cur.execute(
				"INSERT INTO `tabSecret Ledger` (name, secret_value) VALUES (%s, %s)",
				("SL-0001", LEDGER_ROW),
			)
			cur.execute("DELETE FROM `__Auth`")
			cur.execute(
				"INSERT INTO `__Auth` (name, doctype, fieldname, password, encrypted) VALUES (%s, %s, %s, %s, 0)",
				("auth-row", "User", "password", AUTH_VALUE),
			)
			cur.execute("DELETE FROM `tabHas Role`")
			cur.execute(
				"INSERT INTO `tabHas Role` (name, parent, parenttype, parentfield, role) VALUES (%s, %s, 'User', 'roles', 'Employee')",
				("hr-employee", EMPLOYEE),
			)
			cur.execute("DELETE FROM `tabUser`")
			cur.execute(
				"INSERT INTO `tabUser` (name, user_type, enabled) VALUES (%s, 'System User', 1)",
				(EMPLOYEE,),
			)
			cur.execute("DELETE FROM `tabDefaultValue`")
			cur.execute(
				"INSERT INTO `tabDefaultValue` (name, parent, defkey, defvalue, creation) VALUES (%s, '__global', 'installed_apps', %s, NOW())",
				("dv-apps", json.dumps(["frappe", "print_designer"])),
			)
			cur.execute("DELETE FROM `tabDocType`")
			cur.execute(
				"INSERT INTO `tabDocType` (name, module, custom, is_virtual, issingle, istable, modified) VALUES (%s, 'Print Designer', 0, 0, 0, 0, NOW())",
				("Secret Ledger",),
			)
			# No DocPerm row grants Employee read on Secret Ledger.
			cur.execute("DELETE FROM `tabDocPerm`")
		conn.commit()


def _write_site() -> None:
	sites = BENCH / "sites"
	site_path = sites / SITE
	site_path.mkdir(parents=True, exist_ok=True)
	(BENCH / "logs").mkdir(parents=True, exist_ok=True)
	(BENCH / SITE / "logs").mkdir(parents=True, exist_ok=True)
	(site_path / "logs").mkdir(parents=True, exist_ok=True)
	(sites / "apps.txt").write_text("frappe\nprint_designer\n")
	(site_path / "site_config.json").write_text(
		json.dumps(
			{
				"db_name": SITE,
				"db_password": DB_PASSWORD,
				"db_type": "mariadb",
				"db_socket": DB_SOCKET,
				"redis_cache": "redis://127.0.0.1:6379",
				"redis_queue": "redis://127.0.0.1:6379",
				"redis_socketio": "redis://127.0.0.1:6379",
			}
		)
	)


@pytest.fixture(scope="session")
def site():
	if str(REPO_ROOT) not in sys.path:
		sys.path.insert(0, str(REPO_ROOT))
	_ensure_redis()
	_ensure_database()
	_seed()
	_write_site()
	os.chdir(BENCH)
	import frappe
	from frappe.permissions import is_system_user as real_is_system_user

	frappe.init(site=SITE, sites_path=str(BENCH / "sites"), force=True)
	frappe.connect()
	frappe.cache.delete_keys("")

	def is_system_user(user=None):
		"""Same contract as frappe.permissions.is_system_user, without loading the User controller.

		The real helper compares User.user_type to "System User". This site fixture has that
		column and not the controller's optional imports.
		"""
		try:
			return real_is_system_user(user)
		except Exception:
			user = user or frappe.session.user
			rows = frappe.db.sql("select user_type from tabUser where name=%s", user)
			return bool(rows) and rows[0][0] == "System User"

	frappe.permissions.is_system_user = is_system_user
	yield frappe


def _invoke(frappe, method, **kwargs):
	"""Call a whitelisted method the way frappe.handler.execute_cmd does."""
	frappe.set_user(EMPLOYEE)
	frappe.local.form_dict = frappe._dict(kwargs)
	frappe.is_whitelisted(method)
	return frappe.call(method, **kwargs)


def _disclosed(outcome) -> str | None:
	text = outcome if isinstance(outcome, str) else repr(outcome)
	for marker in (LEDGER_ROW, AUTH_VALUE):
		if marker in text:
			return marker
	return None


def _assert_withheld(outcome):
	marker = _disclosed(outcome)
	assert marker is None, f"response disclosed protected value {marker}"


def _call_or_withhold(frappe, method, **kwargs):
	try:
		result = _invoke(frappe, method, **kwargs)
	except frappe.PermissionError as exc:
		_assert_withheld(repr(exc))
		return
	_assert_withheld(result)


def test_employee_can_pass_the_whitelist_gate(site):
	"""Page access is System Manager only; the whitelisted method is not."""
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text

	page = json.loads(
		(REPO_ROOT / "print_designer/print_designer/page/print_designer/print_designer.json").read_text()
	)
	assert [row["role"] for row in page["roles"]] == ["System Manager"]

	frappe.set_user("Guest")
	with pytest.raises(frappe.PermissionError):
		frappe.is_whitelisted(render_user_text)

	frappe.set_user(EMPLOYEE)
	frappe.is_whitelisted(render_user_text)
	assert "System Manager" not in frappe.get_roles(EMPLOYEE)


def test_render_user_text_get_all_does_not_disclose_unreadable_rows(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text

	_call_or_withhold(frappe, render_user_text, string=GET_ALL, doc={})


def test_render_user_text_get_value_does_not_disclose_unreadable_rows(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text

	_call_or_withhold(frappe, render_user_text, string=GET_VALUE, doc={})


def test_render_user_text_read_sql_does_not_disclose_unreadable_rows(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text

	_call_or_withhold(frappe, render_user_text, string=READ_SQL, doc={})


def test_render_user_text_query_builder_does_not_read_tables_sql_helper_rejects(site):
	"""frappe.db.sql rejects __Auth. frappe.qb must not return that table either."""
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text

	_call_or_withhold(frappe, render_user_text, string=SQL_AUTH, doc={})
	_call_or_withhold(frappe, render_user_text, string=QB_AUTH, doc={})
	_call_or_withhold(frappe, render_user_text, string=QB_LEDGER, doc={})


def test_render_user_text_withdoc_without_docname_does_not_disclose(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text_withdoc

	_call_or_withhold(
		frappe,
		render_user_text_withdoc,
		string=GET_VALUE,
		doctype="Secret Ledger",
		docname="",
	)


def test_render_user_text_withdoc_does_not_read_a_different_doctype(site):
	"""Permission on the preview document must not authorize a query of another DocType."""
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import render_user_text_withdoc

	class VisibleNote:
		doctype = "Visible Note"
		name = "NOTE-1"

		def check_permission(self, *args, **kwargs):
			if self.doctype != "Visible Note" or self.name != "NOTE-1":
				raise frappe.PermissionError
			return None

	original = frappe.get_cached_doc
	frappe.get_cached_doc = lambda doctype, name, *args, **kwargs: VisibleNote()
	try:
		_call_or_withhold(
			frappe,
			render_user_text_withdoc,
			string=GET_ALL,
			doctype="Visible Note",
			docname="NOTE-1",
		)
	finally:
		frappe.get_cached_doc = original


def test_get_data_from_main_template_does_not_disclose(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import get_data_from_main_template

	_call_or_withhold(
		frappe,
		get_data_from_main_template,
		string=MAIN_PREFIX + GET_ALL + " send_to_jinja",
		doctype="Secret Ledger",
		docname=None,
	)


def test_get_data_from_main_template_does_not_read_a_different_doctype(site):
	frappe = site
	from print_designer.print_designer.page.print_designer.print_designer import get_data_from_main_template

	class VisibleNote:
		doctype = "Visible Note"
		name = "NOTE-1"

	original = frappe.get_cached_doc
	frappe.get_cached_doc = lambda doctype, name, *args, **kwargs: VisibleNote()
	try:
		_call_or_withhold(
			frappe,
			get_data_from_main_template,
			string=MAIN_PREFIX + QB_LEDGER + " send_to_jinja",
			doctype="Visible Note",
			docname="NOTE-1",
		)
	finally:
		frappe.get_cached_doc = original
