"""Shared grids (grid_graph.py, grid_share.py): the files must be the same bytes as without sharing, and a grid that
several variants use must be stored once."""
import contextlib
import io
import os
from unittest import mock

import bpy
import combi_export as ce
from helpers import BlenderTestCase, make_object, make_preset, override, write_job, written_files

VOXEL = 0.1

def not_shared(): return mock.patch.object(ce.grid_share.GridSharing, "_makes_grids", lambda _graph: False)


def make_grid_group(name="GN"):
    """Cube (Size) > nested group "Voxels" (Mesh to SDF Grid > SDF Grid Offset by Wall) > Grid to Mesh > moved by Shift."""
    inner = bpy.data.node_groups.new("Voxels", "GeometryNodeTree")
    inner.interface.new_socket("Mesh", in_out='INPUT', socket_type="NodeSocketGeometry")
    inner.interface.new_socket("Wall", in_out='INPUT', socket_type="NodeSocketFloat")
    inner.interface.new_socket("Grid", in_out='OUTPUT', socket_type="NodeSocketFloat")
    gi, go = inner.nodes.new("NodeGroupInput"), inner.nodes.new("NodeGroupOutput")
    sdf, offset = inner.nodes.new("GeometryNodeMeshToSDFGrid"), inner.nodes.new("GeometryNodeSDFGridOffset")
    sdf.name, offset.name = "SDF", "Offset"
    sdf.inputs["Voxel Size"].default_value = VOXEL
    inner.links.new(gi.outputs["Mesh"], sdf.inputs["Mesh"])
    inner.links.new(sdf.outputs[0], offset.inputs["Grid"])
    inner.links.new(gi.outputs["Wall"], offset.inputs["Distance"])
    inner.links.new(offset.outputs[0], go.inputs["Grid"])

    group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    group.is_modifier = True
    itf = group.interface
    itf.new_socket("Geometry", in_out='INPUT', socket_type="NodeSocketGeometry")
    itf.new_socket("Geometry", in_out='OUTPUT', socket_type="NodeSocketGeometry")
    for socket, value in (("Size", 1.0), ("Wall", 0.1), ("Shift", 0.0)):
        itf.new_socket(socket, in_out='INPUT', socket_type="NodeSocketFloat").default_value = value
    gi, go = group.nodes.new("NodeGroupInput"), group.nodes.new("NodeGroupOutput")
    cube, voxels = group.nodes.new("GeometryNodeMeshCube"), group.nodes.new("GeometryNodeGroup")
    voxels.node_tree = inner
    mesh, vector, move = (group.nodes.new(n) for n in ("GeometryNodeGridToMesh", "ShaderNodeCombineXYZ", "GeometryNodeTransform"))
    links = group.links
    links.new(gi.outputs["Size"], cube.inputs["Size"])
    links.new(cube.outputs["Mesh"], voxels.inputs["Mesh"])
    links.new(gi.outputs["Wall"], voxels.inputs["Wall"])
    links.new(voxels.outputs["Grid"], mesh.inputs["Grid"])
    links.new(gi.outputs["Shift"], vector.inputs["X"])
    links.new(vector.outputs[0], move.inputs["Translation"])
    links.new(mesh.outputs["Mesh"], move.inputs["Geometry"])
    links.new(move.outputs["Geometry"], go.inputs["Geometry"])
    return group


