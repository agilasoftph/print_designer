import re
from typing import Literal

import frappe
from frappe.model.document import BaseDocument
from frappe.utils.jinja import get_jenv


@frappe.whitelist(allow_guest=False)
def render_user_text_withdoc(string, doctype, docname=None, row=None, send_to_jinja=None):
	if not row:
		row = {}
	if not send_to_jinja:
		send_to_jinja = {}

	if not docname or docname == "":
		return render_user_text(string=string, doc={}, row=row, send_to_jinja=send_to_jinja)
	doc = frappe.get_cached_doc(doctype, docname)
	doc.check_permission()
	return render_user_text(string=string, doc=doc, row=row, send_to_jinja=send_to_jinja)


@frappe.whitelist(allow_guest=False)
def get_meta(doctype):
	return frappe.get_meta(doctype).as_dict()


@frappe.whitelist(allow_guest=False)
def render_user_text(string, doc, row=None, send_to_jinja=None):
	if not row:
		row = {}
	if not send_to_jinja:
		send_to_jinja = {}

	jinja_vars = {}
	if isinstance(send_to_jinja, dict):
		jinja_vars = send_to_jinja
	elif send_to_jinja != "" and isinstance(send_to_jinja, str):
		try:
			jinja_vars = frappe.parse_json(send_to_jinja)
		except Exception:
			pass

	if not (isinstance(row, dict) or issubclass(row.__class__, BaseDocument)):
		if isinstance(row, str):
			try:
				row = frappe.parse_json(row)
			except Exception:
				raise TypeError("row must be a dict")
		else:
			raise TypeError("row must be a dict")

	if not issubclass(doc.__class__, BaseDocument):
		# This is when we send doc from client side as a json string
		if isinstance(doc, str):
			try:
				doc = frappe.parse_json(doc)
			except Exception:
				raise TypeError("doc must be a dict or subclass of BaseDocument")

	jenv = get_jenv()
	result = {}
	try:
		result["success"] = 1
		result["message"] = jenv.from_string(string).render({"doc": doc, "row": row, **jinja_vars})
	except Exception as e:
		"""
		string is provided by user and there is no way to know if it is correct or not so log the error from client side
		"""
		result["success"] = 0
		result["error"] = e
	return result


@frappe.whitelist(allow_guest=False)
def get_data_from_main_template(string, doctype, docname=None, settings=None):
	if not settings:
		settings = {}

	result = {}
	if string.find("send_to_jinja") == -1:
		result["success"] = 1
		result["message"] = ""
		return result
	string = string + "{{ send_to_jinja|tojson }}"
	if not isinstance(settings, dict):
		if isinstance(settings, str):
			try:
				settings = frappe.parse_json(settings)
			except Exception:
				raise TypeError("settings must be a dict")
		else:
			raise TypeError("settings must be a dict")
	if not docname or docname == "":
		doc = {}
	else:
		doc = frappe.get_cached_doc(doctype, docname)

	jenv = get_jenv()
	try:
		result["success"] = 1
		result["message"] = jenv.from_string(string).render({"doc": doc, "settings": settings}).strip()
	except Exception as e:
		"""
		string is provided by user and there is no way to know if it is correct or not
		also doc is required if used in string else it is not required so there is no way
		for us to decide whether to run this or not if doc is not available
		"""
		result["success"] = 0
		result["error"] = e

	return result


@frappe.whitelist(allow_guest=False)
def get_image_docfields():
    def fetch_image_fields(table_name, parent_field_name):
        table = frappe.qb.DocType(table_name)
        return (
            frappe.qb.from_(table)
            .select(
                table.name,
                getattr(table, parent_field_name).as_("parent"),
                table.fieldname,
                table.fieldtype,
                table.label,
                table.options,
            )
            .where(table.fieldtype.isin(["Image", "Attach Image"]))
            .orderby(getattr(table, parent_field_name))
            .run(as_dict=True)
        )

    # Fetch standard image fields
    standard_fields = fetch_image_fields("DocField", "parent")

    # Fetch custom image fields
    custom_fields = fetch_image_fields("Custom Field", "dt")

    return standard_fields + custom_fields


@frappe.whitelist()
def convert_css(css_obj):
	string_css = ""
	if css_obj:
		for item in css_obj.items():
			string_css += (
				"".join(["-" + i.lower() if i.isupper() else i for i in item[0]]).lstrip("-")
				+ ":"
				+ str(item[1] if item[1] != "" or item[0] != "backgroundColor" else "transparent")
				+ "!important;"
			)
	string_css += "user-select: all;"
	return string_css


def parse_float_and_unit(input_text, default_unit="px"):
	if isinstance(input_text, (int, float)):
		return {"value": input_text, "unit": default_unit}
	if not isinstance(input_text, str):
		return

	number = float(re.search(r"[+-]?([0-9]*[.])?[0-9]+", input_text).group())
	valid_units = [r"px", r"mm", r"cm", r"in"]
	unit = [match.group() for rx in valid_units if (match := re.search(rx, input_text))]

	return {"value": number, "unit": unit[0] if len(unit) == 1 else default_unit}


