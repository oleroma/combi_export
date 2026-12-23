"""The one-field value syntax ('15\\B\\*|x_*') and the node group / node naming fields ('\\C\\2|B')."""
import itertools
import unittest

import combi_export as ce

NO_NAMING = {"dir": None, "tag": None}
MENU = ["A", "B", "C"]


def stored_fields(text, override_type, items=None):
    return None if text is None else ce.fields.read_expr_value(ce.fields.lex_expr(text), override_type, items)


def parse(text, override_type="INT", stored="15", items=None):
    return ce.fields.parse_value_field(text, override_type, items, stored_fields(stored, override_type, items))


def value_of(fields, override_type):
    if fields["use_sweep"]: return "sweep"
    if override_type in ('MENU', 'BOOLEAN'): return fields["value_menu"]
    return {"INT": int, "FLOAT": float}.get(override_type, str)(fields["value_string"])


def naming(text, override_type="INT", stored="15", **kw):
    """(value, folders, filename tokens) a field gives."""
    fields, templates = parse(text, override_type, stored, **kw)
    value = value_of(fields, override_type)
    names = {kind: sum(ce.naming.value_name_parts(value, templates[kind], kind), []) if templates[kind] is not None else []
             for kind in ("dir", "tag")}
    return value, names["dir"], names["tag"]


class ReadmeTableTests(unittest.TestCase):
    """The value field table of the README (value 15, object Box)."""

    def test_table(self):
        rows = [
            ("15", [], []), ("15\\*", ["15"], []), ("15|*", [], ["15"]), ("15\\*|*", ["15"], ["15"]),
            ("15\\big", ["big"], []), ("15|big", [], ["big"]), ("15\\*_mm", ["15_mm"], []), ("15\\size_*", ["size_15"], []),
            ("15|*_mm", [], ["15_mm"]), ("15\\B\\*", ["B", "15"], []), ("15|B_*", [], ["B", "15"]),
            ("15\\big|*", ["big"], ["15"]), ("15\\big|small", ["big"], ["small"]),
        ]
        for text, folders, tokens in rows:
            with self.subTest(field=text):
                self.assertEqual(naming(text, stored=None), (15, folders, tokens))

    def test_shortcuts_go_on_with_the_value(self):
        for short, full in (("15\\", "15\\*"), ("15|", "15|*"), ("15\\B\\", "15\\B\\*"), ("15\\|", "15\\*|*"), ("15\\B\\|x", "15\\B\\*|x"),
                            ("15/B/*", "15\\B\\*"), (" 15 \\ B \\ * | x ", "15\\B\\*|x"), ("15|x\\B", "15\\B|x")):
            with self.subTest(short=short):
                self.assertEqual(naming(short), naming(full))

    def test_sweeps(self):
        fields, templates = parse("0:0.5:5\\*", "FLOAT", "1")
        self.assertEqual((fields["sweep_start"], fields["sweep_step"], fields["sweep_count"]), ("0", "0.5", "5"))
        self.assertEqual(templates, {"dir": "*", "tag": None})
        for text, strings in (("{a, b}|*", "a, b"), ("{a/b, c|d}|*", "a/b, c|d")):
            fields, templates = parse(text, "STRING", "x")
            self.assertEqual((fields["use_sweep"], fields["sweep_range"], templates["tag"]), (True, strings, "*"))
        fields, templates = parse("*\\*", "MENU", "A", items=MENU)
        self.assertEqual((fields, templates["dir"]), ({"use_sweep": True}, "*"))


