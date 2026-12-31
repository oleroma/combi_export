"""What a volume grid inside a Geometry Nodes tree is made of (ARCHITECTURE.md, Shared Grids): a fingerprint of everything
that decides its values, so that the worker computes a grid that several variants use only once (grid_share.py).

The tree is followed upstream from its output. A position in it is (path, node, output): `path` is the chain of group
nodes entered from the modifier's tree. Single values and geometry made without grids are not followed any further: the
worker evaluates them ("probes") and their content goes into the fingerprint, wherever they come from (parameters in
bundles, other objects, drivers). Grids and fields are followed node by node. Whatever is not understood raises
Unknown, and a grid that depends on it is computed for every variant as before: a missed grid costs time, a wrong
fingerprint would export wrong geometry."""
import hashlib
import re

import bpy

# Sockets whose value the worker can evaluate: {socket type: (interface socket, Store Named Attribute type)}
VALUE_TYPES = {
    'VALUE': ("NodeSocketFloat", 'FLOAT'), 'INT': ("NodeSocketInt", 'INT'), 'BOOLEAN': ("NodeSocketBool", 'BOOLEAN'),
    'VECTOR': ("NodeSocketVector", 'FLOAT_VECTOR'), 'RGBA': ("NodeSocketColor", 'FLOAT_COLOR'),
    'ROTATION': ("NodeSocketRotation", 'QUATERNION'), 'MATRIX': ("NodeSocketMatrix", 'FLOAT4X4')}
# Socket types of the grids that are shared: {socket type: Store Named Grid type}
GRID_TYPES = {'VALUE': 'FLOAT', 'VECTOR': 'VECTOR_FLOAT'}

# Nodes whose output is more than a function of their inputs and settings, or that are not followed
OPAQUE_NODES = ("GeometryNodeRepeat", "GeometryNodeSimulation", "GeometryNodeForeach", "GeometryNodeBake", "GeometryNodeImport",
                "GeometryNodeObjectInfo", "GeometryNodeCollectionInfo", "GeometryNodeSelfObject", "GeometryNodeInputSceneTime",
                "GeometryNodeViewportTransform", "GeometryNodeCameraInfo", "GeometryNodeInputActiveCamera", "GeometryNodeTool",
                "NodeClosure", "NodeEvaluateClosure", "NodeCombineBundle", "NodeSeparateBundle", "NodeGetBundleItem",
                "NodeStoreBundleItem", "NodeJoinBundle", "NodeUndefined", "NodeEnable")
BUNDLE_READERS = {"NodeSeparateBundle", "NodeGetBundleItem"}
# Too cheap to be worth storing
CHEAP_GRIDS = {"GeometryNodeCubeGridTopology"}


def passes_on(node):
    """Whether the node only hands its inputs on."""
    return bool(node.group) or node.idname in {"NodeReroute", "NodeGroupInput", "NodeGroupOutput"}


class Unknown(Exception):
    """The fingerprint would depend on something the graph does not understand."""


class Socket:
    __slots__ = ("identifier", "name", "type", "shape", "links", "implicit")

class Node:
    __slots__ = ("tree", "name", "idname", "mute", "group", "inputs", "outputs", "settings", "is_output")

    def input(self, identifier): return self.inputs[identifier]


def node_settings(node):
    """Everything set on the node itself (not its sockets), as a hashable value."""
    base = bpy.types.Node.bl_rna.properties
    def read(data, prop, depth):
        value = getattr(data, prop.identifier)
        if prop.type == 'COLLECTION':
            return tuple(struct(item, depth + 1) for item in value)
        if prop.type == 'POINTER':
            if value is None: return None
            if isinstance(value, bpy.types.ID): return value.id_type, value.name_full
            return struct(value, depth + 1)
        if getattr(prop, "is_array", False): return tuple(value) if not hasattr(value, "to_tuple") else value.to_tuple()
        if isinstance(value, set): return tuple(sorted(value))
        return value
    def struct(data, depth):
        if depth > 4: raise Unknown(f"settings of {node.name}")
        return tuple((p.identifier, read(data, p, depth)) for p in data.bl_rna.properties
                     if p.identifier != "rna_type" and not (depth == 0 and p.identifier in base))
    try: return repr(struct(node, 0))
    except (AttributeError, TypeError, ValueError) as e: raise Unknown(f"settings of {node.name}: {e}") from e


