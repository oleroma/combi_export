"""The vectorized binary STL writer: file layout, world transforms, normals and winding, instances, skips."""
import math
import os

import numpy as np

import bpy
import combi_export as ce
from helpers import BlenderTestCase, add_support_marks, cube_mesh, get_collection, make_instancing_group, make_object, read_stl


class STLWriterTests(BlenderTestCase):
    def write(self, ob, name="out.stl"):
        path = os.path.join(self.tmp, name)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        arrays = ce.stl.collect_instance_arrays(depsgraph, [ob])
        return path, ce.stl.export_object_stl(path, ob, depsgraph, arrays.get(ob.name_full, ()))

    def assertNormalsMatchGeometry(self, recs, center):
        """Each stored normal is the unit normal of its triangle as wound, and points away from `center`."""
        cross = np.cross(recs["v1"] - recs["v0"], recs["v2"] - recs["v0"])
        cross /= np.linalg.norm(cross, axis=1, keepdims=True)
        np.testing.assert_allclose(np.linalg.norm(recs["normals"], axis=1), 1.0, atol=1e-5)
        np.testing.assert_allclose(np.einsum("ij,ij->i", cross, recs["normals"]), 1.0, atol=1e-4)
        centroids = (recs["v0"] + recs["v1"] + recs["v2"]) / 3
        self.assertTrue(np.all(np.einsum("ij,ij->i", centroids - center, recs["normals"]) > 0), "a normal points inward")

    def test_file_layout(self):
        path, result = self.write(make_object("Cube", mesh=cube_mesh()))
        self.assertEqual(result, path)
        header, recs = read_stl(path)
        self.assertEqual(header, ce.stl.STL_HEADER)
        self.assertEqual(len(header), 80)
        self.assertFalse(header.startswith(b"solid"), "readers would take the file for ASCII STL")
        self.assertEqual(len(recs), 12)
        self.assertTrue(np.all(recs["attr"] == 0))

    def test_world_transforms(self):
        cases = {
            "moved": dict(location=(1, 2, 3)),
            "rotated, non-uniform scale": dict(location=(0, 0, 1), rotation_euler=(0.3, 0.7, 1.1), scale=(1, 2, 5)),
            "mirrored": dict(scale=(-1, 1, 1)),
            "mirrored twice": dict(scale=(-1, -2, 1), rotation_euler=(0, 0, math.pi / 3)),
        }
        for label, transform in cases.items():
            with self.subTest(label):
                ob = make_object(label, mesh=cube_mesh(label))
                for attr, value in transform.items(): setattr(ob, attr, value)
                bpy.context.view_layer.update()
                path, _ = self.write(ob, f"{label}.stl")
                _header, recs = read_stl(path)
                world = np.array([tuple(ob.matrix_world @ v.co) for v in ob.data.vertices], dtype=np.float32)
                written = np.concatenate([recs["v0"], recs["v1"], recs["v2"]])
                np.testing.assert_allclose(np.sort(np.unique(written.round(4), axis=0), axis=0), np.sort(world.round(4), axis=0), atol=1e-4)
                self.assertNormalsMatchGeometry(recs, np.array(ob.matrix_world.translation, dtype=np.float32))

    def test_support_marks_are_saved_in_the_triangles(self):
        ob = make_object("Cube", mesh=cube_mesh())
        ob.scale = (-1, 1, 1)  # mirrored: the corners are written in another order, the triangles are not
        plain, _ = self.write(ob, "plain.stl")
        marks = ob.data.attributes.new("orca_support", 'INT', 'FACE')
        header, recs = read_stl(self.write(ob, "none.stl")[0])
        self.assertEqual((len(header), header), (80, ce.stl.MARKED_STL_HEADER), "no mark set, but saved")
        self.assertFalse(recs["attr"].any())
        for face, value in ((0, 1), (1, 2), (2, 7)): marks.data[face].value = value
        recs = read_stl(self.write(ob, "marked.stl")[0])[1]
        ob.data.calc_loop_triangles()
        self.assertEqual(recs["attr"].tolist(), [{0: 1, 1: 2}.get(t.polygon_index, 0) for t in ob.data.loop_triangles])
        before = read_stl(plain)[1]
        for field in ("normals", "v0", "v1", "v2"): np.testing.assert_array_equal(recs[field], before[field])

    def test_unusable_support_attribute_is_not_saved(self):
        ob = make_object("Cube", mesh=cube_mesh())
        ob.data.attributes.new("orca_support", 'INT', 'POINT').data[0].value = 1
        header, recs = read_stl(self.write(ob)[0])
        self.assertEqual(header, ce.stl.STL_HEADER)
        self.assertFalse(recs["attr"].any())

    def test_every_number_type_of_support_marks_is_saved(self):
        for data_type, values, expected in (("INT", (1, 2, 3, -1), [1, 2, 0, 0]), ("INT8", (1, 2, 3, -1), [1, 2, 0, 0]),
                                            ("BOOLEAN", (True, False, True, False), [1, 0, 1, 0]),
                                            ("FLOAT", (1.0, 2.0, 65537.0, math.nan), [1, 2, 0, 0])):
            with self.subTest(data_type):
                ob = make_object(data_type, mesh=cube_mesh())
                marks = ob.data.attributes.new("orca_support", data_type, 'FACE')
                for face, value in enumerate(values): marks.data[face].value = value
                header, recs = read_stl(self.write(ob, f"{data_type}.stl")[0])
                self.assertEqual(header, ce.stl.MARKED_STL_HEADER)
                self.assertEqual(recs["attr"].tolist(), [v for v in expected + [0, 0] for _ in range(2)])

    def test_support_marks_of_instances_are_saved(self):
        """Also when all of them are 0: the header still says that the marks are in the file."""
        group = make_instancing_group(count=3)
        store = add_support_marks(group, "Instance", 2)
        ob = make_object("Inst", group=group)
        for value in (2, 0):
            with self.subTest(value):
                store.inputs["Value"].default_value = value
                header, recs = read_stl(self.write(ob, f"{value}.stl")[0])
                self.assertEqual(header, ce.stl.MARKED_STL_HEADER)
                self.assertEqual(recs["attr"].tolist(), [value] * 3 * 12)

    def test_empty_mesh_writes_nothing(self):
        ob = make_object("Empty", mesh=bpy.data.meshes.new("empty"))
        path = os.path.join(self.tmp, "sub", "empty.stl")
        depsgraph = bpy.context.evaluated_depsgraph_get()
        self.assertTrue(ce.stl.export_object_stl(path, ob, depsgraph).startswith("SKIPPED (no geometry)"))
        self.assertFalse(os.path.exists(os.path.dirname(path)), "the folder is created without a file")

    def test_unwritable_path_is_reported(self):
        ob = make_object("Cube", mesh=cube_mesh())
        target = os.path.join(self.tmp, "taken.stl")
        os.makedirs(target)  # a folder where the file should go
        depsgraph = bpy.context.evaluated_depsgraph_get()
        self.assertTrue(ce.stl.export_object_stl(target, ob, depsgraph).startswith("FAILED"))

    def test_object_disabled_in_viewports_is_not_written(self):
        ob = make_object("Cube", mesh=cube_mesh())
        ob.hide_viewport = True
        bpy.context.view_layer.update()
        path = os.path.join(self.tmp, "cube.stl")
        result = ce.stl.export_object_stl(path, ob, bpy.context.evaluated_depsgraph_get())
        self.assertTrue(result.startswith("SKIPPED (not evaluated"), result)
        self.assertFalse(os.path.exists(path))

    def test_unrealized_instances_are_included(self):
        ob = make_object("Inst", group=make_instancing_group(count=10))
        path, _ = self.write(ob)
        self.assertEqual(len(read_stl(path)[1]), 10 * 12)

    def test_objects_that_are_no_mesh_are_written_once(self):
        """Blender lists the mesh of a text, curve or metaball among its instances too."""
        def curve():
            data = bpy.data.curves.new("C", "CURVE")
            data.dimensions, data.bevel_depth = '3D', 0.1
            data.splines.new('POLY').points.add(1)
            data.splines[0].points[1].co = (1, 0, 0, 1)
            return data
        def text():
            data = bpy.data.curves.new("T", "FONT")
            data.body, data.extrude = "Ab", 0.1
            return data
        def ball():
            data = bpy.data.metaballs.new("M")
            data.elements.new()
            return data
        group = bpy.data.node_groups.new("Pass", "GeometryNodeTree")
        for in_out in ("INPUT", "OUTPUT"): group.interface.new_socket("Geometry", in_out=in_out, socket_type="NodeSocketGeometry")
        group.links.new(group.nodes.new("NodeGroupInput").outputs[0], group.nodes.new("NodeGroupOutput").inputs[0])
        for name, make, nodes in (("curve", curve, None), ("text", text, None), ("text with nodes", text, group), ("ball", ball, None)):
            with self.subTest(name):
                ob = bpy.data.objects.new(name, make())
                get_collection("Parts").objects.link(ob)
                if nodes: ob.modifiers.new("GN", "NODES").node_group = nodes
                bpy.context.view_layer.update()
                path, result = self.write(ob, f"{name}.stl")
                self.assertEqual(result, path)
                mesh = ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
                mesh.calc_loop_triangles()
                self.assertGreater(len(mesh.loop_triangles), 0)
                self.assertEqual(len(read_stl(path)[1]), len(mesh.loop_triangles))

    def test_instances_of_an_eye_hidden_object_are_included(self):
        ob = make_object("Inst", group=make_instancing_group(count=10))
        ob.hide_set(True)
        path, result = self.write(ob)
        self.assertEqual(result, path)
        self.assertEqual(len(read_stl(path)[1]), 10 * 12)
        self.assertTrue(ob.hide_get(), "the object is hidden again")

    def test_instances_in_an_eye_hidden_collection_are_included(self):
        group = make_instancing_group(count=10)
        inner = get_collection("Inner", parent=get_collection("Outer"))
        alone = make_object("Alone", collection="Outer", group=group)
        nested = make_object("Nested", collection=inner.name, group=group)
        also_eye_hidden = make_object("AlsoEyeHidden", collection=inner.name, group=group)
        also_eye_hidden.hide_set(True)
        bpy.context.view_layer.layer_collection.children["Outer"].hide_viewport = True
        for ob in (alone, nested, also_eye_hidden):
            with self.subTest(ob.name):
                path, result = self.write(ob, f"{ob.name}.stl")
                self.assertEqual(result, path)
                self.assertEqual(len(read_stl(path)[1]), 10 * 12)
        self.assertTrue(bpy.context.view_layer.layer_collection.children["Outer"].hide_viewport)
        self.assertEqual([ob.hide_get() for ob in (alone, nested, also_eye_hidden)], [False, False, True])

    def test_eye_is_restored_when_collecting_fails(self):
        ob = make_object("Inst", group=make_instancing_group(count=2))
        ob.hide_set(True)
        def broken(*_args): raise ValueError("broken")
        original, ce.stl.mesh_to_stl_array = ce.stl.mesh_to_stl_array, broken
        try:
            with self.assertRaises(ValueError):
                ce.stl.collect_instance_arrays(bpy.context.evaluated_depsgraph_get(), [ob])
        finally:
            ce.stl.mesh_to_stl_array = original
        self.assertTrue(ob.hide_get())

    def test_text_object(self):
        txt = bpy.data.objects.new("Text", bpy.data.curves.new("Text", 'FONT'))
        bpy.context.scene.collection.objects.link(txt)
        path, _ = self.write(txt)
        self.assertGreater(len(read_stl(path)[1]), 0)
