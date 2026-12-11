"""Bounds for barcode images rendered by ``get_barcode``.

These tests are expected to fail while the unbounded-image vulnerability is
present, and to pass once ``get_barcode`` / ``get_qrcode`` reject unsafe
input before building an image.

Contract for the fix:

* Raise ``frappe.ValidationError`` (``frappe.throw``) before rendering.
* Do not call the QR PNG builder (``pyqrcode.builder._png``) or
  ``PIL.Image.new`` for a rejected request. Rendering and then raising is
  still a failure.
* Accept the in-range calls below. The print designer UI sends quiet zone
  ``1`` and no scale; QR scale then defaults to ``5``.

Limits (inclusive). Values outside them are rejected. Non-numeric values
(including bools) are rejected. Numeric strings are evaluated as numbers.

* QR ``scale``: integer 1..10
* QR ``quiet_zone``: integer 0..4
* barcode value length: 0..80 (empty still returns the existing fallback)
* linear ``module_width``: 0.2..0.5 millimetres
* linear ``module_height``: 1..20 millimetres
* linear ``quiet_zone``: 0..10 millimetres
* ``dpi``: 72..300
* ``margin_top`` and ``margin_bottom``: 0..5 millimetres
* ``font_size``: 0..24 points
* ``text_distance`` and ``text_line_distance``: 0..5 millimetres
* writer ``text``: at most 80 characters and at most 2 newline characters
* output image: each edge at most 8192 pixels

SVG output is not asserted. ``pyqrcode.builder._svg`` draws one path, not a
pixel buffer, so a large SVG scale does not allocate the image this finding
describes. Every ``PROVIDED_BARCODES`` format shares the ``ImageWriter`` path
covered here with Code 128.
"""

import base64
import json
import sys
import types
import unittest


def _parse_json(val):
	# Same behavior as frappe.utils.parse_json (v15): decode strings, pass dicts through.
	if isinstance(val, str):
		val = json.loads(val)
	if isinstance(val, dict):
		return dict(val)
	return val


class ValidationError(Exception):
	pass


def _throw(msg, exc=None, title=None, **kwargs):
	raise (exc or ValidationError)(msg)


def _msgprint(msg, raise_exception=False, **kwargs):
	if raise_exception:
		raise ValidationError(msg)


def _install_frappe_stub():
	# Leave a real Frappe install in place. The stub exists so this file can
	# import the helper without a site.
	if "frappe" in sys.modules:
		return
	frappe_mod = types.ModuleType("frappe")
	frappe_mod.whitelist = lambda *args, **kwargs: (lambda fn: fn)
	frappe_mod.parse_json = _parse_json
	frappe_mod.ValidationError = ValidationError
	frappe_mod.throw = _throw
	frappe_mod.msgprint = _msgprint
	frappe_mod._dict = dict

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
	utils.parse_json = _parse_json

	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.jinja"] = jinja


_install_frappe_stub()

from print_designer.print_designer.page.print_designer.print_designer import (  # noqa: E402
	get_barcode,
	get_qrcode,
)

import barcode.writer  # noqa: E402
import pyqrcode.builder  # noqa: E402


class RenderStarted(Exception):
	def __init__(self, detail):
		super().__init__(detail)
		self.detail = detail


MAX_EDGE = 8192