def driven_nodes(tree):
    """Names of the nodes with a driver on them (its value can change with a variant); None for a driver that is on
    something else in the tree."""
    names = set()
    for driver in tree.animation_data.drivers if tree.animation_data else ():
        found = re.match(r'nodes\["((?:[^"\\]|\\.)*)"\]', driver.data_path)
        names.add(bpy.utils.unescape_identifier(found[1]) if found else None)
    return names


class NodeGraph:
    """The nodes and links of `root` (the modifier's tree) and of all the groups in it, read once: what grid_share adds to
    the trees later is not part of it. Default values are read live, since the variants change them."""

    def __init__(self, root, overridden=frozenset(), known=None):
        """`overridden`: (group, node, input name) of the sockets the variants write. A link into one comes and goes with
        the variants, so nothing behind such a link is known. `known`: {group: its nodes} of the groups read before, for
        the graphs made after grid_share changed them; the groups read now are added."""
        self.root, self.overridden = root.name, overridden
        known = {} if known is None else known
        self.trees, self.outputs, self.callers, self.bundle_items = {}, {}, {}, {}
        self.driven = set()
        self._paths = {}
        self._summaries, self._field_names, self._loose, self._held = {}, {}, {}, {}
        todo = [root]
        while todo:
            tree = todo.pop()
            if tree.name in self.trees: continue
            if tree.library or tree.override_library: raise Unknown(f"linked node group {tree.name}")
            self.driven.update((tree.name, name) for name in driven_nodes(tree))
            if tree.name not in known:
                known[tree.name] = {node.name: self._read(tree, node) for node in tree.nodes if node.bl_idname != "NodeFrame"}
            self.trees[tree.name] = known[tree.name]
            for entry in known[tree.name].values():
                if entry.is_output: self.outputs[tree.name] = entry
                if entry.group:
                    self.callers.setdefault(entry.group, []).append(entry)
                    todo.append(bpy.data.node_groups[entry.group])
                if entry.idname == "NodeCombineBundle":
                    for sock in entry.inputs.values(): self.bundle_items.setdefault(sock.name, []).append((entry, sock))

    @staticmethod
    def _read(tree, node):
        entry = Node()
        entry.tree, entry.name, entry.idname, entry.mute = tree.name, node.name, node.bl_idname, node.mute
        entry.group = node.node_tree.name if node.type == 'GROUP' and node.node_tree else None
        entry.is_output = node.bl_idname == "NodeGroupOutput" and node.is_active_output
        entry.settings = None
        entry.inputs, entry.outputs = {}, {}
        for sockets, target in ((node.inputs, entry.inputs), (node.outputs, entry.outputs)):
            for sock in sockets:
                if not sock.enabled or sock.type == 'CUSTOM': continue
                item = target[sock.identifier] = Socket()
                item.identifier, item.name, item.type, item.shape = sock.identifier, sock.name, sock.type, sock.display_shape
                item.implicit = sock.hide_value
                links = sorted((ln for ln in sock.links if not ln.is_muted and ln.is_valid), key=lambda ln: -ln.multi_input_sort_id) \
                    if not sock.is_output and sock.is_linked else ()
                item.links = tuple((ln.from_node.name, ln.from_socket.identifier) for ln in links)
        return entry

    def node(self, tree, name): return self.trees[tree][name]

    def tree_of(self, path): return self.node(*path[-1]).group if path else self.root

    def settings(self, node):
        if (node.tree, node.name) in self.driven or (node.tree, None) in self.driven: raise Unknown(f"driver on {node.name}")
        if node.settings is None: node.settings = node_settings(bpy.data.node_groups[node.tree].nodes[node.name])
        return node.settings

    def sources(self, node, sock):
        """[(node, output identifier)] linked to an input."""
        return [(self.node(node.tree, name), out) for name, out in sock.links]

    def follow(self, node, sock):
        """sources(), for reading the current variant."""
        if (node.tree, node.name, sock.name) in self.overridden and sock.links: raise Unknown(f"overridden {node.name} > {sock.name}")
        return self.sources(node, sock)

    # --- What an output depends on, summed up per group ------------------------------------------------------------
    # The summary of an output holds 'YES' when the answer is yes whatever the group is used for, ('in', identifier)
    # for the group inputs that decide otherwise, and ('item', name) for a value read from a bundle.

    def _summary(self, kind, node, out):
        key = kind, node.tree, node.name, out
        if key in self._summaries: return self._summaries[key]
        self._summaries[key] = frozenset()  # a loop in the links (invalid) ends here
        result = self._summaries[key] = frozenset(self._field_summary(node, out) if kind == 'field' else self._upstream_summary(kind, node, out))
        return result

    def _through(self, kind, node, out):
        """The parts of a summary that a group node, a reroute and a group input share; None for any other node."""
        if node.idname == "NodeGroupInput": return {('in', out)}
        if node.group:
            end = self.outputs.get(node.group)
            result = set()
            if end is None or out not in end.inputs: return result
            for inner in self.sources(end, end.inputs[out]):
                for part in self._summary(kind, *inner):
                    if isinstance(part, tuple) and part[0] == 'in':
                        sock = node.inputs.get(part[1])
                        if sock:
                            for source in self.sources(node, sock): result |= self._summary(kind, *source)
                    else: result.add(part)
            return result
        return None

    def _upstream_summary(self, kind, node, out):
        """'grid': whether a grid node is upstream. 'inputs': only the group inputs that are."""
        result = self._through(kind, node, out)
        if result is not None: return result
        if kind == 'grid' and ("Grid" in node.idname and node.idname != "GeometryNodeMeshGrid" or any(s.shape == 'VOLUME_GRID' for s in node.outputs.values())): return {'YES'}
        result = set()
        for sock in node.inputs.values():
            for source in self.sources(node, sock): result |= self._summary(kind, *source)
        return result

    def _field_summary(self, node, out):
        """Whether the output can be a field or a grid instead of a single value."""
        result = self._through('field', node, out)
        if result is not None: return result
        sock = node.outputs[out]
        if node.idname in BUNDLE_READERS:
            if node.idname == "NodeSeparateBundle": return {('item', sock.name)}
            if sock.shape == 'LINE': return set()
            path = node.inputs.get("Path")
            return {'YES'} if path is None or path.links else {('item', self._default(node, path))}
        if sock.shape == 'LINE': return set()
        if sock.shape in {'DIAMOND', 'VOLUME_GRID'}: return {'YES'}
        result = set()
        for sock in node.inputs.values():
            if sock.shape == 'DIAMOND': continue  # evaluated on the node's geometry (e.g. the value of Sample Index)
            if not sock.links and sock.implicit and sock.type in VALUE_TYPES: result.add('YES')  # e.g. the position
            for source in self.sources(node, sock): result |= self._summary('field', *source)
        return result

    def _item_can_be_field(self, name):
        """Whether any bundle holds a field or grid under this name."""
        if name not in self._field_names:
            self._field_names[name] = False
            self._field_names[name] = any(self._can_be_field_anywhere(*source) for node, sock in self.bundle_items.get(name, ())
                                          for source in self.sources(node, sock))
        return self._field_names[name]

    def _can_be_field_anywhere(self, node, out):
        """can_be_field for any use of the node's group."""
        key = node.tree, node.name, out
        if key not in self._loose:
            self._loose[key] = False
            def check(part):
                if part == 'YES': return True
                if part[0] == 'item': return self._item_can_be_field(part[1])
                return any(self._can_be_field_anywhere(*source) for caller in self.callers.get(node.tree, ()) if part[1] in caller.inputs
                           for source in self.sources(caller, caller.inputs[part[1]]))
            self._loose[key] = any(check(part) for part in self._summary('field', node, out))
        return self._loose[key]

    def _holds(self, kind, path, node, out):
        key = kind, path, node.tree, node.name, out
        if key not in self._held: self._held[key] = self._find(kind, path, node, out)
        return self._held[key]

    def _find(self, kind, path, node, out):
        for part in self._summary(kind, node, out):
            if part == 'YES': return True
            if part[0] == 'item':
                if self._item_can_be_field(part[1]): return True
            elif path:
                caller = self.node(*path[-1])
                sock = caller.inputs.get(part[1])
                if sock and any(self._holds(kind, path[:-1], *source) for source in self.sources(caller, sock)): return True
        return False

    def simplest(self, path, node, out):
        """The node that makes an output, behind groups and reroutes. What does not depend on the inputs of the group it is
        in is the same wherever the group is used, so all places that read a parameter come to the same result here."""
        while True:
            if node.idname == "NodeGroupInput" and path:
                caller = self.node(*path[-1])
                sock = caller.inputs.get(out)
                if sock is None or not sock.links: break
                (node, out), path = self.follow(caller, sock)[0], path[:-1]
            elif node.idname == "NodeReroute":
                sock = next(iter(node.inputs.values()))
                if not sock.links: break
                node, out = self.sources(node, sock)[0]
            elif node.group and not node.mute and node.group in self.outputs:
                end = self.outputs[node.group]
                sock = end.inputs.get(out)
                if sock is None or not sock.links: break
                path = path + ((node.tree, node.name),)
                node, out = self.sources(end, sock)[0]
            else: break
        if path and not self._summary('inputs', node, out): path = self.first_path(node.tree)
        return path, node, out

    def first_path(self, tree):
        """The shortest path to a group."""
        if tree not in self._paths:
            self._paths[self.root], todo = (), [self.root]
            for name in todo:
                for node in self.trees[name].values():
                    if node.group and node.group not in self._paths:
                        self._paths[node.group] = self._paths[name] + ((name, node.name),)
                        todo.append(node.group)
        return self._paths[tree]

    def has_grid(self, path, node, out): return self._holds('grid', path, node, out)
    def can_be_field(self, path, node, out): return self._holds('field', path, node, out)

    # --- Default values --------------------------------------------------------------------------------------------

    def _default(self, node, sock):
        """The value of an input without links, as a hashable value."""
        if (node.tree, node.name) in self.driven or (node.tree, None) in self.driven: raise Unknown(f"driver on {node.name}")
        live = next(s for s in bpy.data.node_groups[node.tree].nodes[node.name].inputs if s.identifier == sock.identifier)
        value = getattr(live, "default_value", None)
        if isinstance(value, bpy.types.ID): return value.id_type, value.name_full
        if value is None or isinstance(value, (bool, int, float, str)): return value
        try: return tuple(value)
        except TypeError as e: raise Unknown(f"value of {node.name}") from e


