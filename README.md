<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./media/logo_light.svg">
    <source media="(prefers-color-scheme: light)" srcset="./media/logo_dark.svg">
    <!-- The fallback image for older browsers -->
    <img alt="combi_export" src="./media/logo_light.svg" width="200">
  </picture>
  <br>
</h1>

# Combi Export

<img src="preview/thumbnail_gold.png" alt="Combi Export: overrides for Width (thin, thick) and Height (tall, medium, short) give 2 x 3 = 6 variants, written as mapped STL files in a folder tree" width="100%">

A high-performance batch export pipeline and parametric permutation engine for Blender 5.2+. Built around a custom vectorized NumPy binary STL generator and an adaptive dual-path execution engine, it enables one-click exporting of scene collections, multi-dimensional parameter sweeping via Geometry Nodes and modifiers, and automated variant generation.

---

## Architecture & Technical Overview

For in-depth architectural details, execution flowcharts, and engine design, see [ARCHITECTURE.md](ARCHITECTURE.md).

* **Blender Version Support:** Blender 5.2.0+ (Manifest schema v1.0.0, extension version 1.0.0).
* **Package Format:** Blender 5.2 Extension (`blender_manifest.toml`).
* **Design Philosophy:** Non-destructive execution, isolated subprocess execution for mutations, and zero undo-stack pollution.

---

## Core Features

### 1. Vectorized Binary STL Generator
* **NumPy Direct Memory Buffering:** Reads vertex coordinates, face indices, and loop normals directly into continuous memory buffers via `foreach_get`.
* **Vectorized Transformations:** Transforms vertex positions and face normals using SIMD matrix arithmetic in NumPy, accounting for world matrices and negative determinant winding flips.
* **Instances Included:** Unrealized Geometry Nodes instances are exported together with the object's own mesh.
* **Support Marks:** Faces marked with the `orca_support` attribute (0 none, 1 support, 2 blocker) are saved in the STL's own per-triangle field, where the Orca3mf add-on reads them. Export again after changing marks.
* **Instant Disk Streaming:** Meshes with hundreds of thousands of triangles are triangulated, evaluated, and streamed to disk in milliseconds.

### 2. Adaptive Dual-Path Execution Model
* **Direct Fast Path:** Exports without node overrides or parameter sweeps are evaluated natively in the current Blender process and written directly to disk, a few objects per timer tick so the interface keeps redrawing, while the background worker for the other objects boots.
* **Headless Background Worker (Safe Isolation Path):** When geometry node overrides, modifier changes, or parameter sweeps are present:
  - Automatically creates a temporary copy of the `.blend` file.
  - Spawns an isolated background Blender worker (`--factory-startup --python-exit-code 1 -b <temp.blend> -P ...`).
  - Switches on exactly what each batch exports in its copy (`lc.exclude`), whatever the view layer says, and excludes every other collection so it is ignored during geometry updates. What a node or modifier reads from an excluded collection (cutters, a base mesh) is still evaluated.
  - Restores baseline socket connections and values after export.
  - Keeps the main Blender viewport and UI completely responsive and interactive. Undo, switching scenes and reordering presets do not interrupt a running export.
