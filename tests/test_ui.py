"""GUI tests: launches the real application, drives it through every view and checks the screenshots.

Needs a display (Wayland/X11). Skipped when none is available.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from . import helpers

ROOT = helpers.ROOT
HAS_DISPLAY = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def _png_size(path):
    with open(path, "rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def _is_blank(path) -> bool:
    try:
        from PIL import Image
    except ImportError:
        return False
    img = Image.open(path).convert("L")
    small = img.resize((64, 48))
    pixels = list(small.getdata())
    return max(pixels) - min(pixels) < 10


@unittest.skipUnless(HAS_DISPLAY, "no display available")
class ScreenshotTourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pulse-ui-")
        cls.shots = os.path.join(cls.tmp, "shots")
        cfg = os.path.join(cls.tmp, "settings.json")
        env = dict(os.environ, PULSE_LOG="INFO", G_DEBUG="fatal-criticals")
        cls.proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bin", "pulse"), "--config", cfg, "--interval", "0.25",
             "--tour-delay", "5", "--screenshot-dir", cls.shots],
            capture_output=True, text=True, timeout=180, env=env, cwd=ROOT)
        cls.stderr = "\n".join(line for line in cls.proc.stderr.splitlines()
                               if "Theme parser" not in line and "Unknown key" not in line)
        keep = os.environ.get("PULSE_KEEP_SHOTS")
        if keep and os.path.isdir(cls.shots):
            os.makedirs(keep, exist_ok=True)
            for f in os.listdir(cls.shots):
                shutil.copy(os.path.join(cls.shots, f), keep)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_exit_code_and_no_python_errors(self):
        self.assertEqual(self.proc.returncode, 0, f"stdout:\n{self.proc.stdout}\nstderr:\n{self.stderr}")
        self.assertNotIn("Traceback", self.stderr, self.stderr)
        self.assertNotIn("CRITICAL", self.stderr, self.stderr)

    def test_every_view_was_captured(self):
        self.assertTrue(os.path.isdir(self.shots), f"no screenshots produced\nstdout:\n{self.proc.stdout}\nstderr:\n{self.stderr}")
        self.assertIn("tour finished", self.proc.stdout)
        self.assertNotIn("FAIL", self.proc.stdout, self.proc.stdout)
        files = sorted(os.listdir(self.shots))
        names = " ".join(files)
        for expected in ("performance-cpu", "performance-cpu-cores", "performance-memory", "performance-disk",
                         "performance-net", "gpu-tab", "processes", "processes-search", "apps", "drives"):
            self.assertIn(expected, names, f"missing screenshot for {expected}: {files}")

    def test_screenshots_are_real_images(self):
        self.assertTrue(os.path.isdir(self.shots), "no screenshots produced")
        for f in sorted(os.listdir(self.shots)):
            path = os.path.join(self.shots, f)
            size = _png_size(path)
            self.assertIsNotNone(size, f"{f} is not a PNG")
            self.assertGreater(size[0], 300, f)
            self.assertGreater(size[1], 300, f)
            self.assertGreater(os.path.getsize(path), 10_000, f"{f} suspiciously small")
            self.assertFalse(_is_blank(path), f"{f} looks blank")


@unittest.skipUnless(HAS_DISPLAY, "no display available")
class InProcessWidgetTests(unittest.TestCase):
    """Builds the window in-process and exercises the model logic without a tour."""

    @classmethod
    def setUpClass(cls):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk
        Adw.init()
        cls.Gtk = Gtk
        from pulse.sampler import Sampler
        from pulse.settings import Settings
        from pulse.ui.window import PulseWindow
        cls.tmp = tempfile.mkdtemp(prefix="pulse-ui2-")
        cls.settings = Settings(os.path.join(cls.tmp, "settings.json"))
        cls.sampler = Sampler(interval_s=0.25, history_points=8, enable_gpu=True)
        cls.app = Adw.Application(application_id="org.pulse.MonitorTest")
        cls.app.register()
        cls.window = PulseWindow(cls.app, cls.sampler, cls.settings)
        cls.snap = cls.sampler.sample_once()
        import time
        time.sleep(0.3)
        cls.snap = cls.sampler.sample_once()
        cls.window.on_snapshot(cls.snap)

    @classmethod
    def tearDownClass(cls):
        cls.sampler.stop()
        cls.window.destroy()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _pump(self):
        from gi.repository import GLib
        ctx = GLib.MainContext.default()
        for _ in range(50):
            if not ctx.iteration(False):
                break

    def test_pages_match_devices(self):
        keys = set(self.window.pages)
        self.assertIn("cpu", keys)
        self.assertIn("memory", keys)
        for d in self.snap.disk_infos:
            self.assertIn(f"disk.{d}", keys)
        for n in self.snap.net_infos:
            self.assertIn(f"net.{n}", keys)
        for g in self.snap.gpu_infos:
            self.assertIn(f"gpu.{g}", keys)
        self.assertEqual(set(self.window.sidebar.rows), keys)

    def test_process_table_matches_snapshot(self):
        pv = self.window.process_view
        self.window.view_stack.set_visible_child_name("processes")
        self.window.on_snapshot(self.snap)
        self._pump()
        self.assertEqual(len(pv.items), len(self.snap.processes))
        self.assertEqual(pv.store.get_n_items(), len(self.snap.processes))
        shown = pv.sort_model.get_n_items()
        kernel = sum(1 for p in self.snap.processes.values() if p.kernel)
        self.assertEqual(shown, len(self.snap.processes) - kernel)
        pv.set_show_kernel(True)
        self.assertEqual(pv.sort_model.get_n_items(), len(self.snap.processes))
        pv.set_show_kernel(False)
        # default sort is CPU descending
        first = pv.sort_model.get_item(0)
        self.assertGreaterEqual(first.cpu, pv.sort_model.get_item(1).cpu)
        pv.sort_by("memory", descending=True)
        self._pump()
        top = pv.sort_model.get_item(0)
        self.assertEqual(top.memory, max(p.rss for p in self.snap.processes.values() if not p.kernel))

    def test_search_filter(self):
        pv = self.window.process_view
        me = os.getpid()
        pv.set_search(str(me))
        self._pump()
        pids = {pv.sort_model.get_item(i).pid for i in range(pv.sort_model.get_n_items())}
        self.assertIn(me, pids)
        self.assertLess(len(pids), 5)
        pv.set_search("zzz-no-such-process-zzz")
        self.assertEqual(pv.sort_model.get_n_items(), 0)
        pv.set_search("")
        self.assertGreater(pv.sort_model.get_n_items(), 10)

    def test_dead_processes_are_removed_from_table(self):
        pv = self.window.process_view
        self.window.view_stack.set_visible_child_name("processes")
        child = subprocess.Popen(["sleep", "30"])
        try:
            snap = self.sampler.sample_once()
            self.window.on_snapshot(snap)
            self._pump()
            self.assertIn(child.pid, pv.items)
        finally:
            child.kill()
            child.wait()
        snap = self.sampler.sample_once()
        self.window.on_snapshot(snap)
        self._pump()
        self.assertNotIn(child.pid, pv.items)
        self.assertEqual(pv.store.get_n_items(), len(pv.items))

    def test_apps_and_gpu_views(self):
        av = self.window.apps_view
        self.window.view_stack.set_visible_child_name("apps")
        self.window.on_snapshot(self.snap)
        self.assertEqual(len(av.items), len(self.snap.apps))
        gv = self.window.gpu_view
        self.window.view_stack.set_visible_child_name("gpu")
        self.window.on_snapshot(self.snap)
        self.assertEqual(len(gv.cards), len(self.snap.gpu_infos))
        expected = sum(len(g.processes) for g in self.snap.gpus.values())
        self.assertEqual(len(gv.items), expected)

    def test_settings_change_propagates(self):
        self.settings.set("history_seconds", 30)
        self.assertEqual(self.sampler.history.capacity, self.settings.history_points)
        self.assertEqual(self.window.pages["cpu"].graph.points, self.settings.history_points)
        self.settings.set("interval_ms", 500)
        self.assertEqual(self.sampler.interval, 0.5)
        self.settings.set("show_kernel_threads", True)
        self.assertTrue(self.window.process_view.show_kernel)
        self.settings.set("show_kernel_threads", False)

    def test_disk_page_volume_buttons(self):
        from unittest import mock
        import pulse.ui.pages.disk as disk_mod
        from pulse.collectors.disk import VolumeInfo
        from pulse.ui.launch import disks_available
        pages = [p for k, p in self.window.pages.items() if k.startswith("disk.")]
        self.assertTrue(pages, "no disk pages were built")
        for page in pages:
            page.update(self.snap)  # only the visible page is updated by the window
            info = self.snap.disk_infos[page.name]
            self.assertEqual(page.disks_button.get_visible(), disks_available())
            actions = [(b.action, b.volume.device) for b in page.volume_buttons]
            for vol in info.volumes:
                if vol.mounted:
                    self.assertIn(("open", vol.device), actions)
                    self.assertEqual(("unmount", vol.device) in actions, not info.is_system and vol.mountpoint != "/")
                else:
                    self.assertIn(("mount", vol.device), actions)
                    self.assertNotIn(("open", vol.device), actions)
        page = pages[0]
        with mock.patch.object(disk_mod, "open_in_disks", return_value=None) as od, \
             mock.patch.object(self.window, "toast") as toast:
            page.disks_button.emit("clicked")
            od.assert_called_once_with(page.name)
            toast.assert_not_called()
        with mock.patch.object(disk_mod, "open_in_disks", return_value="GNOME Disks is not installed"), \
             mock.patch.object(self.window, "toast") as toast:
            page.disks_button.emit("clicked")
            toast.assert_called_once_with("GNOME Disks is not installed")

    def test_disk_page_mount_flow_with_fake_udisks(self):
        """Mount / unmount / open buttons drive a fake udisks client; errors become dialogs or toasts."""
        from unittest import mock
        import pulse.ui.pages.disk as disk_mod
        from pulse.collectors.disk import VolumeInfo

        class FakeUDisks:
            def __init__(self):
                self.calls = []
                self.mount_result = (None, "/run/media/me/Data")
                self.fix_result = (None, "")

            def mount(self, device, cb):
                self.calls.append(("mount", device))
                cb(*self.mount_result)

            def unmount(self, device, cb):
                self.calls.append(("unmount", device))
                cb(None, "")

            def clear_ntfs_dirty(self, device, cb):
                self.calls.append(("fix", device))
                cb(*self.fix_result)

        page = [p for k, p in self.window.pages.items() if k.startswith("disk.")][0]
        saved_vols, saved_key = page.volumes, list(page.volumes)
        fake = FakeUDisks()
        page.udisks = fake
        try:
            vols = [VolumeInfo("sdz1", "ntfs", "Data"), VolumeInfo("sdz2", "ext4", "", "/mnt/two")]
            page.volumes = None
            page._set_volumes(vols, is_system=False)
            by = {(b.action, b.volume.device): b for b in page.volume_buttons}
            self.assertEqual(set(by), {("mount", "sdz1"), ("open", "sdz2"), ("unmount", "sdz2")})
            self.assertEqual(by[("mount", "sdz1")].get_label(), "Mount Data")
            self.assertEqual(by[("open", "sdz2")].get_label(), "Open /mnt/two")
            # successful mount -> toast and rediscovery requested
            with mock.patch.object(self.window, "toast") as toast, \
                 mock.patch.object(self.sampler.disk, "request_discovery") as redisc, \
                 mock.patch.object(self.sampler, "request_sample") as resample:
                by[("mount", "sdz1")].emit("clicked")
                self.assertEqual(fake.calls[-1], ("mount", "sdz1"))
                toast.assert_called_once()
                self.assertIn("/run/media/me/Data", toast.call_args.args[0])
                redisc.assert_called_once()
                resample.assert_called_once()
            self.assertTrue(by[("mount", "sdz1")].get_sensitive())
            # unmount -> toast
            with mock.patch.object(self.window, "toast") as toast:
                by[("unmount", "sdz2")].emit("clicked")
                self.assertEqual(fake.calls[-1], ("unmount", "sdz2"))
                self.assertIn("Unmounted", toast.call_args.args[0])
            # open -> file manager hand-off with the mount point
            with mock.patch.object(disk_mod, "open_folder", return_value=None) as of:
                by[("open", "sdz2")].emit("clicked")
                self.assertEqual(of.call_args.args[0], "/mnt/two")
            # NTFS dirty-volume failure -> dialog offering the ntfsfix repair, which retries the mount
            fake.mount_result = ("Error mounting /dev/sdz1: wrong fs type, bad option, bad superblock on /dev/sdz1", "")
            page.last_dialog = None
            with mock.patch.object(disk_mod, "ntfsfix_available", return_value=True):
                by[("mount", "sdz1")].emit("clicked")
            dialog = page.last_dialog
            self.assertIsNotNone(dialog)
            self.assertIn("Could not mount Data", dialog.get_heading())
            self.assertIn("dirty", dialog.get_body())
            self.assertTrue(dialog.has_response("fix"))
            dialog.force_close()
            fake.mount_result = (None, "/run/media/me/Data")
            with mock.patch.object(self.window, "toast") as toast:
                page._on_mount_error_response(dialog, "fix", vols[0])
            self.assertEqual(fake.calls[-2:], [("fix", "sdz1"), ("mount", "sdz1")])
            self.assertIn("Mounted Data", toast.call_args.args[0])
            # a non-NTFS failure gets a plain dialog without the repair option
            vols2 = [VolumeInfo("sdz3", "ext4", "Photos")]
            page.volumes = None
            page._set_volumes(vols2, is_system=False)
            fake.mount_result = ("Error mounting /dev/sdz3: bad superblock", "")
            page.last_dialog = None
            page.volume_buttons[0].emit("clicked")
            self.assertFalse(page.last_dialog.has_response("fix"))
            page.last_dialog.force_close()
            # a cancelled password prompt is reported as a toast, not a crash
            fake.fix_result = ("ntfsfix failed: authentication was cancelled", "")
            with mock.patch.object(self.window, "toast") as toast:
                page._on_mount_error_response(None, "fix", vols[0])
            self.assertIn("cancelled", toast.call_args.args[0])
            self.assertTrue(all(b.get_sensitive() for b in page.volume_buttons))
        finally:
            page.udisks = disk_mod.UDisksClient()
            page.volumes = None
            page._set_volumes(self.snap.disk_infos[page.name].volumes, self.snap.disk_infos[page.name].is_system)

    def test_drives_tab_matches_snapshot(self):
        from pulse.ui.drives_view import totals_text, usage_level, volume_texts
        dv = self.window.drives_view
        self.window.activate_action("win.tab-drives", None)
        self.assertEqual(self.window.view_stack.get_visible_child_name(), "drives")
        self.window.on_snapshot(self.snap)
        self.assertEqual(list(dv.cards), list(self.snap.disk_infos))
        self.assertFalse(dv.empty.get_visible())
        self.assertEqual(dv.footer_label.get_label(), totals_text(self.snap.disk_infos))
        for name, info in self.snap.disk_infos.items():
            card = dv.cards[name]
            self.assertEqual(card.title.get_label(), info.model)
            self.assertIn(name, card.subtitle.get_label())
            self.assertEqual("System disk" in card.subtitle.get_label(), info.is_system)
            self.assertEqual(list(card.rows), [v.device for v in info.filesystems])
            for vol in info.filesystems:
                row = card.rows[vol.device]
                figure, meta, usage = volume_texts(vol)
                self.assertEqual(row.name.get_label(), vol.display_name)
                self.assertEqual(row.figure.get_label(), figure)
                self.assertEqual(row.meta.get_label(), meta)
                self.assertTrue(row.usage.get_label().endswith(usage))
                self.assertEqual(row.bar.get_visible(), vol.mounted)
                self.assertEqual(row.open_button.get_visible(), vol.mounted)
                if vol.mounted:
                    self.assertAlmostEqual(row.bar.fraction, vol.used_fraction)
                    self.assertEqual(row.level, usage_level(vol.used_fraction))
        root = next(v for info in self.snap.disk_infos.values() for v in info.filesystems if v.mountpoint == "/")
        st = os.statvfs("/")
        self.assertEqual(root.total, st.f_frsize * st.f_blocks)

    def test_drives_tab_follows_changes(self):
        """Synthetic drives: warning levels, unmounted volumes, drives and volumes coming and going."""
        from types import SimpleNamespace
        from unittest import mock
        import pulse.ui.drives_view as drives_mod
        from pulse.collectors.disk import DiskInfo, MountInfo, VolumeInfo
        from pulse.ui.graph import COLORS, hex_to_rgb
        gib = 1024 ** 3
        dv = self.window.drives_view
        full = VolumeInfo("sdy1", "ext4", "", "/mnt/full", 100 * gib, 100 * gib, 93 * gib, 2 * gib)
        tight = VolumeInfo("sdy2", "ext4", "Media", "/mnt/media", 100 * gib, 100 * gib, 92 * gib, 8 * gib)
        spare = VolumeInfo("sdy3", "exfat", "Spare", "", 50 * gib)
        infos = {
            "sdy": DiskInfo("sdy", "Test Disk", "SSD", 256 * gib, volumes=[full, tight, spare],
                            mounts=[MountInfo("/mnt/lvm", "/dev/mapper/vg-data", "xfs", 6 * gib, 3 * gib, 3 * gib, "dm-7")]),
            "sdz": DiskInfo("sdz", "Blank Stick", "Removable", 32 * gib, removable=True, usb=True),
        }
        try:
            dv.update(SimpleNamespace(disk_infos=infos))
            self.assertEqual(list(dv.cards), ["sdy", "sdz"])
            card = dv.cards["sdy"]
            self.assertEqual(card.capacity.get_label(), "256.0 GiB")
            self.assertEqual(card.subtitle.get_label(), "sdy · SSD")
            self.assertEqual(list(card.rows), ["sdy1", "sdy2", "sdy3", "dm-7"])
            self.assertEqual(dv.cards["sdz"].subtitle.get_label(), "sdz · Removable · USB")
            self.assertTrue(dv.cards["sdz"].empty.get_visible())
            self.assertFalse(dv.cards["sdz"].rows_box.get_visible())
            # critical: red bar, and the state is spelled out next to a warning icon rather than left to the colour
            row = card.rows["sdy1"]
            self.assertEqual((row.level, row.bar.color), ("critical", hex_to_rgb(COLORS["critical"])))
            self.assertAlmostEqual(row.bar.fraction, 93 / 95)
            self.assertEqual(row.figure.get_label(), "2.0 GiB free of 100.0 GiB")
            self.assertEqual(row.usage.get_label(), "Almost full · 93.0 GiB used · 98%")
            self.assertTrue(row.status_icon.get_visible())
            self.assertIn("5.0 GiB reserved for root", row.meta.get_label())
            row = card.rows["sdy2"]
            self.assertEqual((row.level, row.bar.color), ("warning", hex_to_rgb(COLORS["warning"])))
            self.assertEqual(row.usage.get_label(), "Getting full · 92.0 GiB used · 92%")
            self.assertEqual(row.name.get_label(), "Media")
            # not mounted: size only, no bar pretending to be 0% used, nothing to open
            row = card.rows["sdy3"]
            self.assertEqual((row.figure.get_label(), row.usage.get_label()), ("50.0 GiB", "Not mounted"))
            self.assertFalse(row.bar.get_visible())
            self.assertFalse(row.open_button.get_visible())
            self.assertFalse(row.status_icon.get_visible())
            # a filesystem on a mapped device is listed with the disk that holds it
            row = card.rows["dm-7"]
            self.assertEqual((row.name.get_label(), row.level), ("/mnt/lvm", "normal"))
            self.assertEqual(row.bar.color, hex_to_rgb(COLORS["disk"]))
            self.assertFalse(row.status_icon.get_visible())
            self.assertEqual(dv.footer_label.get_label(),
                             "2 drives · 288.0 GiB capacity · 188.0 GiB used · 13.0 GiB free · 1 volume not mounted")
            # open button -> file manager hand-off with the mount point; failures become a toast
            row = card.rows["sdy2"]
            with mock.patch.object(drives_mod, "open_folder", return_value=None) as of:
                row.open_button.emit("clicked")
                self.assertEqual(of.call_args.args[0], "/mnt/media")
            with mock.patch.object(drives_mod, "open_folder", return_value="Could not open /mnt/media"), \
                 mock.patch.object(self.window, "toast") as toast:
                row.open_button.emit("clicked")
                toast.assert_called_once_with("Could not open /mnt/media")
            # the spare volume gets mounted, one volume fills up further, a volume and a drive go away,
            # and a new drive sorts in front: widgets are reused, reordered and removed to match
            kept = card.rows["sdy2"]
            spare2 = VolumeInfo("sdy3", "exfat", "Spare", "/mnt/spare", 50 * gib, 50 * gib, 10 * gib, 40 * gib)
            tight2 = VolumeInfo("sdy2", "ext4", "Media", "/mnt/media", 100 * gib, 100 * gib, 95 * gib, 0)
            infos2 = {
                "sdx": DiskInfo("sdx", "New Disk", "HDD", 500 * gib),
                "sdy": DiskInfo("sdy", "Test Disk", "SSD", 256 * gib, volumes=[spare2, tight2]),
            }
            dv.update(SimpleNamespace(disk_infos=infos2))
            self.assertEqual(list(dv.cards), ["sdx", "sdy"])
            self.assertIs(dv.cards["sdy"], card)
            self.assertEqual(list(card.rows), ["sdy3", "sdy2"])
            self.assertIs(card.rows["sdy2"], kept)
            order = []
            child = dv.cards_box.get_first_child()
            while child is not None:
                if isinstance(child, drives_mod.DriveCard):
                    order.append(child.name)
                child = child.get_next_sibling()
            self.assertEqual(order, ["sdx", "sdy"])
            order = []
            child = card.rows_box.get_first_child()
            while child is not None:
                order.append(child.device)
                child = child.get_next_sibling()
            self.assertEqual(order, ["sdy3", "sdy2"])
            row = card.rows["sdy3"]
            self.assertTrue(row.bar.get_visible())
            self.assertTrue(row.open_button.get_visible())
            self.assertEqual(row.usage.get_label(), "10.0 GiB used · 20%")
            self.assertEqual((kept.level, kept.bar.fraction), ("critical", 1.0))
            self.assertEqual(kept.figure.get_label(), "0 B free of 100.0 GiB")
            # no drives at all
            dv.update(SimpleNamespace(disk_infos={}))
            self.assertEqual(dv.cards, {})
            self.assertTrue(dv.empty.get_visible())
        finally:
            dv.update(self.snap)
        self.assertEqual(list(dv.cards), list(self.snap.disk_infos))

    def test_drive_activity_button_and_refresh(self):
        from unittest import mock
        dv = self.window.drives_view
        self.window.view_stack.set_visible_child_name("drives")
        self.window.on_snapshot(self.snap)
        name = list(self.snap.disk_infos)[-1]
        dv.cards[name].activity_button.emit("clicked")
        self.assertEqual(self.window.view_stack.get_visible_child_name(), "performance")
        self.assertEqual(self.window.current_page_key, f"disk.{name}")
        # F5 re-reads mounts and free space instead of waiting for the periodic scan
        with mock.patch.object(self.sampler.disk, "request_discovery") as redisc, \
             mock.patch.object(self.sampler, "request_sample") as resample:
            self.window.activate_action("win.refresh", None)
            redisc.assert_called_once()
            resample.assert_called_once()

    def test_sorted_tables_add_rows_while_still_in_order(self):
        """Gtk.SortListModel merges added rows into the rows it holds, trusting that those are in order.

        A table that updates the values of its existing rows before adding the new ones makes that
        merge run on a stale order. GTK then scrambles the merge silently, or notices and logs
        "Comparison method violates its general contract", a critical that aborted the screenshot
        tour about one run in five. A signal emission hook runs before the sort model's own handler,
        so it sees the rows exactly as the merge will.
        """
        import random
        from types import SimpleNamespace
        from gi.repository import Gio, GObject
        from pulse.collectors.gpu import GpuProcess, GpuSample
        from pulse.collectors.processes import AppSample, ProcessSample
        from pulse.sampler import History
        from pulse.ui.apps_view import AppsView
        from pulse.ui.gpu_view import GpuView
        from pulse.ui.process_view import ProcessView

        rng = random.Random(7)
        scratch = self.Gtk.Window()  # fresh tables, so the window's own ones and its key capture stay as they are
        views = {"processes": ProcessView(self.settings, self.sampler.desktop, scratch), "apps": AppsView(scratch),
                 "gpu": GpuView(History(8), self.settings, scratch)}
        watched = [(name, v.sort_model.get_model(), v.sort_model) for name, v in views.items()]
        stale, checked = [], {name: 0 for name in views}
        state = {"tick": 0}

        def before_merge(model, _position, removed, added, *_rest):
            for name, source, sorted_model in watched:
                if model is not source or not added:
                    continue
                held = sorted_model.get_n_items() - added + removed  # the source already counts the new rows
                rows = [sorted_model.get_item(i) for i in range(held)]
                sorter = sorted_model.get_sorter()
                bad = sum(1 for a, b in zip(rows, rows[1:]) if sorter.compare(a, b) == self.Gtk.Ordering.LARGER)
                if held >= 2:
                    checked[name] += 1
                if bad:
                    stale.append(f"{name} tick {state['tick']}: {bad} of {held} rows out of order when {added} were added")
            return True

        procs: dict[int, ProcessSample] = {}
        next_pid = [10_000_000]  # above any real pid_max

        def spawn():
            next_pid[0] += 1
            pid = next_pid[0]
            procs[pid] = ProcessSample(pid=pid, name=f"churn{pid}", user="user", app_id=f"churn.app{pid}")

        hook = GObject.add_emission_hook(Gio.ListStore, "items-changed", before_merge)
        try:
            for _ in range(40):
                spawn()
            for tick in range(6):
                state["tick"] = tick
                for pid in rng.sample(sorted(procs), 2 if tick else 0):
                    del procs[pid]
                for _ in range(3 if tick else 0):
                    spawn()
                for p in procs.values():  # every reading moves, so the old order no longer holds
                    p.cpu = rng.random() * 0.1
                    p.rss = rng.randrange(1, 1 << 32)
                apps = {p.app_id: AppSample(p.app_id, p.app_id, None, [p.pid], p.cpu, p.rss) for p in procs.values()}
                gpu = GpuSample("gpu0", 0.0, util=0.5, processes={
                    pid: GpuProcess(pid, "Graphics", gpu_util=rng.random(), vram=rng.randrange(1, 1 << 32))
                    for pid in procs if pid % 2 == 0})
                snap = SimpleNamespace(processes=dict(procs), apps=apps, gpus={"gpu0": gpu}, gpu_infos={})
                for view in views.values():
                    view.update(snap)
                # whatever happened on the way, each update must end sorted and complete
                for name, view in views.items():
                    sm = view.sort_model
                    rows = [sm.get_item(i) for i in range(sm.get_n_items())]
                    self.assertFalse(any(sm.get_sorter().compare(a, b) == self.Gtk.Ordering.LARGER
                                         for a, b in zip(rows, rows[1:])), f"{name} unsorted after tick {tick}")
                    self.assertEqual(len(rows), len(view.items), name)
        finally:
            GObject.remove_emission_hook(Gio.ListStore, "items-changed", hook)
            scratch.destroy()
        self.assertFalse(stale, "rows were merged into a stale sort order:\n" + "\n".join(stale))
        for name, n in checked.items():
            self.assertGreaterEqual(n, 5, f"{name}: the hook saw too few additions for this test to mean anything")

    def test_end_process_dialog_cancel(self):
        """Opening the confirmation and cancelling must not signal anything."""
        import signal
        pv = self.window.process_view
        child = subprocess.Popen(["sleep", "30"])
        try:
            pv.signal_pid(child.pid, "sleep", signal.SIGTERM)
            dialog = pv.last_dialog
            self.assertIsNotNone(dialog)
            dialog.emit("response", "cancel")
            self._pump()
            self.assertIsNone(child.poll(), "process must still be alive after cancel")
            pv.signal_pid(child.pid, "sleep", signal.SIGTERM, confirm=False)
            child.wait(timeout=5)
            self.assertEqual(child.returncode, -signal.SIGTERM)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


if __name__ == "__main__":
    unittest.main()
