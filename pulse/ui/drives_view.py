"""Drives tab: every physical drive with its capacity, and how full each of its volumes is."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from ..util import fmt_bytes, fmt_percent  # noqa: E402
from .graph import COLORS, UsageBar  # noqa: E402
from .launch import open_folder  # noqa: E402
from .widgets import label  # noqa: E402

WARNING_AT = 0.90    # share of usable space taken: the bar turns amber
CRITICAL_AT = 0.95   # ... and red

# Partitions that hold something other than a filesystem you can mount and browse.
MEMBER_TYPES = {
    "swap": "Swap space",
    "crypto_LUKS": "Encrypted container",
    "LVM2_member": "LVM physical volume",
    "linux_raid_member": "RAID member",
    "zfs_member": "ZFS pool member",
}
LEVELS = {
    "normal": (COLORS["disk"], ""),
    "warning": (COLORS["warning"], "Getting full"),
    "critical": (COLORS["critical"], "Almost full"),
}


def fmt_capacity(n: float) -> str:
    """Two decimals from a tebibyte up, where one decimal would hide 100 GiB."""
    return fmt_bytes(n, 2 if abs(n) >= 1024 ** 4 else 1)


def usage_level(fraction: float | None) -> str:
    if fraction is None or fraction < WARNING_AT:
        return "normal"
    return "critical" if fraction >= CRITICAL_AT else "warning"


def drive_subtitle(info) -> str:
    parts = [info.name, info.kind]
    if info.usb:
        parts.append("USB")
    if info.is_system:
        parts.append("System disk")
    return " · ".join(parts)


def drive_icon(info) -> str:
    if info.usb:
        return "drive-harddisk-usb-symbolic"
    if info.removable or info.kind == "eMMC / SD":
        return "drive-removable-media-symbolic"
    if info.kind in ("NVMe", "SSD"):
        return "drive-harddisk-solidstate-symbolic"
    return "drive-harddisk-symbolic"


def volume_texts(vol) -> tuple[str, str, str]:
    """(headline figure, identity line, usage line) for one volume row."""
    # the name already shows one of label / mount point / device; list the others
    meta = [vol.fstype] if vol.display_name == vol.device else [vol.device, vol.fstype]
    if vol.mounted and vol.mountpoint != vol.display_name:
        meta.append(vol.mountpoint)
    fraction = vol.used_fraction
    if fraction is None:
        return fmt_capacity(vol.capacity), " · ".join(meta), MEMBER_TYPES.get(vol.fstype, "Not mounted")
    if vol.reserved >= vol.total * 0.01:
        meta.append(f"{fmt_capacity(vol.reserved)} reserved for root")
    figure = f"{fmt_capacity(vol.free)} free of {fmt_capacity(vol.total)}"
    return figure, " · ".join(meta), f"{fmt_capacity(vol.used)} used · {fmt_percent(fraction)}"


def totals_text(infos) -> str:
    """Footer line: capacity of every drive, and usage summed over the mounted volumes."""
    drives = list(infos.values())
    volumes = [v for d in drives for v in d.filesystems]
    mounted = [v for v in volumes if v.used_fraction is not None]
    idle = sum(1 for v in volumes if not v.mounted and v.fstype not in MEMBER_TYPES)
    parts = [f"{len(drives)} drive{'' if len(drives) == 1 else 's'}",
             f"{fmt_capacity(sum(d.capacity for d in drives))} capacity"]
    if mounted:
        parts.append(f"{fmt_capacity(sum(v.used for v in mounted))} used")
        parts.append(f"{fmt_capacity(sum(v.free for v in mounted))} free")
    if idle:
        parts.append(f"{idle} volume{'' if idle == 1 else 's'} not mounted")
    return " · ".join(parts)


def _set(lbl: Gtk.Label, text: str) -> None:
    if lbl.get_label() != text:
        lbl.set_label(text)


def _sync_children(box: Gtk.Box, wanted: list, current: dict, make) -> None:
    """Make `box` hold one widget per key in `wanted`, in that order, reusing the ones in `current`.
    `current` ends up in the same order, so callers can compare key lists to detect a change."""
    for key in [k for k in current if k not in wanted]:
        box.remove(current.pop(key))
    ordered = {}
    previous = None
    for key in wanted:
        child = current.get(key)
        if child is None:
            child = make(key)
            box.append(child)
        box.reorder_child_after(child, previous)
        ordered[key] = previous = child
    current.clear()
    current.update(ordered)


class VolumeRow(Gtk.Box):
    """Name and free space, a usage bar, then the device details and how much is used."""

    def __init__(self, device: str, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.device = device
        self.window = window
        self.mountpoint = ""
        # Actions sit next to the name, so the figures on the right line up down the whole card.
        top = Gtk.Box(spacing=6)
        top.set_size_request(-1, 34)  # same height with or without the button
        self.name = label("", ["heading"], ellipsize=True)
        top.append(self.name)
        self.open_button = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        self.open_button.add_css_class("flat")
        self.open_button.connect("clicked", self._on_open)
        top.append(self.open_button)
        self.figure = label("", ["numeric"], xalign=1.0, ellipsize=True)
        self.figure.set_hexpand(True)
        top.append(self.figure)
        self.append(top)
        self.bar = UsageBar()
        self.append(self.bar)
        bottom = Gtk.Box(spacing=12)
        self.meta = label("", ["caption", "dim-label"], ellipsize=True)
        self.meta.set_hexpand(True)
        bottom.append(self.meta)
        self.status_icon = Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=14)
        bottom.append(self.status_icon)
        self.usage = label("", ["caption", "numeric"], xalign=1.0, ellipsize=True)
        bottom.append(self.usage)
        self.append(bottom)

    def update(self, vol) -> None:
        self.mountpoint = vol.mountpoint
        fraction = vol.used_fraction
        level = usage_level(fraction)
        color, status = LEVELS[level]
        figure, meta, usage = volume_texts(vol)
        _set(self.name, vol.display_name)
        _set(self.figure, figure)
        _set(self.meta, meta)
        _set(self.usage, f"{status} · {usage}" if status else usage)
        self.level = level
        self.status_icon.set_visible(bool(status))
        # An unmounted volume gets no bar: its usage is unknown, and an empty bar would read as 0% used.
        self.bar.set_visible(fraction is not None)
        self.bar.set_value(fraction or 0.0, color, f"{vol.display_name}: {usage}, {figure}" if fraction is not None else "")
        self.open_button.set_visible(vol.mounted)
        self.open_button.set_tooltip_text(f"Browse {vol.mountpoint} in the file manager" if vol.mounted else None)

    def _on_open(self, *_args) -> None:
        if not self.mountpoint:
            return
        err = open_folder(self.mountpoint, self.window if isinstance(self.window, Gtk.Window) else None)
        if err:
            self.window.toast(err)


class DriveCard(Gtk.Box):
    """One physical drive: model and capacity on top, a row per volume underneath."""

    def __init__(self, name: str, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.add_css_class("drive-card")
        self.name = name
        self.window = window
        self.rows: dict[str, VolumeRow] = {}
        top = Gtk.Box(spacing=12)
        self.icon = Gtk.Image(pixel_size=32, valign=Gtk.Align.CENTER)
        top.append(self.icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        self.title = label("", ["title-4"], ellipsize=True)
        self.subtitle = label("", ["caption", "dim-label"], ellipsize=True)
        text.append(self.title)
        text.append(self.subtitle)
        top.append(text)
        self.activity_button = Gtk.Button(icon_name="utilities-system-monitor-symbolic", valign=Gtk.Align.CENTER)
        self.activity_button.add_css_class("flat")
        self.activity_button.set_tooltip_text("Show this drive's activity in the Performance tab")
        self.activity_button.connect("clicked", lambda *_: self.window.show_drive_activity(self.name))
        top.append(self.activity_button)
        capacity = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        capacity.set_hexpand(True)
        capacity.append(label("Capacity", ["caption", "dim-label"], xalign=1.0))
        self.capacity = label("", ["title-3", "numeric"], xalign=1.0)
        capacity.append(self.capacity)
        top.append(capacity)
        self.append(top)
        self.rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.append(self.rows_box)
        self.empty = label("No filesystem found on this drive.", ["dim-label"])
        self.append(self.empty)

    def update(self, info) -> None:
        self.icon.set_from_icon_name(drive_icon(info))
        _set(self.title, info.model)
        _set(self.subtitle, drive_subtitle(info))
        _set(self.capacity, fmt_capacity(info.capacity))
        volumes = {v.device: v for v in info.filesystems}
        if list(volumes) != list(self.rows):
            _sync_children(self.rows_box, list(volumes), self.rows, lambda device: VolumeRow(device, self.window))
        for device, vol in volumes.items():
            self.rows[device].update(vol)
        self.rows_box.set_visible(bool(volumes))
        self.empty.set_visible(not volumes)


class DrivesView(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.cards: dict[str, DriveCard] = {}
        self.cards_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.cards_box.add_css_class("page")
        self.empty = label("No drives found.", ["dim-label"])
        self.empty.set_visible(False)
        self.cards_box.append(self.empty)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_child(self.cards_box)
        sw.set_vexpand(True)
        self.append(sw)
        footer = Gtk.Box()
        footer.add_css_class("footer-bar")
        self.footer_label = label("", ["caption", "dim-label"], ellipsize=True)
        footer.append(self.footer_label)
        self.append(footer)

    def update(self, snap) -> None:
        infos = snap.disk_infos
        if list(infos) != list(self.cards):
            _sync_children(self.cards_box, list(infos), self.cards, lambda name: DriveCard(name, self.window))
        for name, info in infos.items():
            self.cards[name].update(info)
        self.empty.set_visible(not infos)
        _set(self.footer_label, totals_text(infos))
