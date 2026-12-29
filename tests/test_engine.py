"""Variant generation and branch merging (walk_override_branch), checked through the planned output paths of real scene
data, and the UI's merge predictions (BranchScope) against them."""
import random
import types
import unittest
from unittest import mock

import bpy
import combi_export as ce
from helpers import BlenderTestCase, make_gn_group, make_object, make_preset, override, add_group, add_node, add_input, planned_paths


class EngineTestCase(BlenderTestCase):
    def setUp(self):
        super().setUp()
        self.group = make_gn_group()
        self.box = make_object("Box", group=self.group)
        self.preset = make_preset()
        self.scene = bpy.context.scene

    @property
    def col(self): return self.preset.collections[0]

    def obj_entry(self, name="Box"):
        return next(o for o in self.col.objects if o.name == name)

    def letters_and_numbers(self, letters=("A", "B", "C"), numbers=("1", "2", "3")):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", *(v + "\\*" for v in letters))
        override(self.preset.nodegroups, "Count", "INT", *(v + "\\*" for v in numbers))

    def assertPaths(self, expected):
        paths = planned_paths(self.preset)
        self.assertEqual(sorted(paths), sorted(expected))
        self.assertEqual(len(paths), len(set(paths)), "a path is written twice")
        self.assertCountsMatch()

    def assertCountsMatch(self):
        """The variant count (product of pool sizes without anchors) equals the variants generated, and every variant's
        values are all active when it is walked again."""
        for *_rest, ovrs in ce.targets.iter_export_objects(self.scene, self.preset):
            variants = list(ce.engine.generate_named_combinations(ovrs))
            self.assertEqual(ce.engine.count_override_combinations(ovrs), len(variants))
            for combo, _tags, _dirs in variants:
                active = ce.engine.walk_override_branch(ovrs, combo)[0]
                self.assertTrue(all(id(inp) in active for _ovr, inp in combo))


