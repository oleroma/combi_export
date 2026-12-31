"""Computes a volume grid that several variants use only once (ARCHITECTURE.md, Shared Grids). Voxel remeshing (Mesh to
SDF Grid, SDF Grid Offset, ...) is by far the slowest part of the Geometry Nodes setups that use it, and most variants
only change what is built around the same grids.

Works in the worker's copy of the file: it adds sockets and nodes to the node groups. For each variant the export asks
prepare(): it compares the fingerprints of the grids (grid_graph.py) of the coming variants, stores each grid that is
needed more than once as a .vdb file (which keeps every value as it is) and makes the tree read it from there."""
import hashlib
import os

import bpy
import numpy as np

from .grid_graph import GRID_TYPES, VALUE_TYPES, NodeGraph, Unknown, VariantReader

# How many variants are compared ahead at a time: the first file waits for this
LOOK_AHEAD = 64
# Evaluations it may take to read a variant: each one gets past one more level of switches
MAX_ROUNDS = 12
# Points a value is evaluated on: one that differs between them is a field
VALUE_POINTS = 4

SOCKET_SHAPES = {'FLOAT': ("value", 1, np.float32), 'INT': ("value", 1, np.int32), 'BOOLEAN': ("value", 1, bool),
                 'FLOAT_VECTOR': ("vector", 3, np.float32), 'FLOAT_COLOR': ("color", 4, np.float32),
                 'QUATERNION': ("value", 4, np.float32), 'FLOAT4X4': ("value", 16, np.float32),
                 'INT8': ("value", 1, np.int32), 'FLOAT2': ("vector", 2, np.float32), 'BYTE_COLOR': ("color", 4, np.float32),
                 'INT32_2D': ("value", 2, np.int32), 'INT16_2D': ("value", 2, np.int32)}


def attribute_values(attribute):
    """The values of an attribute as an array with one row per element."""
    field, size, dtype = SOCKET_SHAPES[attribute.data_type]
    values = np.empty(len(attribute.data) * size, dtype=dtype)
    attribute.data.foreach_get(field, values)
    return values.reshape(-1, size)

def replace_link(tree, target, source, new):
    """Link `new` to an input in place of `source`. An input that takes several links keeps their order."""
    links = sorted(target.links, key=lambda ln: ln.multi_input_sort_id)
    sources = [ln.from_socket for ln in links]
    at = sources.index(source)
    if len(sources) > 1:
        muted = [ln.is_muted for ln in links]
        for link in links: tree.links.remove(link)
        sources[at] = new
        for socket, mute in zip(sources, muted): tree.links.new(socket, target).is_muted = mute
        if [ln.from_socket for ln in sorted(target.links, key=lambda ln: ln.multi_input_sort_id)] != sources: raise Unknown("the order of the links changed")
    else:
        if target.is_multi_input: tree.links.remove(links[0])
        tree.links.new(new, target)

def geometry_content(geometry):
    """A digest of a geometry that is one mesh, or None for anything else (instances, curves, volumes)."""
    if geometry.instances_pointcloud() is not None or any(getattr(geometry, part, None) is not None for part in ("curves", "pointcloud", "volume", "grease_pencil")): return None
    mesh = geometry.mesh
    digest = hashlib.sha1()
    if mesh is None: return digest.hexdigest()
    digest.update(repr((len(mesh.vertices), len(mesh.edges), len(mesh.polygons), len(mesh.loops))).encode())
    corners = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", corners)
    starts = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    digest.update(corners.tobytes()); digest.update(starts.tobytes())
    for attribute in sorted(mesh.attributes, key=lambda a: a.name):
        if attribute.data_type not in SOCKET_SHAPES: return None
        digest.update(repr((attribute.name, attribute.data_type, attribute.domain)).encode())
        digest.update(attribute_values(attribute).tobytes())
    return digest.hexdigest()