class ValueTests(unittest.TestCase):
    def test_only_the_text_before_the_marks_is_the_value(self):
        self.assertEqual(naming("\\16"), (15, ["16"], []))
        self.assertEqual(naming("\\15"), (15, ["15"], []))
        self.assertEqual(parse("\\15")[1], {"dir": "15", "tag": None})
        self.assertEqual(naming("16\\15\\*"), (16, ["15", "16"], []))

    def test_without_a_value_the_field_keeps_it(self):
        self.assertEqual(naming("\\big"), (15, ["big"], []))
        self.assertEqual(naming("|B_*"), (15, [], ["B", "15"]))
        with self.assertRaises(ValueError):
            parse("\\big", stored=None)

    def test_value_more_than_once(self):
        self.assertEqual(naming("15\\*\\*_mm"), (15, ["15", "15_mm"], []))
        self.assertEqual(naming("15\\*_mm*"), (15, ["15_mm15"], []))
        self.assertEqual(naming("15|B_x*y"), (15, [], ["B", "x15y"]))

    def test_underscores_are_plain_text(self):
        self.assertEqual(naming("my_text", "STRING", "x"), ("my_text", [], []))
        self.assertEqual(naming("_x_\\_a_|_b_", "STRING", "x"), ("_x_", ["_a_"], ["_b_"]))
        self.assertEqual(naming("a/b_".join('""') + "\\*_mm", "STRING", "x"), ("a/b_", ["a_b__mm"], []))
        self.assertEqual(naming("Mode_A", "MENU", "Mode_B", items=["Mode_A", "Mode_B"]), ("Mode_A", [], []))

    def test_quotes_are_literal(self):
        self.assertEqual(naming('"a\\b"', "STRING", "x"), ("a\\b", [], []))
        self.assertEqual(naming('"a|b"|x', "STRING", "x"), ("a|b", [], ["x"]))
        self.assertEqual(naming('"{a}"', "STRING", "x"), ("{a}", [], []))

    def test_spaces_in_names(self):
        self.assertEqual(naming("15\\my dir\\*|my tag"), (15, ["my_dir", "15"], ["my_tag"]))

    def test_menu_and_boolean_items(self):
        self.assertEqual(naming("b", "MENU", "A", items=MENU)[0], "B")
        self.assertEqual(naming("true", "BOOLEAN", "False")[0], "True")


class RejectionTests(unittest.TestCase):
    def test_rejected(self):
        cases = [("1.5", "INT"), ("abc", "INT"), ("0:1:1001", "FLOAT"), ("0:1:0", "FLOAT"), ("0:1", "FLOAT"),
                 ("\\a<b", "INT"), ("\\a|b\\c", "INT"), ("|a|b", "INT"), ('\\"*"', "INT"), ("15_big", "INT"), ("Z", "MENU"), ("{ , }", "STRING"),
                 # every step of a sweep differs; numbers are finite
                 ("0:0:5", "FLOAT"), ("1:0:3\\*", "INT"), ("0:1e-9:3", "FLOAT"), ("{a, b, a}", "STRING"),
                 ("nan", "FLOAT"), ("inf\\", "FLOAT"), ("-Infinity", "FLOAT"), ("1e999", "FLOAT"), ("0:nan:3", "FLOAT"),
                 ("1e308:1e308:3", "FLOAT"),
                 # sockets hold 32 bits
                 ("2147483648", "INT"), ("-2147483649", "INT"), ("2147483646:1:3", "INT"), ("1e39", "FLOAT"), ("3e38:1e38:2", "FLOAT")]
        for text, override_type in cases:
            with self.subTest(field=text, type=override_type):
                with self.assertRaises(ValueError):
                    parse(text, override_type, None if override_type != "MENU" else "A", items=MENU if override_type == "MENU" else None)

    def test_largest_numbers(self):
        for text, override_type in (("2147483647", "INT"), ("-2147483648", "INT"), ("3.4028234e38", "FLOAT")):
            self.assertEqual(parse(text, override_type)[0]["value_string"], text)

    def test_a_sweep_through_zero_has_no_minus_zero(self):
        values = ce.fields.number_sweep_values("0.3", "-0.1", "4", "FLOAT")
        self.assertEqual([ce.naming.value_name(v, "dir") for v in (*values, -0.0)], ["0.3", "0.2", "0.1", "0", "0"])

    def test_single_step_sweep_may_have_any_step(self):
        self.assertTrue(parse("2:0:1\\*", "FLOAT")[0]["use_sweep"])

    def test_numbers_never_hold_underscores(self):
        # int('1_0') would accept it
        with self.assertRaises(ValueError):
            ce.fields.read_expr_value(ce.fields.lex_expr("1_0"), "INT")