@frappe.whitelist()
def convert_uom(
	number: float,
	from_uom: Literal["px", "mm", "cm", "in"] = "px",
	to_uom: Literal["px", "mm", "cm", "in"] = "px",
	only_number: bool = False,
) -> float:
	unit_values = {
		"px": 1,
		"mm": 3.7795275591,
		"cm": 37.795275591,
		"in": 96,
	}
	from_px = (
		{
			"to_px": 1,
			"to_mm": unit_values["px"] / unit_values["mm"],
			"to_cm": unit_values["px"] / unit_values["cm"],
			"to_in": unit_values["px"] / unit_values["in"],
		},
	)
	from_mm = (
		{
			"to_mm": 1,
			"to_px": unit_values["mm"] / unit_values["px"],
			"to_cm": unit_values["mm"] / unit_values["cm"],
			"to_in": unit_values["mm"] / unit_values["in"],
		},
	)
	from_cm = (
		{
			"to_cm": 1,
			"to_px": unit_values["cm"] / unit_values["px"],
			"to_mm": unit_values["cm"] / unit_values["mm"],
			"to_in": unit_values["cm"] / unit_values["in"],
		},
	)
	from_in = {
		"to_in": 1,
		"to_px": unit_values["in"] / unit_values["px"],
		"to_mm": unit_values["in"] / unit_values["mm"],
		"to_cm": unit_values["in"] / unit_values["cm"],
	}
	converstion_factor = (
		{"from_px": from_px, "from_mm": from_mm, "from_cm": from_cm, "from_in": from_in},
	)
	if only_number:
		return round(number * converstion_factor[0][f"from_{from_uom}"][0][f"to_{to_uom}"], 3)
	return (
		f"{round(number * converstion_factor[0][f'from_{from_uom}'][0][f'to_{to_uom}'], 3)}{to_uom}"
	)


MAX_BARCODE_VALUE_LENGTH = 80
MAX_BARCODE_IMAGE_EDGE_PX = 8192
MAX_BARCODE_TEXT_LENGTH = 80
MAX_BARCODE_TEXT_NEWLINES = 2

QRCODE_INT_OPTION_LIMITS = {
	"scale": (1, 10),
	"quiet_zone": (0, 4),
}

# Lengths are millimetres, font_size is points, dpi is pixels per inch.
LINEAR_BARCODE_NUMBER_OPTION_LIMITS = {
	"module_width": (0.2, 0.5),
	"module_height": (1, 20),
	"quiet_zone": (0, 10),
	"dpi": (72, 300),
	"margin_top": (0, 5),
	"margin_bottom": (0, 5),
	"font_size": (0, 24),
	"text_distance": (0, 5),
	"text_line_distance": (0, 5),
}

# python-barcode copies every option that matches a writer attribute onto the
# writer (including font_path, format and mode), so only these are forwarded.
LINEAR_BARCODE_PASSTHROUGH_OPTIONS = ("foreground", "background", "write_text", "center_text")


def _bounded_number(name, value, minimum, maximum, integer=False):
	if isinstance(value, bool) or not isinstance(value, (int, float, str)):
		frappe.throw(f"Barcode option {name} must be a number")
	try:
		number = float(value)
	except ValueError:
		frappe.throw(f"Barcode option {name} must be a number")
	if not minimum <= number <= maximum:
		frappe.throw(f"Barcode option {name} must be between {minimum} and {maximum}")
	if integer:
		if number != int(number):
			frappe.throw(f"Barcode option {name} must be a whole number")
		return int(number)
	return number


def _validate_barcode_value_length(barcode_value):
	if len(str(barcode_value)) > MAX_BARCODE_VALUE_LENGTH:
		frappe.throw(f"Barcode value must be at most {MAX_BARCODE_VALUE_LENGTH} characters")


def _validate_barcode_image_size(width_px, height_px):
	if not (
		0 < width_px <= MAX_BARCODE_IMAGE_EDGE_PX and 0 < height_px <= MAX_BARCODE_IMAGE_EDGE_PX
	):
		frappe.throw(
			f"Barcode image would be {width_px}x{height_px} pixels; "
			f"each side must be at most {MAX_BARCODE_IMAGE_EDGE_PX} pixels"
		)