class TreeEditor:
    """Adds sockets and nodes to the node groups of one modifier: outputs that carry a socket from inside nested groups
    up to the modifier's tree, and inputs that carry a stored grid down to where it is read."""

    def __init__(self, graph, added):
        """`added`: the sockets and nodes in the groups, shared by the editors of all modifiers (they have groups in common)."""
        self.graph = graph
        self.root = bpy.data.node_groups[graph.root]
        self.output = next(n for n in self.root.nodes if n.bl_idname == "NodeGroupOutput" and n.is_active_output)
        self.target = next(s for s in self.output.inputs if s.type == 'GEOMETRY')
        self.original = self.target.links[0].from_socket
        self.scratch = []  # nodes of the current evaluation
        self._raised, self._lowered, self._places = added
        self._controls = {}

    def show(self, socket):
        """Make `socket` of the modifier's tree its result."""
        if socket is None:
            for link in list(self.target.links): self.root.links.remove(link)
        else: self.root.links.new(socket, self.target)

    def restore(self):
        self.clear()
        self.show(self.original)
        for key in self._controls: self.use(key, None, "")

    def clear(self):
        for node in self.scratch: self.root.nodes.remove(node)
        self.scratch.clear()

    def new(self, idname, **settings):
        node = self.root.nodes.new(idname)
        self.scratch.append(node)
        for name, value in settings.items(): setattr(node, name, value)
        return node

    # --- Up: values, geometry and grids out of the groups -----------------------------------------------------------

    def raise_socket(self, path, node_name, out):
        """The socket of the modifier's tree that carries an output of a node inside `path`."""
        tree = bpy.data.node_groups[self.graph.tree_of(path)]
        socket = next(s for s in tree.nodes[node_name].outputs if s.identifier == out)
        for tree_name, group_node in reversed(path):
            key = tree.name, socket.node.name, socket.identifier
            identifier = self._raised.get(key)
            if identifier is None:
                kind = "NodeSocketGeometry" if socket.type == 'GEOMETRY' else VALUE_TYPES[socket.type][0]
                identifier = self._raised[key] = tree.interface.new_socket("combi export", in_out='OUTPUT', socket_type=kind).identifier
                end = tree.nodes[self.graph.outputs[tree.name].name]
                tree.links.new(socket, next(s for s in end.inputs if s.identifier == identifier))
            tree = bpy.data.node_groups[tree_name]
            socket = next(s for s in tree.nodes[group_node].outputs if s.identifier == identifier)
        return socket

    # --- Down: stored grids into the groups ---------------------------------------------------------------------------

    def use(self, place, volume, name):
        """Read the grid at `place` (see Cut) from `volume`, or compute it again (None)."""
        controls = self._controls.get(place)
        if controls is None:
            if volume is None: return
            controls = self._controls[place] = self._add_switch(*place)
        info, grid, switch = controls
        if volume is not None:
            if info.inputs["Object"].default_value != volume: info.inputs["Object"].default_value = volume
            if grid.inputs["Name"].default_value != name: grid.inputs["Name"].default_value = name
        if switch.boolean != (volume is not None): switch.boolean = volume is not None

    def reset(self, keep):
        """Compute the grids again at every place that is not in `keep`."""
        for place in self._controls:
            if place not in keep: self.use(place, None, "")

    def _add_switch(self, path, *link):
        node_name, identifier, from_node, from_out = link
        tree = bpy.data.node_groups[self.graph.tree_of(path)]
        kind = self.graph.node(tree.name, node_name).input(identifier).type
        root, links = self.root, self.root.links
        info, grid, flag = (root.nodes.new(n) for n in ("GeometryNodeObjectInfo", "GeometryNodeGetNamedGrid", "FunctionNodeInputBool"))
        grid.data_type = 'FLOAT' if kind == 'VALUE' else kind
        links.new(info.outputs["Geometry"], grid.inputs[0])
        found = next(s for s in grid.outputs if s.enabled and s.type == kind)
        sockets = flag.outputs[0], found
        for depth, (tree_name, group_node) in enumerate(path):
            # Down one group: the same place is told apart by the rest of its path
            sockets = self._lower(tree_name, group_node, (path[depth + 1:], *link), sockets, kind)
        key = tree.name, *link
        if key not in self._places:
            target = next(s for s in tree.nodes[node_name].inputs if s.identifier == identifier)
            source = next(s for s in tree.nodes[from_node].outputs if s.identifier == from_out)
            switch = tree.nodes.new("GeometryNodeSwitch")
            switch.input_type = 'FLOAT' if kind == 'VALUE' else kind
            tree.links.new(source, switch.inputs["False"])
            tree.links.new(sockets[0], switch.inputs["Switch"])
            tree.links.new(sockets[1], switch.inputs["True"])
            replace_link(tree, target, source, switch.outputs[0])
            self._places[key] = switch
        return info, grid, flag

    def _lower(self, tree_name, group_node, key, sockets, kind):
        """Link the two sockets of `tree_name` to its node `group_node`; the sockets that carry them inside its group."""
        node = bpy.data.node_groups[tree_name].nodes[group_node]
        tree = node.node_tree
        if (tree.name, key) not in self._lowered:
            items = [tree.interface.new_socket("combi export", in_out='INPUT', socket_type=t).identifier
                     for t in ("NodeSocketBool", VALUE_TYPES[kind][0])]
            self._lowered[tree.name, key] = items, tree.nodes.new("NodeGroupInput").name
        items, inside = self._lowered[tree.name, key]
        for identifier, socket in zip(items, sockets):
            bpy.data.node_groups[tree_name].links.new(socket, next(s for s in node.inputs if s.identifier == identifier))
        return [next(s for s in tree.nodes[inside].outputs if s.identifier == identifier) for identifier in items]