class Cut:
    """A grid that could come from the store. `source` is the (path, node name, output) that makes it, `places` the
    links (path, node name, input, linked node, its output) that read it, `below` the cuts of the grids it is made from."""
    __slots__ = ("key", "type", "source", "places", "below")


class VariantReader:
    """Reads one variant: `probes` has what the worker evaluated so far, {(path, tree, node, output): content}. What is
    still missing is collected in `missing`: the worker evaluates it and a new reader starts over."""

    def __init__(self, graph, probes):
        self.graph, self.probes = graph, probes
        self.missing = {}  # an ordered set
        self.guessing = 0  # inside the branches of a switch whose condition is missing: only its values are wanted
        self._tokens, self._cuts, self._guessed = {}, {}, set()

    # --- Evaluated content ----------------------------------------------------------------------------------------

    def _probe(self, path, node, out, kind):
        if (path, node.tree, node.name, out) not in self.probes:
            before = node.outputs[out].type
            simple = self.graph.simplest(path, node, out)
            if simple[1].outputs[simple[2]].type == before: path, node, out = simple  # else a link converts it
            if path and node.idname == "NodeGroupInput":  # not linked where the group is used
                caller = self.graph.node(*path[-1])
                sock = caller.inputs.get(out)
                if sock and sock.type == before and not sock.links and before != 'GEOMETRY': return self.graph._default(caller, sock)
        key = path, node.tree, node.name, out
        if key in self.probes:
            content = self.probes[key]
            if content is None: raise Unknown(f"content of {node.name}")
            return content
        if kind != 'GEOMETRY' or not self.guessing: self.missing[key] = kind
        return None

    def _is_value(self, path, node, out):
        """Whether the output is a single value that does not come out of a grid."""
        return node.outputs[out].type in VALUE_TYPES and not self.graph.can_be_field(path, node, out) and not self.graph.has_grid(path, node, out)

    def _input_value(self, path, node, sock):
        """The content of a single value input; None while it is missing."""
        if not sock.links: return self.graph._default(node, sock)
        source, out = self.graph.follow(node, sock)[0]
        if not self._is_value(path, source, out): raise Unknown(f"{node.name} > {sock.name}")
        return self._probe(path, source, out, source.outputs[out].type)

    # --- Switches ------------------------------------------------------------------------------------------------

    def _taken(self, path, node):
        """The inputs a switch passes on in this variant: one, or all of them while its condition is missing. None when the
        node is no switch, or one that chooses per element."""
        inputs = node.inputs
        if node.idname == "GeometryNodeSwitch":
            if len(inputs["Switch"].links) and not self._is_value(path, *self.graph.sources(node, inputs["Switch"])[0]): return None
            value = self._input_value(path, node, inputs["Switch"])
            if value is None: return [inputs["False"], inputs["True"]], True
            return [inputs["True" if self._number(value) else "False"]], False
        if node.idname == "GeometryNodeIndexSwitch":
            sock = inputs["Index"]
            if sock.links and not self._is_value(path, *self.graph.sources(node, sock)[0]): return None
            items = [s for s in inputs.values() if s is not sock]
            value = self._input_value(path, node, sock)
            if value is None: return items, True
            index = self._number(value)
            return ([items[index]], False) if 0 <= index < len(items) else None
        if node.idname == "GeometryNodeMenuSwitch":
            sock = next(s for s in inputs.values() if s.type == 'MENU')
            items = [s for s in inputs.values() if s is not sock]
            if not sock.links:
                chosen = [s for s in items if s.name == self.graph._default(node, sock)]
                return (chosen, False) if len(chosen) == 1 else None
            # Each item has an output that says whether it is the chosen one
            flags = [next((o for o in node.outputs.values() if o.type == 'BOOLEAN' and o.name == s.name), None) for s in items]
            if None in flags or not all(self._is_value(path, node, o.identifier) for o in flags): return None
            values = [self._probe(path, node, o.identifier, 'BOOLEAN') for o in flags]
            if None in values: return items, True
            chosen = [s for s, value in zip(items, values) if self._number(value)]
            return (chosen, False) if len(chosen) == 1 else None
        return None

    @staticmethod
    def _number(value):
        """A probed bool or int (see grid_share.read_values), or a default value."""
        return int(value[0]) if isinstance(value, tuple) else int(value)

    # --- Fingerprints -------------------------------------------------------------------------------------------

    def token(self, path, node, out):
        """A digest of everything that decides an output; None while something is missing."""
        key = path, node.tree, node.name, out
        if key not in self._tokens:
            if self.guessing:
                if key in self._guessed: return None
                self._guessed.add(key)
            try: value = self._token(path, node, out)
            except Unknown as e: value = e
            if self.guessing: return self._result(value)  # the geometry was not asked for
            self._tokens[key] = value
        return self._result(self._tokens[key])

    @staticmethod
    def _result(value):
        if isinstance(value, Exception): raise value
        return value

    def _passed(self, path, node, sock):
        """The token of what a node hands on from an input: that of its source."""
        token = self._input_token(path, node, sock)
        return token[1] if token and token[0] == "linked" and len(token) == 2 else self._digest(token)

    def _input_token(self, path, node, sock):
        if not sock.links: return "default", self.graph._default(node, sock)
        tokens = [self.token(path, *source) for source in self.graph.follow(node, sock)]
        return None if None in tokens else ("linked", *tokens)

    def _token(self, path, node, out):
        graph = self.graph
        sock = node.outputs.get(out)
        if sock is None or node.mute: raise Unknown(f"muted node {node.name}")
        if self._is_value(path, node, out): return self._digest(self._probe(path, node, out, sock.type))
        if sock.type == 'GEOMETRY' and not graph.has_grid(path, node, out): return self._digest(self._probe(path, node, out, 'GEOMETRY'))
        if node.idname == "NodeGroupInput":
            if not path: raise Unknown("modifier input")
            caller = graph.node(*path[-1])
            return self._passed(path[:-1], caller, caller.input(out))
        if node.group:
            end = graph.outputs.get(node.group)
            if end is None: raise Unknown(f"no output in {node.group}")
            return self._passed(path + ((node.tree, node.name),), end, end.input(out))
        if node.idname == "NodeReroute": return self._passed(path, node, next(iter(node.inputs.values())))
        if node.idname.startswith(OPAQUE_NODES): raise Unknown(node.idname)
        taken = self._taken(path, node)
        if taken is not None:
            socks, guessing = taken
            self.guessing += guessing
            try: tokens = [self._passed(path, node, s) for s in socks]
            except Unknown:
                if not guessing: raise
                return None
            finally: self.guessing -= guessing
            return None if guessing else tokens[0]
        tokens = [(s.identifier, self._input_token(path, node, s)) for s in node.inputs.values()]
        if any(t is None for _name, t in tokens): return None
        return self._digest((node.idname, graph.settings(node), out, tokens))

    @staticmethod
    def _digest(value): return None if value is None else hashlib.sha1(repr(value).encode()).hexdigest()

    # --- Grids --------------------------------------------------------------------------------------------------

    def cuts(self, path, node, out):
        """The grids read upstream of an output that have a fingerprint, the nearest ones: {resolved source: Cut}."""
        key = path, node.tree, node.name, out
        if key in self._cuts and not self.guessing: return self._cuts[key]
        found = {}
        if self.guessing:
            if ("cuts", key) in self._guessed: return found
            self._guessed.add(("cuts", key))
        if self.graph.has_grid(path, node, out) and not node.mute: self._collect(path, node, out, found)
        if not self.guessing: self._cuts[key] = found
        return found

    def _collect(self, path, node, out, found):
        graph = self.graph
        if node.idname == "NodeGroupInput":
            if path:
                caller = graph.node(*path[-1])
                if out in caller.inputs: self._collect_input(path[:-1], caller, caller.inputs[out], found)
            return
        if node.group:
            end = graph.outputs.get(node.group)
            if end and out in end.inputs: self._collect_input(path + ((node.tree, node.name),), end, end.inputs[out], found)
            return
        try: taken = self._taken(path, node)
        except Unknown: taken = None
        socks, guessing = taken or (list(node.inputs.values()), False)
        self.guessing += guessing
        for sock in socks: self._collect_input(path, node, sock, found)
        self.guessing -= guessing

    def _collect_input(self, path, node, sock, found):
        graph = self.graph
        for source, out in graph.sources(node, sock):
            cut = self._cut(path, node, sock, source, out) if sock.shape == 'VOLUME_GRID' and not passes_on(node) else None
            if cut is None: add_cuts(found, self.cuts(path, source, out))
            else: add_cuts(found, {(cut.key, cut.source): cut})

    def _cut(self, path, node, sock, source, out):
        """The Cut of a node's grid input, or None when the grid cannot be shared."""
        kind = source.outputs[out].type
        if kind not in GRID_TYPES or sock.type != kind: return None
        if self._is_value(path, source, out): return None
        try: key = self.token(path, source, out)
        except Unknown: return None
        made_by = self._made_by(path, source, out)
        if key is None or made_by is None: return None
        cut = Cut()
        cut.key, cut.type, cut.source, cut.places = key, kind, made_by, [(path, node.name, sock.identifier, source.name, out)]
        cut.below = self.cuts(path, source, out)
        return cut

    def _made_by(self, path, node, out):
        """(path, node name, output) of the node that makes a grid, behind groups, reroutes and switches; None when it is
        too cheap to store or no grid at all."""
        while True:
            if node.idname == "NodeGroupInput":
                if not path: return None
                node, sock, path = self.graph.node(*path[-1]), out, path[:-1]
                sock = node.input(sock)
            elif node.group:
                path = path + ((node.tree, node.name),)
                node = self.graph.outputs[node.group]
                sock = node.input(out)
            elif node.idname == "NodeReroute": sock = next(iter(node.inputs.values()))
            else:
                taken = self._taken(path, node)
                if taken is None: return None if node.idname in CHEAP_GRIDS else (path, node.name, out)
                if taken[1]: return None
                sock = taken[0][0]
            if not sock.links: return None
            node, out = self.graph.sources(node, sock)[0]
            if self._is_value(path, node, out): return None


def add_cuts(found, more):
    """Merge {(fingerprint, source): Cut}: a grid that several nodes read is one cut with several places."""
    for key, cut in more.items():
        known = found.get(key)
        if known is None:
            found[key] = new = Cut()
            new.key, new.type, new.source, new.below, new.places = cut.key, cut.type, cut.source, cut.below, list(cut.places)
        else: known.places.extend(p for p in cut.places if p not in known.places)
