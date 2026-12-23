"""The standby worker (standby.py): a background Blender started ahead of time that an export hands its job to."""
import os
import time
import types
from unittest import mock

import bpy
import combi_export as ce
from helpers import (BlenderTestCase, cube_mesh, make_gn_group, make_object, make_preset, override, planned_paths, run_export,
                     stl_bounds, written_files)

READY_TIMEOUT = 60.0


def wait_ready(worker):
    deadline = time.monotonic() + READY_TIMEOUT
    while not worker.is_ready():
        if time.monotonic() > deadline: raise AssertionError("standby worker never got ready")
        time.sleep(0.05)


class StandbyTests(BlenderTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(ce.standby.stop_standby)

    def enabled(self, on=True):
        return mock.patch.object(ce.standby, "standby_enabled", return_value=on)

    def test_off_by_default(self):
        """Off without the preference, and always in background Blender (scripts, the tests, the workers)."""
        self.assertFalse(ce.standby.standby_enabled())
        ce.standby.ensure_standby()
        self.assertIsNone(ce.standby._standby)
        self.assertEqual(ce.standby.BatchSTLPreferences.bl_rna.properties["keep_worker_ready"].default, False)

    def test_export_through_the_standby_worker(self):
        """With a standby worker ready, the export hands it the job instead of starting a worker: the same files, and a
        new standby is started once the export is done."""
        make_object("Box", group=make_gn_group())
        override(make_preset().nodegroups, "Size", "FLOAT", "1\\*", "2\\*")
        expected = sorted(planned_paths())
        with self.enabled():
            ce.standby.ensure_standby()
            first = ce.standby._standby
            wait_ready(first)
            with mock.patch.object(ce.standby.subprocess, "Popen", wraps=ce.standby.subprocess.Popen) as popen:
                result, run = run_export()
            self.assertEqual(result, {'FINISHED'})
            self.assertEqual(written_files(self.tmp), expected)
            self.assertTrue(any("standby worker" in line for line in run.log()))
            # Only the replacement was started, after the export
            self.assertEqual(popen.call_count, 1)
            self.assertIn("--standby", popen.call_args.args[0])
            self.assertIsNot(ce.standby._standby, first)
            self.assertTrue(ce.standby._standby.alive())

    def test_worker_that_is_not_ready_or_does_not_fit_is_not_used(self):
        """A booting standby is kept for the next export; a dead one, or one without its output file, is stopped. In both
        cases the export starts its own worker."""
        output = os.path.join(self.tmp, "worker.log")
        open(output, "wb").close()
        def fake(alive=True, ready=False, path=output):
            worker = types.SimpleNamespace(is_ready=lambda: ready, alive=lambda: alive, stopped=False,
                                           output=types.SimpleNamespace(path=path))
            worker.stop = lambda: setattr(worker, "stopped", True)
            return worker
        booting = fake()
        ce.standby._standby = booting
        self.assertIsNone(ce.standby.take_standby())
        self.assertIs(ce.standby._standby, booting)
        gone = os.path.join(self.tmp, "removed", "worker.log")  # another Blender removed its folder as stale
        for worker in (fake(alive=False, ready=True), fake(ready=True, path=gone)):
            ce.standby._standby = worker
            self.assertIsNone(ce.standby.take_standby())
            self.assertTrue(worker.stopped)
            self.assertIsNone(ce.standby._standby)
        ready = fake(ready=True)
        ce.standby._standby = ready
        self.assertIs(ce.standby.take_standby(), ready)
        self.assertIsNone(ce.standby._standby)

    def test_dead_standby_is_replaced_and_leaves_no_folder(self):
        stopped = []
        ce.standby._standby = types.SimpleNamespace(alive=lambda: False, stop=lambda: stopped.append(1))
        with self.enabled(), mock.patch.object(ce.standby, "StandbyWorker", return_value=types.SimpleNamespace(alive=lambda: True, stop=lambda: None)) as start:
            ce.standby.ensure_standby()
        self.assertEqual(stopped, [1])
        start.assert_called_once_with()

    def test_output_is_read_by_complete_lines(self):
        """The worker's output file is read a line at a time: a line still being written waits for the next read,
        Windows line ends are dropped, and a read can stop after a given line."""
        output = ce.standby.WorkerOutput(os.path.join(self.tmp, "worker.log"))
        self.assertEqual(output.read_lines(), [], "no file yet: the worker has not started writing")
        with open(output.path, "wb") as f: f.write(b"Blender 5.2\r\nBATCH_STL_READY\r\nBATCH_STL_TOTAL:2\r\nBATCH_STL_PROG")
        self.assertEqual(output.read_lines(stop="BATCH_STL_READY"), ["Blender 5.2", "BATCH_STL_READY"])
        self.assertEqual(output.read_lines(), ["BATCH_STL_TOTAL:2"])
        with open(output.path, "ab") as f: f.write("RESS:1\nP | Bö\r\n".encode("utf-8"))
        self.assertEqual(output.read_lines(), ["BATCH_STL_PROGRESS:1", "P | Bö"])
        self.assertEqual(output.read_lines(), [])

    def test_worker_exits_when_its_input_closes(self):
        """Blender that started it is gone (its end of the pipe closes): the waiting worker ends by itself."""
        worker = ce.standby.StandbyWorker()
        self.addCleanup(worker.stop)
        wait_ready(worker)
        worker.process.stdin.close()
        self.assertEqual(worker.process.wait(timeout=30), 0)
        folder = worker.folder
        worker.stop()
        self.assertFalse(os.path.exists(folder), "a stopped worker leaves no temp folder")

    def test_stopped_on_unregister(self):
        """Reload Scripts or an update must not hand the next export to a worker running the old code."""
        with mock.patch.object(ce.standby, "stop_standby") as stop:
            ce.unregister()
            ce.register()
        stop.assert_called_once()


class ScriptPermissionTests(BlenderTestCase):
    """The worker runs the scripts of a file only when this Blender does, whatever the Auto Run preference says."""

    def make_file(self):
        """A file with a box moved by a driver that calls a function its own text block defines."""
        box = make_object("Box", mesh=cube_mesh())
        box.hide_viewport = True  # so that the worker writes it
        driver = box.driver_add("location", 0).driver
        driver.type, driver.expression = 'SCRIPTED', "combi_test_shift()"
        text = bpy.data.texts.new("shift.py")
        text.write("import bpy\nbpy.app.driver_namespace['combi_test_shift'] = lambda: 7.0\n")
        text.use_module = True
        make_preset()
        self.addCleanup(bpy.app.driver_namespace.pop, "combi_test_shift", None)
        path = os.path.join(self.tmp, "scripted.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path)
        return path

    def test_worker_follows_this_blender(self):
        path = self.make_file()
        filepaths = bpy.context.preferences.filepaths
        self.addCleanup(setattr, filepaths, "use_scripts_auto_execute", filepaths.use_scripts_auto_execute)
        for preference in (False, True):
            for allowed in (False, True):
                for standby in (False, True):
                    with self.subTest(preference=preference, allowed=allowed, standby=standby):
                        filepaths.use_scripts_auto_execute = preference
                        bpy.ops.wm.open_mainfile(filepath=path, use_scripts=allowed)
                        self.assertEqual(ce.standby.scripts_allowed(), allowed)
                        self.assertEqual(len(bpy.data.scenes), 1, "the check leaves its scene behind")
                        with self.enabled(standby):
                            if standby:
                                ce.standby.ensure_standby()
                                wait_ready(ce.standby._standby)
                            result, run = run_export()
                        ce.standby.stop_standby()
                        self.assertEqual(result, {'FINISHED'})
                        self.assertEqual(any("standby worker" in line for line in run.log()), standby)
                        low, _high = stl_bounds(os.path.join(self.tmp, "Box.stl"))
                        self.assertAlmostEqual(low[0], 6.5 if allowed else -0.5, places=4)

    def enabled(self, on):
        return mock.patch.object(ce.standby, "standby_enabled", return_value=on)

    def test_file_without_scripts_is_not_asked(self):
        """A blocked script would show Blender's warning about the file."""
        driver = make_object("Box").driver_add("location", 0).driver
        driver.type, driver.expression = 'SCRIPTED', "1 + 2"
        self.assertFalse(ce.standby.has_scripts())
        self.assertFalse(ce.standby.scripts_allowed())
        self.assertFalse(bpy.app.autoexec_fail)
