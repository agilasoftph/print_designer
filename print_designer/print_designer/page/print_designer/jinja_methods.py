from print_designer.print_designer.page.print_designer.print_designer import _render_user_text


def render_user_text(string, doc, row=None, send_to_jinja=None):
	"""Jinja method for Print Format templates; deliberately not whitelisted.

	The whitelisted method of the same name is restricted to System Manager. Templates keep
	calling it by this name, which frappe takes from the function's __name__.
	"""
	return _render_user_text(string=string, doc=doc, row=row, send_to_jinja=send_to_jinja)