class BarcodeImageBoundsTest(unittest.TestCase):
	def setUp(self):
		self._png = pyqrcode.builder._png
		self._image_new = barcode.writer.Image.new
		self.png_calls = []
		self.image_calls = []

		def tracking_png(code, version, file, scale=1, module_color=(0, 0, 0, 255), background=(255, 255, 255, 255), quiet_zone=4, debug=False):
			self.png_calls.append({"scale": scale, "quiet_zone": quiet_zone, "version": version})
			size = pyqrcode.builder._get_png_size(version, scale, quiet_zone)
			if size > MAX_EDGE:
				raise RenderStarted({"png_edge": size, "scale": scale, "quiet_zone": quiet_zone})
			return self._png(code, version, file, scale, module_color, background, quiet_zone, debug)

		def tracking_new(mode, size, *args, **kwargs):
			width, height = int(size[0]), int(size[1])
			self.image_calls.append((width, height))
			if width > MAX_EDGE or height > MAX_EDGE or width * height > 8_000_000:
				raise RenderStarted({"image_size": (width, height)})
			return self._image_new(mode, size, *args, **kwargs)

		pyqrcode.builder._png = tracking_png
		barcode.writer.Image.new = tracking_new

	def tearDown(self):
		pyqrcode.builder._png = self._png
		barcode.writer.Image.new = self._image_new

	def _assert_rejected(self, call):
		rejected = sys.modules["frappe"].ValidationError
		with self.assertRaises(rejected):
			call()
		self.assertEqual(self.png_calls, [], "QR PNG renderer ran before the request was refused")
		self.assertEqual(self.image_calls, [], "barcode image was allocated before the request was refused")

	def test_in_range_qr_png_uses_scale(self):
		result = get_barcode(
			"qrcode",
			"A",
			{"scale": 5, "quiet_zone": 1, "module_color": "#000000", "background": "#ffffff"},
			png_base64=True,
		)
		self.assertEqual(result["type"], "png_base64")
		raw = base64.b64decode(result["value"])
		self.assertEqual(raw[12:16], b"IHDR")
		width = int.from_bytes(raw[16:20], "big")
		height = int.from_bytes(raw[20:24], "big")
		self.assertEqual((width, height), (115, 115))
		self.assertLessEqual(width, MAX_EDGE)
		self.assertEqual(len(self.png_calls), 1)

	def test_ui_qr_defaults_still_render(self):
		# The designer sends quiet_zone 1 and no scale. get_qrcode defaults scale to 5.
		result = get_qrcode("HELLO", {"background": "#ffffff", "quiet_zone": 1, "module_color": "#000000"})
		self.assertEqual(result["type"], "svg")
		self.assertIn("<svg", result["value"])
		self.assertEqual(self.png_calls, [])

	def test_empty_barcode_value_does_not_render(self):
		result = get_barcode("qrcode", "", {"scale": 5}, png_base64=True)
		self.assertEqual(result["type"], "svg")
		self.assertIn("No Value was Provided", result["value"])
		self.assertEqual(self.png_calls, [])
		self.assertEqual(self.image_calls, [])

	def test_in_range_code128_png_allocates_a_small_image(self):
		# python-barcode ImageWriter returns PNG bytes. The current helper then
		# decodes those bytes as text, so a successful render may still raise
		# UnicodeDecodeError after the small allocation. Either outcome is fine
		# as long as the allocated image stays inside the limit.
		try:
			get_barcode(
				"code128",
				"ABC",
				{"foreground": "#000000", "background": "#ffffff", "quiet_zone": 1},
				png_base64=True,
			)
		except UnicodeDecodeError:
			pass
		self.assertEqual(len(self.image_calls), 1)
		width, height = self.image_calls[0]
		self.assertGreater(width, 0)
		self.assertGreater(height, 0)
		self.assertLessEqual(width, MAX_EDGE)
		self.assertLessEqual(height, MAX_EDGE)
		self.assertEqual(self.png_calls, [])

	def test_qr_png_rejects_outsized_scale_and_quiet_zone(self):
		cases = {
			"scale several thousand": {"scale": 4000, "quiet_zone": 1},
			"scale float above cap": {"scale": 4000.9, "quiet_zone": 1},
			"scale numeric string": {"scale": "4000", "quiet_zone": 1},
			"scale non-numeric": {"scale": "nope", "quiet_zone": 1},
			"scale zero": {"scale": 0, "quiet_zone": 1},
			"scale negative": {"scale": -5, "quiet_zone": 1},
			"quiet zone": {"scale": 5, "quiet_zone": 100000},
			"quiet zone numeric string": {"scale": 5, "quiet_zone": "100000"},
			"quiet zone non-numeric": {"scale": 5, "quiet_zone": "wide"},
			"quiet zone negative": {"scale": 5, "quiet_zone": -1},
		}
		for name, options in cases.items():
			with self.subTest(name=name):
				self.png_calls.clear()
				self.image_calls.clear()
				self._assert_rejected(
					lambda options=options: get_barcode("qrcode", "A", options, png_base64=True)
				)

	def test_qr_png_rejects_oversized_options_from_json_string(self):
		# /api/method JSON bodies often deliver ``options`` as a JSON string.
		payload = json.dumps({"scale": 4000, "quiet_zone": 1})
		self._assert_rejected(lambda: get_barcode("qrcode", "A", payload, png_base64=1))

	def test_qr_png_rejects_long_value_before_rendering(self):
		self._assert_rejected(lambda: get_barcode("qrcode", "A" * 81, {"scale": 5, "quiet_zone": 1}, png_base64=True))

	def test_code128_png_rejects_size_options(self):
		cases = {
			"module_width": {"module_width": 1000},
			"module_width string": {"module_width": "1000"},
			"module_width non-numeric": {"module_width": "wide"},
			"module_width zero": {"module_width": 0},
			"module_width negative": {"module_width": -1},
			"module_height": {"module_height": 5000},
			"quiet_zone": {"quiet_zone": 100000},
			"dpi": {"dpi": 20000},
			"dpi zero": {"dpi": 0},
			"margin_top": {"margin_top": 100000},
			"margin_bottom": {"margin_bottom": 100000},
			"font_size": {"font_size": 500000},
			"text_distance": {"text_distance": 100000},
			"text_line_distance": {
				"write_text": False,
				"font_size": 10,
				"text": "A\nB",
				"text_line_distance": 100000,
			},
			"text newlines": {"write_text": False, "font_size": 20, "text": "\n" * 4000},
		}
		for name, options in cases.items():
			with self.subTest(name=name):
				self.png_calls.clear()
				self.image_calls.clear()
				self._assert_rejected(
					lambda options=options: get_barcode("code128", "ABC", options, png_base64=True)
				)

	def test_code128_png_rejects_long_value(self):
		# 400 symbols at the library's default module width is wider than 8192 pixels.
		self._assert_rejected(lambda: get_barcode("code128", "A" * 400, png_base64=True))

	def test_code128_png_rejects_json_string_module_width(self):
		payload = json.dumps({"module_width": 1000, "module_height": 15})
		self._assert_rejected(lambda: get_barcode("code128", "ABC", payload, png_base64=True))

	def test_direct_get_qrcode_png_rejects_scale(self):
		self._assert_rejected(lambda: get_qrcode("A", {"scale": 4000, "quiet_zone": 1}, png_base64=True))


if __name__ == "__main__":
	unittest.main()