def _sanitize_linear_barcode_options(options):
	if not isinstance(options, dict):
		frappe.throw("Barcode options must be an object")

	sanitized = {key: options[key] for key in LINEAR_BARCODE_PASSTHROUGH_OPTIONS if key in options}
	for key, (minimum, maximum) in LINEAR_BARCODE_NUMBER_OPTION_LIMITS.items():
		if key in options:
			sanitized[key] = _bounded_number(key, options[key], minimum, maximum)

	if "text" in options:
		text = options["text"]
		if not isinstance(text, str):
			frappe.throw("Barcode option text must be a string")
		if len(text) > MAX_BARCODE_TEXT_LENGTH or text.count("\n") > MAX_BARCODE_TEXT_NEWLINES:
			frappe.throw(
				f"Barcode option text must be at most {MAX_BARCODE_TEXT_LENGTH} characters "
				f"and {MAX_BARCODE_TEXT_NEWLINES + 1} lines"
			)
		sanitized["text"] = text

	return sanitized


@frappe.whitelist()
def get_barcode(
	barcode_format, barcode_value, options=None, width=None, height=None, png_base64=False
):
	if not options:
		options = {}

	options = frappe.parse_json(options)

	if isinstance(barcode_value, str) and barcode_value.startswith("<svg"):
		import re

		barcode_value = re.search(r'data-barcode-value="(.*?)">', barcode_value).group(1)

	if barcode_value == "":
		fallback_html_string = """
			<div class="fallback-barcode">
				<div class="content">
					<span>No Value was Provided to Barcode</span>
				</div>
			</div>
		"""
		return {"type": "svg", "value": fallback_html_string}

	if barcode_format == "qrcode":
		return get_qrcode(barcode_value, options, png_base64)

	_validate_barcode_value_length(barcode_value)
	options = _sanitize_linear_barcode_options(options)

	from io import BytesIO

	import barcode
	from barcode.writer import ImageWriter, SVGWriter, mm2px

	class PDImageWriter(ImageWriter):
		def _init(self, code):
			width_mm, height_mm = self.calculate_size(len(code[0]), len(code))
			_validate_barcode_image_size(
				int(mm2px(width_mm, self.dpi)), int(mm2px(height_mm, self.dpi))
			)
			ImageWriter._init(self, code)

	class PDSVGWriter(SVGWriter):
		def __init__(self):
			SVGWriter.__init__(self)

		def calculate_viewbox(self, code):
			vw, vh = self.calculate_size(len(code[0]), len(code))
			return vw, vh

		def _init(self, code):
			SVGWriter._init(self, code)
			vw, vh = self.calculate_viewbox(code)
			if not width:
				self._root.removeAttribute("width")
			else:
				self._root.setAttribute("width", f"{width * 3.7795275591}")
			if not height:
				self._root.removeAttribute("height")
			else:
				self._root.setAttribute("height", height)

			self._root.setAttribute("viewBox", f"0 0 {vw * 3.7795275591} {vh * 3.7795275591}")

	if barcode_format not in barcode.PROVIDED_BARCODES:
		return (
			f"Barcode format {barcode_format} not supported. Valid formats are: {barcode.PROVIDED_BARCODES}"
		)
	writer = PDImageWriter() if png_base64 else PDSVGWriter()
	barcode_class = barcode.get_barcode_class(barcode_format)

	try:
		barcode = barcode_class(barcode_value, writer)
	except Exception:
		frappe.msgprint(
			f"Invalid barcode value <b>{barcode_value}</b> for format <b>{barcode_format}</b>",
			raise_exception=True,
			alert=True,
			indicator="red",
		)

	stream = BytesIO()
	barcode.write(stream, options)
	barcode_value = stream.getvalue().decode("utf-8")
	stream.close()

	if png_base64:
		import base64

		barcode_value = base64.b64encode(barcode_value)

	return {"type": "png_base64" if png_base64 else "svg", "value": barcode_value}


def get_qrcode(barcode_value, options=None, png_base64=False):
	from io import BytesIO

	import pyqrcode

	if not options:
		options = {}

	options = frappe.parse_json(options)
	if not isinstance(options, dict):
		frappe.throw("Barcode options must be an object")
	options = {
		"scale": options.get("scale", 5),
		"module_color": options.get("module_color", "#000000"),
		"background": options.get("background", "#ffffff"),
		"quiet_zone": options.get("quiet_zone", 1),
	}
	for key, (minimum, maximum) in QRCODE_INT_OPTION_LIMITS.items():
		options[key] = _bounded_number(key, options[key], minimum, maximum, integer=True)
	if png_base64:
		_validate_barcode_value_length(barcode_value)

	qr = pyqrcode.create(barcode_value)
	stream = BytesIO()
	if png_base64:
		from pyqrcode.builder import _get_png_size

		edge = _get_png_size(qr.version, options["scale"], options["quiet_zone"])
		_validate_barcode_image_size(edge, edge)
		qrcode_svg = qr.png_as_base64_str(**options)
	else:
		options.update(
			{"svgclass": "print-qrcode", "lineclass": "print-qrcode-path", "omithw": True, "xmldecl": False}
		)
		qr.svg(stream, **options)
		qrcode_svg = stream.getvalue().decode("utf-8")
		stream.close()

	return {"type": "png_base64" if png_base64 else "svg", "value": qrcode_svg}