class SharedGridTests(BlenderTestCase):
    def export(self, preset, name, *patches):
        """Export `preset` in this process. Returns ({file: bytes}, grids stored, worker output)."""
        job, root = os.path.join(self.tmp, "job.json"), os.path.join(self.tmp, name)
        write_job(job, preset, root)
        stored = []
        save = ce.grid_share.GridSharing._save
        def counted(sharing, obj, keys):
            stored.extend(keys)
            return save(sharing, obj, keys)
        out = io.StringIO()
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
            for patch in (mock.patch.object(ce.grid_share.GridSharing, "_save", counted), *patches): stack.enter_context(patch)
            with self.assertRaises(SystemExit) as end: ce.headless.run_headless_export(job)
        self.assertEqual(end.exception.code, 0, out.getvalue())
        files = {}
        for path in written_files(root):
            with open(os.path.join(root, path), "rb") as f: files[path] = f.read()
        return files, len(stored), out.getvalue()

    def check(self, preset, stored, files):
        """Sharing stores `stored` grids and writes the same bytes as an export without it."""
        plain, none, _out = self.export(preset, "plain", not_shared())
        self.assertEqual(none, 0)
        shared, count, out = self.export(preset, "shared")
        self.assertNotIn("on its own", out)
        self.assertEqual(count, stored)
        self.assertEqual(len(plain), files)
        self.assertEqual(list(shared), list(plain))
        for path in plain: self.assertTrue(shared[path] == plain[path], path)
        return plain

    def test_a_grid_is_stored_once_for_the_variants_that_use_it(self):
        make_object("Box", group=make_grid_group())
        preset = make_preset()
        override(preset.nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        override(preset.nodegroups, "Shift", "FLOAT", "0\\*", "5\\*", "9\\*")
        plain = self.check(preset, stored=2, files=6)
        self.assertEqual(len(set(plain.values())), 6)

    def test_a_grid_made_from_a_shared_grid(self):
        """The walls differ, the grid below them does not."""
        make_object("Box", group=make_grid_group())
        preset = make_preset()
        override(preset.nodegroups, "Wall", "FLOAT", "0.1\\*", "0.2\\*", "0.3\\*")
        plain = self.check(preset, stored=1, files=3)
        self.assertEqual(len(set(plain.values())), 3)

    def test_nothing_is_stored_when_no_grid_repeats(self):
        make_object("Box", group=make_grid_group())
        preset = make_preset()
        override(preset.nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        self.check(preset, stored=0, files=2)

    def test_an_override_inside_the_nested_group(self):
        """A value the variants write on the node itself, in place of its link."""
        make_object("Box", group=make_grid_group())
        preset = make_preset()
        node = f"Offset [{bpy.data.node_groups['Voxels'].nodes['Offset'].type}]"
        override(preset.nodegroups, "Distance", "FLOAT", "0.1\\*", "0.3\\*", group="Voxels", node=node)
        override(preset.nodegroups, "Shift", "FLOAT", "0\\*", "5\\*")
        plain, _none, _out = self.export(preset, "plain", not_shared())
        shared, _count, out = self.export(preset, "shared")
        self.assertEqual(len(set(plain.values())), 4)
        self.assertEqual(shared, plain, out)

    def test_two_objects_with_one_group(self):
        group = make_grid_group()
        for name, size in (("Small", 1.0), ("Large", 2.0)):
            modifier = make_object(name, group=group).modifiers[0]
            ce.nodes.set_modifier_input(modifier, ce.nodes.get_modifier_socket_identifier(group, "Size"), size)
        preset = make_preset()
        override(preset.nodegroups, "Distance", "FLOAT", "0.1\\*", "0.3\\*", group="Voxels", node="Offset [" + bpy.data.node_groups["Voxels"].nodes["Offset"].type + "]")
        plain = self.check(preset, stored=2, files=4)
        self.assertEqual(len(set(plain.values())), 4)

    def test_a_later_batch_uses_the_grids_of_the_first(self):
        group = make_grid_group()
        make_object("A", group=group)
        make_object("B", group=group)
        preset = make_preset()
        for entry, shifts in zip(preset.collections[0].objects, (("0\\*", "5\\*"), ("1\\*", "6\\*"))):
            override(entry.nodegroups, "Shift", "FLOAT", *shifts)
        self.check(preset, stored=1, files=4)

    def test_a_driver_keeps_a_grid_from_being_shared(self):
        make_object("Box", group=make_grid_group())
        offset = bpy.data.node_groups["Voxels"].nodes["SDF"]
        driver = offset.inputs["Voxel Size"].driver_add("default_value").driver
        driver.expression = str(VOXEL)
        preset = make_preset()
        override(preset.nodegroups, "Shift", "FLOAT", "0\\*", "5\\*")
        shared, count, _out = self.export(preset, "shared")
        self.assertEqual(count, 0)
        self.assertEqual(len(shared), 2)

    def test_a_problem_only_ends_the_sharing(self):
        make_object("Box", group=make_grid_group())
        preset = make_preset()
        override(preset.nodegroups, "Shift", "FLOAT", "0\\*", "5\\*", "9\\*")
        plain, _none, _out = self.export(preset, "plain", not_shared())
        for method in ("_compare", "_store", "_show"):
            with self.subTest(method=method):
                shared, _count, out = self.export(preset, method, mock.patch.object(ce.grid_share.GridSharing, method, side_effect=RuntimeError("test")))
                self.assertIn("on its own (RuntimeError: test)", out)
                self.assertEqual(shared, plain)

    def test_an_object_that_reads_the_exported_one(self):
        """The reader would see the probes in place of the object, so nothing is shared."""
        box = make_object("Box", group=make_grid_group())
        reader = bpy.data.node_groups.new("Reader", "GeometryNodeTree")
        reader.is_modifier = True
        reader.interface.new_socket("Geometry", in_out='OUTPUT', socket_type="NodeSocketGeometry")
        info, end = reader.nodes.new("GeometryNodeObjectInfo"), reader.nodes.new("NodeGroupOutput")
        info.inputs["Object"].default_value = box
        reader.links.new(info.outputs["Geometry"], end.inputs[0])
        make_object("Copy", group=reader)
        preset = make_preset()
        override(preset.nodegroups, "Shift", "FLOAT", "0\\*", "5\\*")
        plain, _none, _out = self.export(preset, "plain", not_shared())
        shared, count, _out = self.export(preset, "shared")
        self.assertEqual(count, 0)
        self.assertEqual(shared, plain)