class ComposeTests(unittest.TestCase):
    """compose_value_field writes stored data as a field that parses back to the same value and naming."""

    def test_every_value_and_naming_reads_back(self):
        """No combination is an exception, whatever the text value holds, also with nothing stored to fall back on."""
        texts = ["".join(t) for n in (1, 2, 3) for t in itertools.product('a1_ /\\|"{}*,', repeat=n)] + ["a/b_", "my text", "{a, b}", "_x_mm"]
        folders = (None, "*", "big", "F/*", "*_mm", "x_*", "F/big", "*/x", "a*b*", "_", "_*", "1")
        tags = (None, "*", "t_*", "*_mm", "x", "x_", "_x_*", "a/*")
        for value in texts:
            for override_type, items, fields in (("STRING", None, {"use_sweep": False, "value_string": value}),
                                                 ("MENU", [value, "other"], {"use_sweep": False, "value_menu": value}),
                                                 ("STRING", None, {"use_sweep": True, "sweep_range": f"{value}x, b"})):
                for folder, tag in itertools.product(folders, tags) if len(value) != 3 else (("*_mm", "t_*"), (None, None)):
                    templates = {"dir": folder, "tag": tag}
                    shown = ce.fields.compose_value_field(fields, templates, override_type)
                    again, names = ce.fields.parse_value_field(shown, override_type, items)
                    self.assertTrue(ce.fields.same_fields(override_type, again, fields), (value, shown, again))
                    self.assertEqual(names, templates, (value, shown))

    def test_display(self):
        def shown(value, folder, tag, override_type="STRING"):
            return ce.fields.compose_value_field({"use_sweep": False, "value_string": value}, {"dir": folder, "tag": tag}, override_type)
        for args, text in ((("15", "big", None, "INT"), "15 \\big"), (("15", None, "big", "INT"), "15 |big"), (("15", "big", "*", "INT"), "15 \\big|*"),
                           (("15", "15", None, "INT"), "15 \\15"), (("15", None, None, "INT"), "15"), (("15", "B/*", "x_*", "FLOAT"), "15 \\B\\*|x_*"),
                           (("_x", "*_mm", None), "_x \\*_mm"), (("a{b", None, None), "a{b"), (("a/b_", "*_mm", "*"), '"a/b_" \\*_mm|*'), (("*", "", None), "* \\*")):
            with self.subTest(args=args):
                self.assertEqual(shown(*args), text)
        self.assertEqual(ce.fields.compose_value_field(None, {"dir": "*", "tag": None}, "STRING"), "\\*")


class BlockNamingTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ce.fields.parse_block_naming("\\C\\2|B"), ("C/2", "B"))
        self.assertEqual(ce.fields.parse_block_naming("C/2"), ("C/2", ""))
        self.assertEqual(ce.fields.parse_block_naming("|B"), ("", "B"))
        self.assertEqual(ce.fields.parse_block_naming(""), ("", ""))
        self.assertEqual(ce.fields.parse_block_naming("\\_a"), ("_a", ""))
        for text in ("\\a:b", "\\*", "|a|b"):
            with self.assertRaises(ValueError):
                ce.fields.parse_block_naming(text)

    def test_parse_replaces_spaces(self):
        parse = ce.fields.parse_block_naming
        self.assertEqual(parse("\\my dir\\sub dir"), ("my_dir/sub_dir", ""))
        self.assertEqual(parse("|my tag"), ("", "my_tag"))
        self.assertEqual(parse('\\"my dir"'), ("my_dir", ""))
        self.assertEqual(parse("my dir/b"), ("my_dir/b", ""))
        # Edge spaces are no part of a name
        self.assertEqual(parse("  \\a b | c d  "), ("a_b", "c_d"))

    def test_compose_round_trip(self):
        for sub_path, tag in (("C/2", "B"), ("X", ""), ("", "B_2"), ("_odd", "")):
            with self.subTest(sub_path=sub_path, tag=tag):
                self.assertEqual(ce.fields.parse_block_naming(ce.fields.compose_block_naming(sub_path, tag)), (sub_path, tag))