class CombinationTests(EngineTestCase):
    def test_no_overrides_one_file(self):
        self.assertPaths(["Box.stl"])

    def test_values_multiply(self):
        self.letters_and_numbers()
        self.assertPaths([f"{l}/{n}/Box.stl" for l in "ABC" for n in "123"])

    def test_inputs_sharing_a_value_still_multiply(self):
        override(self.scene.batch_stl_global_nodegroups, "Count", "INT", "1\\*", "2\\*")
        override(self.preset.nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        self.assertPaths(["1/1/Box.stl", "1/2/Box.stl", "2/1/Box.stl", "2/2/Box.stl"])

    def test_sweeps(self):
        override(self.preset.nodegroups, "Size", "FLOAT", "0:0.5:3\\*")
        override(self.preset.nodegroups, "Mode", "MENU", "*|*")
        self.assertPaths([f"{s}/Box_{m}.stl" for s in ("0", "0.5", "1") for m in "ABC"])

    def test_tags_follow_hierarchy_order(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A|*")
        self.col.use_tag, self.col.tag = True, "v2"
        override(self.col.nodegroups, "Count", "INT", "1|*")
        self.obj_entry().tag = "lid"
        self.assertPaths(["Box_A_v2_1_lid.stl"])

    def test_more_specific_level_replaces_the_value(self):
        make_object("Box2", group=self.group)
        ce.targets.sync_collection_objects(self.col)
        override(self.preset.nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\*")
        self.assertPaths(["3/Box.stl", "1/Box2.stl", "2/Box2.stl"])

    def test_block_keeps_its_folder_when_a_lower_level_replaces_its_values(self):
        """The folder of an inherited block does not depend on whether the block keeps a value of its own."""
        global_ng = lambda: self.scene.batch_stl_global_nodegroups[0]
        override(self.scene.batch_stl_global_nodegroups, "Size", "FLOAT", "1\\*", group_naming="\\G")
        self.assertPaths(["G/1/Box.stl"])
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\*")
        self.assertPaths(["G/3/Box.stl"])
        add_input(global_ng().nodes[0], "Count", "INT", "7\\*")
        self.assertPaths(["G/7/3/Box.stl"])
        # A block without naming whose values are all replaced still goes
        global_ng().sub_path = ""
        global_ng().nodes[0].inputs.remove(1)
        (*_rest, ovrs), = ce.targets.iter_export_objects(self.scene, self.preset)
        self.assertEqual([o.level for o in ovrs], ["OBJECT"])

    def test_overrides_skip_objects_without_the_group(self):
        make_object("Plain")
        ce.targets.sync_collection_objects(self.col)
        override(self.preset.nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        self.assertPaths(["1/Box.stl", "2/Box.stl", "Plain.stl"])

    def test_plain_values_clash(self):
        override(self.preset.nodegroups, "Size", "FLOAT", "1", "2")
        clashes = ce.targets.find_export_clashes(self.scene, self.preset, self.tmp)
        self.assertEqual(len(clashes), 1)

    def test_prefix_and_sub_folders(self):
        self.preset.preset_prefix, self.col.sub_path, self.obj_entry().sub_path = "out", "parts", "box"
        override(self.preset.nodegroups, "Count", "INT", "1\\*")
        self.assertPaths(["out/1/parts/box/Box.stl"])


class BranchMergeTests(EngineTestCase):
    """The Branch Merging examples of the README: letters A B C x numbers 1 2 3 upstream."""

    def block(self, naming, *values):
        ng = add_group(self.col.nodegroups, naming=naming)
        add_input(add_node(ng), "Size", "FLOAT", *values)
        return ng

    def test_block_merges_into_one_letter(self):
        self.letters_and_numbers()
        self.block("\\B", "1\\X", "2\\Y")
        self.assertPaths([f"{l}/{n}/Box.stl" for l in "AC" for n in "123"] + [f"B/{n}/{x}/Box.stl" for n in "123" for x in "XY"])

    def test_block_chain(self):
        self.letters_and_numbers()
        self.block("\\C\\2", "1\\X", "2\\Y")
        expected = [f"{l}/{n}/Box.stl" for l in "ABC" for n in "123" if (l, n) != ("C", "2")]
        self.assertPaths(expected + ["C/2/X/Box.stl", "C/2/Y/Box.stl"])

    def test_block_merges_into_every_number(self):
        self.letters_and_numbers()
        self.block("\\2", "1\\X", "2\\Y")
        expected = [f"{l}/{n}/Box.stl" for l in "ABC" for n in "13"]
        self.assertPaths(expected + [f"{l}/2/{x}/Box.stl" for l in "ABC" for x in "XY"])

    def test_value_merges_through_its_typed_folder(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A\\*", "B\\*", "C\\*")
        override(self.preset.nodegroups, "Count", "INT", "1\\B\\*", "2\\B\\*")
        self.assertPaths(["A/Box.stl", "B/1/Box.stl", "B/2/Box.stl", "C/Box.stl"])

    def test_value_merges_through_its_typed_token(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A|*", "B|*", "C|*")
        override(self.preset.nodegroups, "Count", "INT", "1|B_*", "2|B_*")
        self.assertPaths(["Box_A.stl", "Box_B_1.stl", "Box_B_2.stl", "Box_C.stl"])

    def test_token_chain_merges_into_one_branch_of_a_branch(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A|*", "B|*")
        override(self.preset.nodegroups, "Count", "INT", "1|*", "2|*")
        override(self.col.nodegroups, "Size", "FLOAT", "15|B_2_*")
        self.assertPaths(["Box_A_1.stl", "Box_A_2.stl", "Box_B_1.stl", "Box_B_2_15.stl"])

    def test_same_value_in_two_folders(self):
        """A sweep in one folder and a single value of it in another are different files."""
        override(self.preset.nodegroups, "Count", "INT", "1:1:3\\A\\*", "2\\C\\*")
        self.assertPaths(["A/1/Box.stl", "A/2/Box.stl", "A/3/Box.stl", "C/2/Box.stl"])

    def test_dead_block_never_applies(self):
        # X and Y only exist under A, so a block merging into C/X never applies
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A\\*", "B\\*", "C\\*")
        add_input(add_node(add_group(self.preset.nodegroups, naming="\\A")), "Size", "FLOAT", "1\\X", "2\\Y")
        dead = add_group(self.col.nodegroups, naming="\\C\\X")
        add_input(add_node(dead), "Count", "INT", "5\\*", "6\\*")
        self.assertPaths(["A/X/Box.stl", "A/Y/Box.stl", "B/Box.stl", "C/Box.stl"])

        scope, _ctx = ce.props.upstream_scope(dead)
        _ctx, res = scope.enter_block(dead, frozenset(), dead)
        self.assertTrue(ce.scope.scope_dead(res), "the UI does not flag the dead block")

    def test_live_merge_is_predicted(self):
        self.letters_and_numbers()
        ng = self.block("\\C\\2", "1\\X")
        scope, _ctx = ce.props.upstream_scope(ng)
        _ctx, res = scope.enter_block(ng, frozenset(), ng)
        self.assertFalse(ce.scope.scope_dead(res))
        self.assertEqual(res["dir"][0], ["C", "2"])

    def test_block_search_offers_names_under_the_typed_branch(self):
        self.letters_and_numbers()
        ng = add_group(self.col.nodegroups)
        offers = [text for text, _desc in ce.props.search_block_naming(ng, bpy.context, "\\C\\")]
        for n in "123": self.assertIn(f"\\C\\{n}\\", offers)
        self.assertFalse(any(text.startswith(("\\C\\A", "\\C\\B")) for text in offers))

    def test_value_search_offers_chains_with_the_value(self):
        self.letters_and_numbers(numbers=("1", "2"))
        val = override(self.col.nodegroups, "Size", "FLOAT", "15\\*").values[0]
        offers = [text for text, _desc in ce.props.search_value_expr(val, bpy.context, "15\\B\\")]
        for text in ("15\\B\\1\\*", "15\\B\\1\\", "15\\B\\2\\*", "15\\B\\2\\"): self.assertIn(text, offers)
        # The names before a '*' complete too, and the text after it stays
        offers = [text for text, _desc in ce.props.search_value_expr(val, bpy.context, "15\\B\\*_mm")]
        self.assertIn("15\\B\\1\\*_mm", offers)

    def test_value_search_offers_filename_chains(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "A|*", "B|*")
        val = override(self.col.nodegroups, "Size", "FLOAT", "15|*").values[0]
        offers = [text for text, _desc in ce.props.search_value_expr(val, bpy.context, "15|A")]
        for text in ("15|A_*", "15|A_"): self.assertIn(text, offers)

    def test_value_typed_as_a_name_is_offered_as_the_value(self):
        val = override(self.col.nodegroups, "Size", "FLOAT", "15\\*").values[0]
        for typed, offered in (("\\16", "16 \\*"), ("\\B\\16", "16 \\B\\*"), ("_16", "16 |*"), ("|16", "16 |*"), ("\\0:1:3", "0:1:3 \\*")):
            with self.subTest(typed=typed):
                self.assertIn(offered, [text for text, _desc in ce.props.search_value_expr(val, bpy.context, typed)])

    # Note: an inherited block keeps its folder only while one of its inputs survives resolve_overrides. Whether its
    # folder should also go when a lower level overrides every input is a design question, so it is not tested here.


class LiftTests(EngineTestCase):
    """A value or block that names a folder of the preset or collection goes there, without the settings that make
    folders below it."""

    def setUp(self):
        super().setUp()
        self.preset.preset_prefix, self.col.sub_path = "parts", "bumpers"

    def stock(self, *exprs):
        """Press (Count) and stem (Mode) folders on the collection, the stock switch (Flag) on the object."""
        override(self.col.nodegroups, "Count", "INT", "1\\*", "2\\*")
        override(self.col.nodegroups, "Mode", "MENU", "A\\*", "B\\*")
        return override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", *exprs)

    every = [f"parts/bumpers/{n}/{m}/Box.stl" for n in "12" for m in "AB"]

    def test_value_goes_into_the_preset_folder(self):
        self.stock("False", "True\\parts|stock")
        self.assertPaths(self.every + ["parts/Box_stock.stl"])

    def test_value_goes_into_the_collection_folder(self):
        for text in ("True\\parts\\bumpers|stock", "True\\bumpers|stock"):
            with self.subTest(text=text):
                self.obj_entry().nodegroups.clear(); self.col.nodegroups.clear()
                self.stock("False", text)
                self.assertPaths(self.every + ["parts/bumpers/Box_stock.stl"])

    def test_skipped_settings_are_not_overridden(self):
        self.stock("True\\parts")
        (*_rest, ovrs), = ce.targets.iter_export_objects(self.scene, self.preset)
        lifted, = [combo for combo, _tags, dirs in ce.engine.generate_named_combinations(ovrs) if ce.naming.LIFT in dirs]
        self.assertEqual([inp.input_name for _ovr, inp in lifted], ["Flag"])

    def test_other_branches_stay_as_they_are(self):
        """The value adds its file; the other branches do not override its parameter, as if it was not typed."""
        self.stock("True\\bumpers|stock")
        self.assertPaths(self.every + ["parts/bumpers/Box_stock.stl"])
        (*_rest, ovrs), = ce.targets.iter_export_objects(self.scene, self.preset)
        for combo, _tags, dirs in ce.engine.generate_named_combinations(ovrs):
            self.assertEqual("Flag" in [inp.input_name for _ovr, inp in combo], ce.naming.LIFT in dirs)

    def test_file_already_in_the_folder_stays(self):
        override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", "True\\bumpers|stock")
        self.assertPaths(["parts/bumpers/Box.stl", "parts/bumpers/Box_stock.stl"])

    def test_two_values_in_one_folder_make_one_file(self):
        self.stock("True\\bumpers|stock")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\bumpers|flat")
        self.assertPaths(self.every + ["parts/bumpers/Box_stock_flat.stl"])

    def test_new_folders_go_below_it(self):
        self.stock("False", "True\\parts\\stock\\*")
        self.assertPaths(self.every + ["parts/stock/True/Box.stl"])

    def test_settings_without_folders_still_apply(self):
        override(self.col.nodegroups, "Size", "FLOAT", "3|*", "4|*")
        self.stock("True\\parts")
        self.assertPaths([p.replace("Box", f"Box_{s}") for p in self.every + ["parts/Box.stl"] for s in "34"])

    def test_settings_above_the_folder_still_apply(self):
        override(self.scene.batch_stl_global_nodegroups, "Word", "STRING", "x\\*", "y\\*")
        override(self.preset.nodegroups, "Size", "FLOAT", "3\\*")
        self.stock("True\\bumpers")
        every = [p.replace("parts", f"{w}/parts/3") for p in self.every for w in "xy"]
        self.assertPaths(every + ["x/parts/3/bumpers/Box.stl", "y/parts/3/bumpers/Box.stl"])
        self.obj_entry().nodegroups[0].nodes[0].inputs[0].values[0].expr = "True\\parts"
        self.assertPaths(every + ["x/parts/Box.stl", "y/parts/Box.stl"])

    def test_order_in_the_table_does_not_matter(self):
        for first in (True, False):
            with self.subTest(flag_first=first):
                self.obj_entry().nodegroups.clear()
                nodes = self.obj_entry().nodegroups
                if first: override(nodes, "Flag", "BOOLEAN", "False", "True\\parts|t")
                override(nodes, "Size", "FLOAT", "3\\*", "4\\*")
                if not first: override(nodes, "Flag", "BOOLEAN", "False", "True\\parts|t")
                self.assertPaths(["parts/bumpers/3/Box.stl", "parts/bumpers/4/Box.stl", "parts/Box_t.stl"])

    def test_value_without_a_folder_replaces_the_default(self):
        """Of a parameter whose other values make folders, the plain value is the one that applies."""
        override(self.col.nodegroups, "Size", "FLOAT", "3", "4\\*")
        override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", "True\\parts")
        self.assertPaths(["parts/Box.stl", "parts/bumpers/Box.stl", "parts/bumpers/4/Box.stl"])
        (*_rest, ovrs), = ce.targets.iter_export_objects(self.scene, self.preset)
        combo, = [combo for combo, _tags, dirs in ce.engine.generate_named_combinations(ovrs) if ce.naming.LIFT in dirs]
        self.assertEqual({inp.input_name: ce.engine.get_input_value(inp) for _ovr, inp in combo}, {"Size": 3.0, "Flag": True})

    def test_values_in_the_same_folder_combine(self):
        override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", "False\\parts\\f", "True\\parts\\t")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\parts\\*", "4\\parts\\*")
        self.assertPaths([f"parts/{f}/{s}/Box.stl" for f in "ft" for s in "34"] + ["parts/bumpers/Box.stl"])

    def test_highest_folder_wins(self):
        for level in ("Count", "Flag"):
            self.obj_entry().nodegroups.clear()
            nodes = self.obj_entry().nodegroups
            exprs = {"Count": ("INT", "1\\parts|c"), "Flag": ("BOOLEAN", "True\\bumpers|f")}
            for name in ("Count", "Flag") if level == "Count" else ("Flag", "Count"): override(nodes, name, *exprs[name])
            self.assertPaths(["parts/Box_c.stl", "parts/bumpers/Box_f.stl", "parts/bumpers/Box.stl"])

    def test_block_goes_there_with_its_values(self):
        override(self.col.nodegroups, "Count", "INT", "1\\*", "2\\*")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\*", "4\\*", group_naming="\\parts")
        self.assertPaths(["parts/3/Box.stl", "parts/4/Box.stl", "parts/bumpers/1/Box.stl", "parts/bumpers/2/Box.stl"])

    def test_folder_of_the_block_around_the_value_is_left_out(self):
        override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", "False", "True\\parts|t", group_naming="\\G")
        self.assertPaths(["parts/bumpers/G/Box.stl", "parts/Box_t.stl"])

    def test_merging_into_a_folder_made_there(self):
        self.stock("False", "True\\parts\\stock")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\stock\\*", "4\\stock\\*")
        self.assertPaths(self.every + ["parts/stock/3/Box.stl", "parts/stock/4/Box.stl"])

    def test_object_sub_folder(self):
        self.obj_entry().sub_path = "left"
        self.stock("False", "True\\parts")
        left = [p.replace("Box", "left/Box") for p in self.every]
        self.assertPaths(left + ["parts/Box.stl"])

    def test_objects_with_different_sub_folders(self):
        make_object("Box2", group=self.group)
        ce.targets.sync_collection_objects(self.col)
        self.obj_entry("Box2").sub_path = "x"
        override(self.col.nodegroups, "Flag", "BOOLEAN", "False\\*", "True\\parts")
        self.assertPaths(["parts/bumpers/False/Box.stl", "parts/bumpers/False/x/Box2.stl", "parts/Box.stl", "parts/Box2.stl"])

    def test_name_a_value_makes_keeps_its_meaning(self):
        """Values A and B in the preset folder A: 'A' is the branch of the value."""
        self.preset.preset_prefix, self.col.sub_path = "A", ""
        override(self.preset.nodegroups, "Word", "STRING", "A\\*", "B\\*")
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\A\\*")
        self.assertPaths(["A/3/Box.stl", "A/B/Box.stl"])

    def test_name_after_a_new_folder_is_new(self):
        override(self.obj_entry().nodegroups, "Size", "FLOAT", "3\\x\\parts")
        self.assertPaths(["parts/bumpers/x/parts/Box.stl"])

    def test_setting_in_a_branch_below_its_folder_never_applies(self):
        override(self.col.nodegroups, "Count", "INT", "1\\*", "2\\*")
        override(self.obj_entry().nodegroups, "Flag", "BOOLEAN", "True\\parts", group_naming="\\1")
        self.assertPaths(["parts/bumpers/1/Box.stl", "parts/bumpers/2/Box.stl"])

    def test_suggested_and_highlighted(self):
        self.stock("False", "True\\parts")
        nodegroups = self.obj_entry().nodegroups
        val = nodegroups[0].nodes[0].inputs[0].values[1]
        offers = [text for text, _desc in ce.props.search_value_expr(val, bpy.context, "True\\")]
        for text in ("True\\parts\\", "True\\bumpers\\"): self.assertIn(text, offers)
        _icon, merges, dead, tooltip = ce.ui.predict_table(nodegroups)[0, 0, 0, 1]
        self.assertTrue(merges and not dead)
        self.assertIn("Preset root directory", tooltip)
        self.assertIn(ce.ui.LIFT_NOTE, tooltip)
        self.assertFalse(ce.ui.predict_table(nodegroups)[0, 0, 0, 0][1])


class FastCountTests(unittest.TestCase):
    """Without anchors every combination is a variant: the count is a product and generation skips the pruning walks.
    Forcing the pruning walks on random anchor-free stacks must not drop or change any variant."""

    def random_stack(self, rnd):
        overrides = []
        for level in ("GLOBAL", "PRESET", "COLLECTION", "OBJECT"):
            for o in range(rnd.randint(0, 2)):
                inputs = []
                for i in range(rnd.randint(1, 2)):
                    name = f"{level}{o}{i}"
                    base = types.SimpleNamespace(input_name=name, override_type="INT")
                    for v in rnd.sample(range(1, 5), rnd.randint(1, 3)):
                        # Typed names unique to the input: they are new folders / tokens, never anchors
                        dir_t = rnd.choice((None, "*", "*_mm", f"n{name}/*"))
                        tag_t = rnd.choice((None, "*", f"t{name}_*"))
                        val = types.SimpleNamespace(value_string=str(v), value_menu="", use_sweep=False, use_dir=dir_t is not None,
                                                    dir_tag=dir_t or "", use_tag=tag_t is not None, tag=tag_t or "")
                        inputs.append(ce.engine.MockInput(base, val, is_temp=True))
                sub = rnd.choice(("", "", "blk"))
                overrides.append(ce.engine.MockOverride('MODIFIER', None, "<Modifier Interface>", inputs, level, sub, "", "", "", (level, o)))
        return overrides

    def test_count_and_keep(self):
        """The worker's count: variants kept from enumerating (anchors) up to the limit, nothing without anchors."""
        A = types.SimpleNamespace(input_name="A", override_type="INT")
        def value(v, dir_t):
            return types.SimpleNamespace(value_string=str(v), value_menu="", use_sweep=False, use_dir=True, dir_tag=dir_t, use_tag=False, tag="")
        upstream = ce.engine.MockOverride('MODIFIER', None, "", [ce.engine.MockInput(A, value(v, "*"), True) for v in (1, 2, 3)], "GLOBAL", group_uid=1)
        B = types.SimpleNamespace(input_name="B", override_type="INT")
        anchored = ce.engine.MockOverride('MODIFIER', None, "", [ce.engine.MockInput(B, value(v, "2/*"), True) for v in (7, 8)], "PRESET", group_uid=2)
        free = ce.engine.MockOverride('MODIFIER', None, "", [ce.engine.MockInput(B, value(v, "*"), True) for v in (7, 8)], "PRESET", group_uid=2)

        stack = [upstream, anchored]  # B's values only apply in the 2 branch: 1, 2/7, 2/8, 3
        variants = list(ce.engine.generate_named_combinations(stack))
        self.assertEqual(len(variants), 4)
        count, kept = ce.engine.count_and_keep_combinations(stack, 4)
        self.assertEqual(count, 4)
        self.assertEqual([(t, d) for _c, t, d in kept], [(t, d) for _c, t, d in variants])
        self.assertEqual(ce.engine.count_and_keep_combinations(stack, 3), (4, None))
        self.assertEqual(ce.engine.count_and_keep_combinations([upstream, free], 100), (6, None))

    def test_product_count_matches_pruned_generation(self):
        rnd, checked = random.Random(1234), 0
        for trial in range(40):
            stack = self.random_stack(rnd)
            known = ce.engine._known_branch_dirs(stack)
            if ce.engine._has_branch_anchors(stack, known): continue
            checked += 1
            fast = [(t, d) for _c, t, d in ce.engine.generate_named_combinations(stack)]
            with mock.patch.object(ce.engine, "_has_branch_anchors", lambda *_a: True):
                pruned = [(t, d) for _c, t, d in ce.engine.generate_named_combinations(stack)]
            with self.subTest(trial=trial):
                self.assertEqual(ce.engine.count_override_combinations(stack), len(fast))
                self.assertEqual(fast, pruned)
        self.assertGreater(checked, 30)