* **Keep Worker Ready (optional, off by default):** The fast-forward toggle in the Presets panel header (also in the add-on's preferences) keeps a background Blender booted and waiting, so an export with overrides starts at once instead of after Blender's 2-3 s boot. The waiting worker holds about 250 MB of memory; a new one starts after each export, and it ends with Blender.
* **Scripted Export:** `bpy.ops.export_scene.batch_stl_multi(preset_index=0)` runs the same export from a script or the command line (`blender -b file.blend --python-expr "import bpy; bpy.ops.export_scene.batch_stl_multi()"`; without `preset_index` it exports the active preset). The call waits for the background worker, prints the export log, and returns once every file is written. Problems (empty root folder, invalid overrides, colliding paths, a worker crash) raise a `RuntimeError`.

### 3. Hierarchical Parameter Overrides (8 Tiers)
Define temporary parameter overrides and sweeps across an 8-tier hierarchy:
`Global` → `Preset` → `Collection` → `Object` → `NodeGroup` → `Node` → `Input Socket` → `Value / Sweep`

* **Override Semantics:** A more specific level replaces the inherited value of the same socket (an Object value replaces a Collection, Preset or Global value). Several values on the *same* level are variants and are all exported. The inherited node group or node keeps its folder and tag: a Global block `\G` over Size writes `G/3/Box.stl` once an object sets Size 3.
* **Target Flexibility:** Target either exposed modifier interface sockets (`<Modifier Interface>`) or specific internal nodes within a Geometry Node tree, including the `Group Output` node (its unlinked inputs set what the group outputs).
* **Type Auto-Detection:** Automatically inspects the node tree interface and infers socket data types (`FLOAT`, `INT`, `BOOLEAN`, `STRING`, `MENU`). Other socket types (vectors, colors, objects, ...) are flagged as unsupported and block the export until removed.
* **Menu/Enum Auto-Populate:** Lists the items of every menu socket: Menu Switch nodes, menus on the modifier interface (also behind reroutes and nested groups), group node menus and the menus of built-in nodes (e.g. *Merge by Distance* mode).

### 4. Parametric Sweeping & Combinatorial Engine
Generate variant permutations across any socket. A sweep is typed in the value field (see *One Field per Value*), or Shift + click the value's `+` button to switch it into sweep mode:
* **Float / Int Ranges:** `start:step:count`, e.g. `0:0.5:5` gives `0, 0.5, 1, 1.5, 2` (1 to 1000 steps). `0:0.5:5\*` puts each value in its own folder, `0:0.5:5|*` adds it to the file name. Every step must be a different value, so a step of `0` is rejected (it would write the same files again), and numbers must be finite (`nan` and `inf` are rejected).
* **String Lists:** `{a, b, c}`, a comma-separated list in braces, each string once.
* **Sweep to Values:** Shift + the sweep button turns a sweep back into one value per step; steps the input already has as values are left out.
* **Boolean & Menu Combinations:** `*` iterates through `True`/`False` or all enum options (`*\*` a folder each, `*|*` a filename token each).
* **Branch-Aware Combinations:** Every parameter combination is generated, except where an override is limited to one branch of the folder tree (see *Branch Merging*). Such an override only multiplies the permutations of that branch.

### 5. Predictive Directory Tree & Overwrite Protection
* **Interactive Nested UI Hierarchy:** Calculates permutations ahead of time and displays an interactive directory hierarchy using collapsible nested UI boxes and indentation. Dedicated toolbar buttons let you quickly toggle the Global View, Expand All, Collapse All, or recursively Expand Last subdirectory.
* **Pre-Export Clash Detection:** The tree view highlights output paths written more than once. Every export checks all of its output paths first (no matter how many) and stops with an error if two files would land on the same path, before anything is written.
* **Export One Branch:** Every folder and file in the tree has an export button that writes only that branch. `Shift` + click on a folder exports every folder with that name at the same depth (e.g. `big/red` and `small/red`). On a file it lists the values the file is made with: tick the ones that must match, and it exports every file of that object that has them, in any folder and whatever the files are called. The value that names the last part of the filename is ticked at first; after that your last ticks come back when the file has those values. The tree of all presets (globe button) has no export buttons.
* **Export Progress:** While a preset exports, a progress bar with a cancel button is shown below the tree. The export log is in the *Console Log* tab.
* **Decoupled UI Cache:** Background timer cache (~10Hz). Variant counts are computed without listing the variants whenever every combination of values is exported; only branch-limited setups are counted one by one, up to 5,000 per object (shown as `5000+`). The tree preview shows up to 5,000 files.

### 6. Power-User Shortcuts & Ergonomics
* **Shift + Up/Down Arrows:** Shift + Up moves an override group to the parent tier (e.g., from Object up to its Collection). Shift + Down copies it to every nested child tier and removes it from the current one (e.g., from Preset down to all its Collections, or Collection down to all its Objects). A tier that already overrides the same node group takes the inputs into that group. When both override the same input, or name the group or a node differently, nothing is moved and a warning says so.
* **Shift + Add Input (+):** Auto-populates all available and exposed inputs for the selected Geometry Node.
* **Instant Deletion:** Emptying a Node Group, Node, Input, or Value field (and submitting) instantly deletes the iteration. A group that was just added has an empty name field, with no clear button of its own: its row shows an X that removes it. Clearing a value field (or clicking its clear button) deletes the value, and the input when it was the last value, in a single undo step.
* **Validation Check:** Real-time socket validation rejects invalid inputs/nodes and instantly reverts to the last known valid state.
* **Override Button:** A level without overrides (Global, Preset, Collection, Object) shows no override table. An override button at the start of the counts row (of the Root folder row for the Global level) adds the first group (plus a paste button while a copied group is on the clipboard). Once the level has groups, the table appears and the button turns into an X that clears every group of that level in one undo step; when the level is empty again, the override button returns. Adding or pasting a group opens the level's table if it was collapsed, so the new group is visible right away.
* **List Buttons:** Add, remove, move, copy and paste of presets and collections are a column of buttons on the right of each list. The JSON import / export buttons and the *Save JSON with File* toggle sit in the Root folder row, and the `Root:` label is right-aligned against its field.
* **Clear View:** The arrow of an override table that has inputs collapses only its node group and node rows: the inputs and their values stay listed and editable. An input whose node group or node merges shows the merge icon at the start of its row (red when that block never applies); hover it for the merge details.

### 7. Scoped Live Console & Progress Tracking
* **Preset-Isolated Logging:** Each export preset tracks its own console log and export duration.
* **Real-Time Progress Streaming:** Non-blocking background worker output is piped directly into the Blender panel with operation counters and elapsed time display.
* **Auto-View Switching:** Flips to the live console when an export starts, and allows instant cancellation.
* **Side Tool Column:** Clear the log or toggle Verbose output directly from the side column tools.
* **Per-File Error Reporting:** A file that cannot be written (e.g. locked by a slicer) is logged as `FAILED` and the export continues with the next file. When files are missing at the end, a warning gives their number and the end of the Console Log lists them.

### 8. Collection Mapping & Granular Exclusion Filters
* **Collection Bindings:** Map multiple collections per preset, configure custom sub-folder destinations, and add collection tags to the filename. Each collection has an export tick: untick it to skip it without losing its settings. Drag across collection or object ticks to set several at once; Ctrl+click a tick to export only that one, and Ctrl+click it again to tick them all.
* **Object-Level Filtering:** Enable or disable specific mesh objects within collections without affecting viewport visibility. Renamed objects keep their settings.
* **The Ticks Decide, Not the View Layer:** The collection and object ticks alone decide what is exported, so the panel always shows what an export writes. A collection excluded in the view layer or disabled in viewports (monitor icon, also on a parent collection), and an object disabled in viewports, are exported all the same: the background worker switches them on in its copy of the file, so they come with their modifiers, and the open file stays as it is. A mapped collection that is not in the scene at all shows an info icon and is linked into the worker's copy. Hiding with the eye icon never mattered. Files and JSON presets from before the ticks keep exporting the same files: what the view layer did not evaluate comes in unticked.
* **Per-Object Overrides:** Assign distinct tags, sub-folders, and dedicated node override groups down to individual objects.

### 9. Dynamic Tagging & Directory Formatting
* **Folder and File Paths:** The Root folder, the preset root directory, the collection and object sub-folders and the JSON import / export file all read paths the same way, on Windows, Linux and macOS:
  - A relative path starts at the .blend file's folder: `../stl/parts` (or just `stl`) means the same as Blender's own `//../stl/parts`, and both work. While the .blend file is not saved, relative paths start at the current folder, as in Blender.
  - `/` and `\` both separate folders on every OS, so a file set up on Windows with a root `//..\stl\` exports to the same place when opened on Linux, and the other way round.
  - Absolute paths stay as they are: `/home/me/stl`, `D:\stl`, `D:/stl`, a network path `\\server\share\stl`. On Windows a path starting with a single `\` or `/` is the top of the drive the folder above is on (for the Root folder, the .blend file's drive).
  - The preset root directory sits below the Root folder, a collection's sub-folder below the preset's and an object's below its collection's. Each may use `..` to go up and either separator (`../shared\lids`), and an absolute one replaces the folders above it. A folder whose name starts with dots (`..hidden`) is an ordinary folder.
  - The folder button at the end of the Root field opens the file browser at the root folder (or the closest folder above it that exists) and stores the folder you accept as `//../stl/`, relative to the .blend file with `/` (absolute with Blender's *Relative Paths* preference off, on another drive, or while the file is not saved). A relative path you type with `\` is stored with `/` too.
  - The tree view shows the files a `..` or absolute sub-folder puts outside the Root folder under their own folder, and the JSON saved with the file lists them by their full path; files below the root are listed with `/` between folders.
* **File Name:** The name field of an object in the object list starts out as the object name. Type another name to export the object's files under it; clear the field to go back to the object name (which then follows renames again). Names have no spaces: they are written as `_`, so an object `My Box` shows and exports as `My_Box`.
* **Filename Structure:** The file name (object name unless edited) followed by every tag token in hierarchy order, joined with `_`:
  `Object` → Global override tags → Preset override tags → Collection tag → Collection override tags → Object tag → Object override tags.
  Example: object `Box`, Global letter `A`, collection tag `v2`, Collection number `1`, object tag `lid` → `Box_A_v2_1_lid.stl`.
* **Collection and Object Tags:** Plain filename tokens placed at their level (several tokens separated by `/`; leading/trailing `_` are ignored, so `_lid` and `lid` are the same). The object tag no longer renames the object. Spaces are not allowed in tags, sub-folders and the preset root directory either: a space inside a name is replaced by `_` when you enter it (`my tag` becomes `my_tag`), and spaces at the edges or around a `/` are dropped. An absolute sub-folder or preset root directory names folders that already exist, so it is kept as typed (`D:\My Prints`).
* **One Field per Value:** Each value is one text field: the value, then its folders after `\`, then its filename tokens after `|`. In the names, `*` is the place of the value. A missing part means no folder / no token.

  | Field | Folder | File name | Meaning |
  |---|---|---|---|
  | `15` | | `Box` | the value only |
  | `15\*` | `15/` | `Box` | a folder per value |
  | `15\|*` | | `Box_15` | a filename token per value |
  | `15\*\|*` | `15/` | `Box_15` | both |
  | `15\big` | `big/` | | your name instead of the value |
  | `15\|big` | | `Box_big` | your token instead of the value |
  | `15\*_mm` | `15_mm/` | | one folder joining the value and text |
  | `15\size_*` | `size_15/` | | text before the value works too |
  | `15\|*_mm` | | `Box_15_mm` | the token joined with text |
  | `15\B\*` | `B/15/` | | folder `B`, then a folder per value |
  | `15\|B_*` | | `Box_B_15` | token `B`, then the value |
  | `15\big\|*` | `big/` | `Box_15` | a typed folder and the value's token |
  | `15\big\|small` | `big/` | `Box_small` | your names for both |
  | `0:0.5:5\*` | `0/` … `2/` | | a sweep: `start:step:count` |
  | `{a, b}\|*` | | `Box_a`, `Box_b` | a string list |
  | `*\*` | one per item | | every menu item, or `True` and `False`; replaces the input's other values |

  **Your names and the value:** only the text before the first mark is the value, and `*` is the only place it goes in the names. Everything else in the names is your own text, also when it looks like a value (`15\16` is folder `16`), and merges into an upstream folder / token of that name (`15\A` applies inside the `A` branches only, see *Branch Merging*). `_` is plain text everywhere. Without a value in front the field keeps the one it holds: `\big` on 15 becomes `15\big`. When you type a value as a name (`\16`, `_16`), the list also offers it as the value (`16\*`, `16|*`).

  **Shortcuts:** an empty part, or folders that end in `\`, go on with the value: `15\` = `15\*`, `15|` = `15|*`, `15\B\` = `15\B\*`. `/` works like `\` between folders: `15/B/*`.

  **Tab completion:** type the start of an upstream name and press Tab: it is completed together with its separator (`15\A` → `15\A\`, `15|x` → `15|x_`), and you can type the next name right away (`15\A\1` → `15\A\1\`). Tab stops where names differ (`15\A\1` with `1` and `15` upstream), like a shell; matching is case-sensitive. Press Enter on `15\A\1\` to merge into `A/1` with a folder per value after it, or delete the last `\` to make `1` your name instead of the value. After a filename token add the `*` yourself (`15|x_*`) or pick it from the list. The node group and node naming fields complete the same way (`\A` → `\A\`).

  A new input starts with its value only (`15`): one value applies to every file. Adding a value with `+` or switching to a sweep (Shift + `+`) makes the input permute, so values without naming get a folder each (`15\*`, `16\*`) and the files don't overwrite each other. When the input already names its values, a new value takes that naming instead (`15|*` → `16|*`, `15\B\*` → `16\B\*`); naming you typed is never changed. A blank new value (a string) keeps its naming when you type the value alone. Typing `*` works like Shift + `+`: it already holds every item, so the input's other values are removed, and the sweep keeps the value's naming (or gets `\*`) unless you type names yourself.

  A text value or menu item goes in double quotes when it holds `\`, `/`, `|` or a quote, starts with `{` without being a list, or has spaces at its edges: `"a/b"\*` (a quote inside quotes is written `""`). Names never need quotes. Spaces around the parts do not matter, and the field shows one after the value to set it apart (`15 \*|*`); a space inside a name becomes `_` (`15\my dir` is `15\my_dir`), and so does one in a value written in a name (`my text\*` gives folder `my_text`). Typed names cannot hold `< > : " / \ | ?`. Text that does not fit the input (a letter in a number, an unknown menu item, a value the input already has) is rejected and the field shows the stored value again. Menu items are matched case-insensitively.
* **Icon before each value:** Hover it to see what the field gives (`Value: 5`, `Folder: A / 5`, `Filename token: x_5`) and what merges. It shows a folder or tag icon, the blue merge icon when a folder / token merges into an upstream one, and turns red when the value can never apply.
* **Value Naming Rules:**
  - The value's own folder / token (with the text joined to it, `15_mm`) and anything after it is always new. Every other name is typed and merges into an upstream folder / token of the same name (see *Branch Merging*).
  - **Chains:** typed names before the value merge one branch level after another. `15\B\2\*` goes into folder `B`, then its folder `2`: `B/2/15`. `15|B_2_*` goes into token `B`, then its token `2`: `Box_B_2_15`. With letters `A B` and numbers `1 2` upstream, only the `B_2` files get the value; `A_1`, `A_2` and `B_1` stay as they are. A name in the chain that does not exist yet is created at that point: `15|B_new_*` → `Box_B_1_new_15`, `Box_B_2_new_15`.
  - A tag chain is split at `_`, but a token that exists upstream keeps its `_`: with a value `a_b` upstream, `15|a_b_*` merges into that token. The branch's own tokens decide first, so `15|a_b_*` also merges into `a` and `b` coming from two inputs.
  - A joined folder (`15\size_*`) comes from the value, so `size` itself never merges; a block or a later value can merge into `size_15`.
* **Node Group and Node Naming:** The naming field of a node group or node row uses the same sections without a value: `\C\2|B` puts everything in the block into folders `C/2` and adds the token `B`. Text typed without `\` / `|` is a folder (`C/2` = `\C\2`). Clearing the field removes the block's folder and token (the block stays).

### 10. Branch Merging
Values with a folder or filename tag create branches, e.g. letters `A B C` × numbers `1 2 3` give `A/1 … C/3` (folders) or `Box_A_1 … Box_C_3` (names). An override further down the stack can be attached to an existing branch instead of multiplying every permutation:
* **Merge by Folder:** When a node group or node folder (`\B`), or a value folder, names a folder that already exists upstream, the override merges into it. A value merges through the typed folder names in its `\` section: `15\B` (your name `B` instead of the value) or `15\B\*` (merges into `B`, then a folder per value inside it: numbers `1 2` → `B/1`, `B/2`, while `A` and `C` stay as they are). A folder made from the value itself (`15\*`, or the value folder after `15\B\`) is always new, so two inputs that share a value (`1`, `True`, a menu item) still multiply: `A=1, B=1` → `1/1`. Its own folders are created inside the branch, below the folders already there.
* **Merge by Filename:** The same works with filename tokens (again, only typed tokens merge: `15|B` replaces the value, `15|B_*` merges into `B` and adds the value after it, so numbers `1 2` → `Box_B_1`, `Box_B_2`, while `Box_A` and `Box_C` stay as they are). Chains like `15|B_2_*` narrow the merge to a branch of a branch (see *Value Naming Rules*). A node group, node or value token that names an upstream token only applies to the files that already contain it, and its own tokens are appended at the end of the name: `|B` → `Box_B_1_X`, `Box_B_1_Y`, … while `Box_A_*` and `Box_C_*` stay as they are. `C_2` and `2` work like their folder counterparts. Folder and tag anchors of one block must both match.
  - Block `\B` → only the B permutations get the new values: `B/1/X`, `B/1/Y`, … The A and C branches stay as they are.
  - Block `\C\2` → only `C/2/X`, `C/2/Y`, …
  - Block `\2` → every `2` branch: `A/2/X`, `B/2/X`, `C/2/X`, …
* **Matching Rules:** A name may match any parent folder (or any earlier token) of the branch, not only the last one. A preset prefix, collection or object sub-folder (or collection / object tag) equal to the neighbouring override folder (or token) collapses into it. Several names (`C/2`) must appear in that order. A branch name that is missing from a branch means the override does not apply there; any other name simply becomes a new folder.
* **Export into a Parent Folder:** A value or block can also name a folder of the preset root directory or of the collection / object sub-folder above it. Such a folder is only a place, not made from a parameter, so this adds a file there and replaces nothing: the other branches export as if the value was not typed. For the added file, settings that make folders below that folder are not overridden: they keep the values of the Blender file. With preset folder `parts`, collection sub-folder `bumpers` and a folder per press and stem size on the collection:
  - `True\parts` → adds one `parts/R1.stl` next to the files per press and stem size, which do not override the parameter;
  - `True\bumpers` or `True\parts\bumpers` → `parts/bumpers/R1.stl`; `True\parts\stock` → `parts/stock/R1.stl`;
  - settings that make no folder (a filename token only, or nothing) still apply, and so do folders above the named one;
  - several settings with the same folder belong to one branch and combine as usual: `True\bumpers|stock` and `True\bumpers|flat` add one `R1_stock_flat.stl`. Settings with different folders each add their own files;
  - the order in the table does not matter;
  - without a filename token the added file can have the path of another one (`True\bumpers` when nothing makes folders in `bumpers`); the export stops and names it, like every collision;
  - a block that names such a folder but has no values of its own moves the files there instead;
  - a name that a value above also makes means the value's folder, as in *Merge by Folder*.
* **Folders and Tags Together:** The `\` and `|` sections of a value (or of a block) are matched independently, so each can merge into a different branch, but both must fit the same files: `15\B\*|2_*` only applies where folder `B` and token `2` exist together; `15\B\*|A_*` never applies when `A` and `B` are values of one input.
* **Node Group and Node:** A node's folder and tag are matched after its group's, on their own: they may merge into the group's folder / token (group `X` + node `X` → `X`). The group's folder and tag mean the same for every node of the group.
* **Upstream Suggestions:** Value and naming fields are searchable. The section typed last lists the folders / name tokens that exist above the field, labelled *Branch* / *Name branch* (created by a value) or *Folder* / *Tag* (a plain block folder or tag) with their source. Free text is still allowed. In block paths the suggestion completes the last name, so typing `\C\` offers `\C\1\`, `\C\2\`, … In a value field the typed names before the value are completed, each with the value after it and ending in its separator (which Tab fills, see *Tab completion*): `15\B\` offers `15\B\1\*`, `15\B\1\`, `15\B\2\*`, `15\B\2\`; `15|B_` offers `15|B_1_*`, `15|B_1_`, … A value without sections offers `15\*` and `15|*`, and each upstream name to merge into (`15\B\*`, `15|B_*`); a section not typed yet is offered next to the other one (`15\B\*|*`). Menus and booleans also list their items (and `*`) when the field opens and while the value typed first is not one of them, keeping the naming.
* **Branch-Aware Predictions:** Suggestions only list chains the export will actually merge:
  - names that can exist together with the merges already made above the field, across folders and tags: inside a block placed in folder `C`, the alternatives `A` and `B` are not offered, and neither are folders or tokens that only exist under `A`;
  - names that still fit the other section: in `15|B_*\`, the folder section only offers folders that exist in files with token `B`;
  - in chain order: after `\2\` only names that come after `2` in a path (`A` made before `2` is not offered);
  - only after a chain that merges as a whole, and never names of values that never apply.
* **Merge Highlighting:** A node group or node that merges shows a blue *Merges into …* bar on top of its block (folders first, then `name …` for tokens), covering everything inside it, and its naming field shows the merge icon. A value whose folder or tag merges shows the blue merge icon before its field. Hover the bar or icon to see where each folder comes from.
* **Dead Merge Warning:** If the chosen folders can never exist together (e.g. `C/X` when `X` only exists under `A`), the bar turns red (*Never applies*) because that block is never exported. A value with such a folder or tag gets a red icon and a red field.

### 11. JSON Preset Portability & Clipboard Buffer
* **Import / Export Setup:** Save or restore presets, collections, object lists, export ticks, and override matrices to external JSON files. A file also holds the root folder and the global overrides, which apply to every preset, so imported presets write the same files as where they were exported. Import adds the file's presets and replaces the scene's root folder and global overrides with the file's; untick *Root Folder* or *Global Overrides* in the file browser's options to keep the scene's own. Files from before this change hold only presets and leave both alone. Presets saved before directory and tag were split into two fields reuse their old tag as the directory name, so their folders keep their names. Files and `.blend` data from version 1.0.0 keep their number, boolean and sweep values. JSON files and `.blend` data written with the earlier `value @folder #tag` field syntax are converted when they are loaded and export to the same paths (`15 @B\ #x_` shows as `\B\15\_x_15`).
* **JSON Saved with the File:** Saving the `.blend` file also writes each scene's setup to `<scene name>_preset.json` next to it (`GripV_preset.json` for the scene GripV; when two scenes give the same file name, like `Grip V` and `Grip_V`, one gets a number: `Grip_V_2_preset.json`), so the presets stay readable outside Blender: in a diff, or by a script that packs the exported files. It holds what *Export JSON* writes, so *Import JSON* reads it, plus `exports`: every file each preset writes, below the root folder, as the add-on names them (`complete` is false when there are more than 5000 files and the list stops there). The toggle with the tick icon next to the JSON buttons turns it off for the scene; it is on by default. A scene without presets or global overrides writes no file, a file whose content did not change is left untouched, and a copy (*Save Copy*, the export worker's snapshot) writes none. A JSON that cannot be written is reported in the system console and never stops the save.
* **Internal Clipboard:** Copy and paste presets, collections, and node groups between tiers with one click.

---

## Installation & Requirements

* **Blender:** 5.2.0 or newer.
* **Dependencies:** Standard Blender Python environment (`numpy` is included with Blender).
* **Installation:** Install as an extension from the Blender Preferences extensions menu or place the `combi_export` folder into your Blender extensions directory.

## Tests

`python tests/run.py` runs the test suite in headless Blender (set `BLENDER` to the executable if it is not in the default install location; `-k NAME` runs matching tests, `-v` lists them). It covers naming, the value field syntax, variant generation and branch merging, the STL writer, presets and migrations, the override table callbacks, and the export operator with a real background worker, invoked like the button and called from a script. The panels themselves need a window and are not covered; the override table is drawn into a recording layout to check its kept merge predictions, and the depsgraph handler is driven by real scene changes. Tests marked `expectedFailure` reproduce known bugs. The path rules (`tests/test_paths.py`) also run without Blender, under both the Windows and the Linux rules whatever the machine: `python -m unittest tests/test_paths.py`.

The tests run on the dev PC; GitHub CI doesn't run them on push. When the PC is offline, the manual `fallback.yml` workflow runs the full suite in headless Blender on Linux.