class SharedObject:
    """One object of the batch, with the modifier whose grids are shared."""

    def __init__(self, obj, modifier, graph, editor):
        self.obj, self.modifier, self.graph, self.editor = obj, modifier, graph, editor
        self.shown = None  # the probes the tree evaluates now, as a list
        self.known = {}  # what the last variant probed: the next one most likely needs the same
        self.start = self.graph.sources(self.graph.outputs[self.graph.root], self.graph.outputs[self.graph.root].input(self.editor.target.identifier))[0]
        self.below = [m for m in obj.modifiers[obj.modifiers.find(modifier.name) + 1:] if m.show_viewport]

    def read(self, probes):
        """(cuts of the variant, what is missing to know them)."""
        reader = VariantReader(self.graph, probes)
        cuts = reader.cuts((), *self.start)
        return cuts, reader.missing

    def show_probes(self, wanted):
        """Make the object evaluate the wanted sockets: a joined geometry with one instance per geometry, and one for all
        values as attributes of a few points."""
        editor = self.editor
        if editor.scratch and self.shown == list(wanted.items()): return  # the same as for the variant before
        editor.clear()
        links = editor.root.links
        join = editor.new("GeometryNodeJoinGeometry")
        points = editor.new("GeometryNodePoints")
        points.inputs["Count"].default_value = VALUE_POINTS
        spread = editor.new("FunctionNodeRandomValue", data_type='FLOAT_VECTOR')
        links.new(spread.outputs[0], points.inputs["Position"])
        values, self.shown = points.outputs[0], list(wanted.items())
        def add(geometry, name):
            label = editor.new("GeometryNodeSetGeometryName")
            label.inputs["Name"].default_value = name
            links.new(geometry, label.inputs["Geometry"])
            instance = editor.new("GeometryNodeGeometryToInstance")
            links.new(label.outputs[0], instance.inputs[0])
            links.new(instance.outputs[0], join.inputs[0])
        for idx, ((path, _tree, node, out), kind) in enumerate(self.shown):
            socket = editor.raise_socket(path, node, out)
            if kind == 'GEOMETRY':
                add(socket, str(idx))
                continue
            store = editor.new("GeometryNodeStoreNamedAttribute", data_type=VALUE_TYPES[kind][1], domain='POINT')
            store.inputs["Name"].default_value = f"probe {idx}"
            links.new(values, store.inputs["Geometry"])
            links.new(socket, next(s for s in store.inputs if s.enabled and s.name == "Value"))
            values = store.outputs[0]
        add(values, "values")
        editor.show(join.outputs[0])

    def read_probes(self, depsgraph):
        """{probe: content} of what show_probes asked for; None for content that cannot be told apart."""
        geometry = self.obj.evaluated_get(depsgraph).evaluated_geometry()
        parts = {part.name: part for part in geometry.instance_references() if isinstance(part, bpy.types.GeometrySet)}
        attributes = parts["values"].pointcloud.attributes
        result = {}
        for idx, (key, kind) in enumerate(self.shown):
            if kind == 'GEOMETRY':
                part = parts.get(str(idx))
                result[key] = geometry_content(part) if part is not None else "empty"
                continue
            rows = attribute_values(attributes[f"probe {idx}"])
            result[key] = tuple(rows[0].tolist()) if (rows == rows[0]).all() else None
        return result

    def show_grids(self, cuts):
        """Make the object evaluate the grids of `cuts`, as a volume with one grid each."""
        self.editor.clear()
        self.shown = None
        volume = None
        for cut in cuts:
            path, node, out = cut.source
            store = self.editor.new("GeometryNodeStoreNamedGrid", data_type=GRID_TYPES[cut.type])
            store.inputs["Name"].default_value = cut.key
            if volume: self.editor.root.links.new(volume, store.inputs["Volume"])
            self.editor.root.links.new(self.editor.raise_socket(path, node, out), next(s for s in store.inputs if s.enabled and s.name == "Grid"))
            volume = store.outputs[0]
        self.editor.show(volume)

    def idle(self): self.editor.clear(); self.editor.show(None)

    def show_result(self): self.editor.clear(); self.editor.show(self.editor.original)


