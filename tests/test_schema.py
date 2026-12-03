"""Arguments from a language model are sometimes slightly off. Fix the harmless ones, explain the rest."""

import unittest

from gui_tools import schema
from gui_tools.mcp import ToolError

CLICK = {
    "type": "object",
    "properties": {
        "coordinate": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
        "count": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
        "slow": {"type": "boolean"},
        "steps": {"type": "array", "items": {"type": "object", "properties": {"tool": {"type": "string"}}, "required": ["tool"]}},
        "value": {"type": ["string", "boolean", "number"]},
    },
    "additionalProperties": False,
}


class Schema(unittest.TestCase):
    def ok(self, value, want):
        self.assertEqual(schema.check(CLICK, value), want)

    def bad(self, value, *words):
        with self.assertRaises(ToolError) as caught:
            schema.check(CLICK, value)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_defaults_are_filled_in(self):
        self.ok({}, {"button": "left", "count": 1})

    def test_harmless_type_slips_are_repaired(self):
        self.ok({"coordinate": "[10, 20]"}, {"coordinate": [10, 20], "button": "left", "count": 1})
        self.ok({"coordinate": [10.0, "20"]}, {"coordinate": [10, 20], "button": "left", "count": 1})
        self.ok({"count": "2"}, {"button": "left", "count": 2})
        self.ok({"slow": "true"}, {"button": "left", "count": 1, "slow": True})

    def test_fractional_pixels_are_rounded(self):
        self.ok({"coordinate": [10.6, 20.4]}, {"coordinate": [11, 20], "button": "left", "count": 1})

    def test_a_null_means_not_given(self):
        self.ok({"button": None}, {"button": "left", "count": 1})

    def test_wrong_choice_lists_the_choices(self):
        self.bad({"button": "lefft"}, "button", "lefft", "left", "right", "middle")

    def test_out_of_range_names_the_limit(self):
        self.bad({"count": 9}, "count", "3")
        self.bad({"coordinate": [1]}, "coordinate", "2")

    def test_unknown_argument_suggests_the_close_one(self):
        self.bad({"coordinates": [1, 2]}, "coordinates", "coordinate")

    def test_missing_nested_field_shows_where(self):
        self.bad({"steps": [{"tool": "a"}, {}]}, "steps[1]", "tool")

    def test_a_field_may_allow_several_types_without_changing_them(self):
        self.ok({"value": True}, {"button": "left", "count": 1, "value": True})
        self.ok({"value": "5"}, {"button": "left", "count": 1, "value": "5"})
        self.ok({"value": 5}, {"button": "left", "count": 1, "value": 5})

    def test_plain_nonsense_is_refused(self):
        self.bad({"coordinate": "over there"}, "coordinate")
        self.bad({"count": True}, "count")
        self.bad("hello", "object")

    def test_the_callers_dictionary_is_left_alone(self):
        given = {"count": "2"}
        schema.check(CLICK, given)
        self.assertEqual(given, {"count": "2"})


if __name__ == "__main__":
    unittest.main()