def users_in(depsgraph, objects):
    """Whether something evaluated reads one of `objects` or a collection they are in. Such a reader would see the probes
    instead of the object."""
    evaluated = {i.original for i in depsgraph.ids}
    todo, seen = list(objects), set()
    while todo:
        user_map = bpy.data.user_map(subset=todo)
        todo = []
        for data, users in user_map.items():
            for user in users:
                if user in seen: continue
                seen.add(user)
                if user.id_type == 'COLLECTION': todo.append(user)
                elif user.id_type != 'SCENE' and user in evaluated: return True
    return False


class GridSharing:
    """Shares the grids of the variants of one export job. begin() and end() enclose a batch, prepare() makes the next
    variant ready to evaluate. Any problem ends the sharing of the batch, and the export goes on without it."""

    def __init__(self, folder, view_layer):
        self.folder, self.view_layer = folder, view_layer
        self.known, self.editors, self.added = {}, {}, ({}, {}, {})  # of all batches: they have node groups in common
        self.volumes = {}  # {fingerprint: object with the stored grid}
        self.objects, self.plans, self.trees, self.set_variant = [], [], [], None

    def begin(self, objects, overridden, set_variant):
        """Start a batch. `overridden`: headless.override_targets keys of the sockets the variants change.
        `set_variant(variant)` writes the values of a variant into the scene."""
        self.objects, self.plans, self.set_variant, self.checked, self.trees = [], [], set_variant, False, []
        try:
            groups, sockets = {key[1] for key in overridden}, {key[1:] for key in overridden if key[0] == 'NODE'}
            used = [(obj, mod) for obj in objects for mod in obj.modifiers if mod.type == 'NODES' and mod.node_group and mod.show_viewport]
            for obj, modifier in used:
                if any(shared.obj == obj for shared in self.objects): continue  # one modifier per object
                tree = modifier.node_group
                graph = NodeGraph(tree, sockets, self.known)
                if not self._makes_grids(graph): continue
                if sum(m.node_group == tree for _o, m in used) > 1:
                    # Each object needs its own nodes in the modifier's tree, which an override finds by its name
                    if tree.name in groups: continue
                    modifier.node_group = tree.copy()
                    self.trees.append((modifier, tree))
                    graph = NodeGraph(modifier.node_group, sockets, self.known)
                editor = self.editors.get(graph.root)
                if editor is None: editor = self.editors[graph.root] = TreeEditor(graph, self.added)
                editor.graph = graph
                self.objects.append(SharedObject(obj, modifier, graph, editor))
        except Exception as e: self._give_up(e)

    @staticmethod
    def _makes_grids(graph):
        end = graph.outputs.get(graph.root)
        sock = next((s for s in end.inputs.values() if s.type == 'GEOMETRY'), None) if end else None
        return bool(sock and sock.links and graph.has_grid((), *graph.sources(end, sock)[0]))

    def end(self):
        for shared in self.objects:
            shared.editor.restore()
            for modifier in shared.below: modifier.show_viewport = True
        for modifier, tree in self.trees: modifier.node_group = tree
        self.objects, self.plans, self.trees = [], [], []

    def _give_up(self, error):
        print(f"    ├─ Computing the grids of every variant on its own ({type(error).__name__}: {error})", flush=True)
        self.end()

    def prepare(self, variants, index):
        """Set the scene up for variants[index] and make its stored grids. The caller evaluates and exports it. The variants
        of a list (at most LOOK_AHEAD) are compared when its first one is prepared."""
        self.set_variant(variants[index])
        if not self.objects: return
        try:
            if index == 0:
                self._compare(variants)
                self.set_variant(variants[index])
            self._store(self.plans[index])
            self._show()
        except Exception as e:
            self._give_up(e)
            self.set_variant(variants[index])

    # --- Reading the variants -------------------------------------------------------------------------------------

    def _isolate(self, on):
        for shared in self.objects:
            for modifier in shared.below: modifier.show_viewport = not on

    def _compare(self, variants):
        """Read the cuts of the coming variants and choose the grids to store."""
        self._isolate(True)
        self.plans = []
        for shared in self.objects: shared.editor.reset(())
        for variant in variants:
            self.set_variant(variant)
            self.plans.append(self._read())
        # How often each grid would be computed: once per variant and object that reads it, and once for each grid made
        # from it, however often that one is used once it is stored
        cuts, readers = {}, {}
        def visit(key, found):
            for cut in found.values():
                readers.setdefault(cut.key, []).append(key)
                if cut.key not in cuts:
                    cuts[cut.key] = cut
                    visit(cut.key, cut.below)
        for number, plan in enumerate(self.plans):
            for name, found in enumerate(plan): visit((number, name), found)
        times = {}
        def count(key):
            if isinstance(key, tuple) or key in self.volumes: return 1
            if key not in times: times[key] = sum(count(reader) for reader in readers[key])
            return 1 if times[key] > 1 else times[key]
        self.shared = {key for key in cuts if key in self.volumes or count(key) and times[key] > 1}

    def _read(self):
        """The cuts of the variant in the scene, one dict per object."""
        found, probes = [{} for _ in self.objects], [{} for _ in self.objects]
        wanted = [dict(shared.known) for shared in self.objects]
        for _ in range(MAX_ROUNDS):
            for n, shared in enumerate(self.objects):
                if not wanted[n]: found[n], wanted[n] = shared.read(probes[n])
            if not any(wanted): break
            for n, shared in enumerate(self.objects):
                if wanted[n]: shared.show_probes(wanted[n])
                else: shared.idle()
            self.view_layer.update()
            depsgraph = self.view_layer.depsgraph
            if not self.checked:
                if users_in(depsgraph, [shared.obj for shared in self.objects]): raise Unknown("another object reads the exported one")
                self.checked = True
            for n, shared in enumerate(self.objects):
                if wanted[n]:
                    probes[n].update(shared.read_probes(depsgraph))
                    found[n], wanted[n] = shared.read(probes[n])
        else: raise Unknown("too many switches")
        for n, shared in enumerate(self.objects): shared.known = {key: kind for key, kind in self._kinds(shared, probes[n])}
        return found

    @staticmethod
    def _kinds(shared, probes):
        for key in probes:
            _path, tree, node, out = key
            yield key, shared.graph.node(tree, node).outputs[out].type

    # --- Storing and using the grids --------------------------------------------------------------------------------

    def _store(self, plan):
        """Store the shared grids of a variant that are not stored yet, those made from others after them, and make the
        tree read the stored ones."""
        used = [{} for _ in self.objects]  # {place: fingerprint}
        def walk(n, found, waiting):
            """Collect what is used, and the grids that can be computed now. Returns whether `found` is all stored."""
            complete = True
            for cut in found.values():
                stored = cut.key in self.volumes
                if stored: used[n].update((place, cut.key) for place in cut.places)
                else:
                    below = walk(n, cut.below, waiting)
                    if cut.key in self.shared:
                        complete = False
                        if below: waiting.setdefault(cut.key, (n, cut))
                    else: complete = complete and below
            return complete
        while True:
            for places in used: places.clear()
            waiting = {}
            for n, found in enumerate(plan): walk(n, found, waiting)
            for n, shared in enumerate(self.objects):
                shared.editor.reset(used[n])
                for place, key in used[n].items(): shared.editor.use(place, self.volumes[key], key)
            if not waiting: return
            self._isolate(True)
            for n, shared in enumerate(self.objects):
                cuts = [cut for owner, cut in waiting.values() if owner == n]
                if cuts: shared.show_grids(cuts)
                else: shared.idle()
            self.view_layer.update()
            for n, shared in enumerate(self.objects):
                keys = [cut.key for owner, cut in waiting.values() if owner == n]
                if keys: self._save(shared.obj, keys)

    def _save(self, obj, keys):
        geometry = obj.evaluated_get(self.view_layer.depsgraph).evaluated_geometry()  # its volume is gone when it is
        volume = geometry.volume
        path = os.path.join(self.folder, f"grids_{len(self.volumes)}.vdb")
        if volume is None or {g.name for g in volume.grids} != set(keys): raise Unknown("a grid was not computed")
        if not volume.grids.save(filepath=path): raise Unknown("the grids could not be saved")
        data = bpy.data.volumes.new("combi export grids")
        data.filepath = path
        stored = bpy.data.objects.new("combi export grids", data)
        for key in keys: self.volumes[key] = stored

    def _show(self):
        self._isolate(False)
        for shared in self.objects: shared.show_result()
