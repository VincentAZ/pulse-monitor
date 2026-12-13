"""Native Pulse view. Rendering and job ownership stay in ComfyUI."""
import json
import os
from pathlib import Path
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from gi.repository import Gtk, GLib, Pango

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pulse"
WORKER = (CONFIG / "routing-worker").is_file()
ENABLED = WORKER or (CONFIG / "routing-enabled").is_file() or (
    Path.home() / ".local/share/gpu4090/open-router").is_file()
BASE = "http://127.0.0.1:8191" if WORKER else "http://127.0.0.1:8188"
LINKS = (("4090 ComfyUI", "http://127.0.0.1:8188"),) if WORKER else (
    ("ComfyUI", BASE), ("4090 only", "http://127.0.0.1:8190"))

MODES = {
    "auto": ("Automatic", "Choose by model compatibility, memory, queue depth and previous timings."),
    "local": ("Blackwell", "Keep ordinary workflows on the Blackwell."),
    "worker": ("Prefer 4090", "Send supported image workflows to the 4090. Other jobs stay local."),
    "split": ("Split stages", "Send supported text encoding and small VAE decodes to the 4090. Sample locally."),
}
PLACEMENT = {"worker": "RTX 4090", "local": "Blackwell", "split": "Both GPUs"}

def api(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = Request(BASE + "/duo/" + path, data=data,
                  headers={"Content-Type": "application/json", "X-Duo": "1"})
    with build_opener(ProxyHandler({})).open(req, timeout=26 if path == "release" else 4) as response:
        return json.load(response)

def box(vertical=False, gap=8):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=gap)

def label(text="", style=None, grow=False):
    widget = Gtk.Label(label=text, xalign=0, hexpand=grow)
    widget.set_ellipsize(Pango.EllipsizeMode.END)
    if style:
        widget.add_css_class(style)
    return widget

def button(title, callback):
    b = Gtk.Button(label=title, valign=Gtk.Align.CENTER)
    b.connect("clicked", lambda *_: callback())
    return b

def inset(widget, px):
    widget.set_margin_start(px)
    widget.set_margin_end(px)
    widget.set_margin_top(px)
    widget.set_margin_bottom(px)

def size(mib):
    return f"{mib / 1024:.1f} GiB"

class Card(Gtk.Box):
    def __init__(self, title, callback):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.add_css_class("card")
        content = box(True, 9)
        inset(content, 16)
        self.append(content)
        heading = box()
        self.state = label("", "dim-label")
        heading.append(label(title, "heading", True))
        heading.append(self.state)
        content.append(heading)
        self.activity = label("", "title-2")
        self.meter = Gtk.ProgressBar()
        self.memory = label()
        self.detail = label("", "dim-label")
        for item in (self.activity, self.memory, self.meter, self.detail):
            content.append(item)
        row = box()
        self.parts = label("", "dim-label", True)
        self.release = button("Free ComfyUI VRAM", callback)
        self.release.set_tooltip_text("Unload idle models and clear ComfyUI’s working cache. Files and other apps are untouched. The next job may take longer.")
        row.append(self.parts)
        row.append(self.release)
        content.append(row)
        self.update({})

    def update(self, data):
        online = "free" in data
        self.meter.set_visible(online)
        if not online:
            self.release.set_sensitive(False)
            self.parts.set_label("")
            self.state.set_label("Offline")
            self.activity.set_label("Unavailable")
            self.memory.set_label("Waiting for connection")
            self.detail.set_label("")
            return
        count = data.get("jobs", data.get("running", 0) + data.get("queued", 0))
        n = data.get("components")
        parts = ("No models loaded" if not n else f"{n} model component" + ("s" if n != 1 else "")) if n is not None else ""
        self.parts.set_label("Releasing…" if data.get("releasing") else parts)
        self.release.set_sensitive(not count and n is not None and not data.get("releasing"))
        self.state.set_label(f"{count} active or queued" if count else "Queue idle")
        self.activity.set_label(f"{data.get('load', '—')}% GPU load" if 'load' in data else 'Reading GPU load…')
        used = data["total"] - data["free"]
        self.memory.set_label(f"{size(used)} used   ·   {size(data['free'])} free")
        self.meter.set_fraction(used / data["total"])
        own = f"   ·   ComfyUI holds {size(data['comfy'])}" if "comfy" in data else ""
        self.detail.set_label(f"{size(data['total'])} usable VRAM{own}")
        self.detail.set_tooltip_text(self.detail.get_label())

class RoutingView(Gtk.ScrolledWindow):
    def __init__(self, window):
        super().__init__(hexpand=True, vexpand=True)
        self.window = window
        self.busy = False
        self.last = None
        self.timer = None
        body = box(True, 14)
        inset(body, 22)
        self.set_child(body)
        top = box()
        self.status = label("Connecting…", "dim-label", True)
        top.append(self.status)
        for text, url in LINKS:
            top.append(Gtk.LinkButton(uri=url, label=text))
        body.append(top)
        self.cards = box(False, 14)
        self.cards.set_homogeneous(True)
        self.local = Card("RTX PRO 6000", lambda: self.request("release", {"target": "local"}))
        self.remote = Card("RTX 4090", lambda: self.request("release", {"target": "worker"}))
        self.cards.append(self.local)
        self.cards.append(self.remote)
        body.append(self.cards)
        modes = box()
        modes.append(label("New jobs", "title-4", True))
        self.buttons = {}
        for key, (name, hint) in MODES.items():
            b = button(name, lambda key=key: self.request("mode", {"mode": key}))
            b.set_tooltip_text(hint)
            self.buttons[key] = b
            modes.append(b)
        body.append(modes)
        self.hint = label("", "dim-label")
        self.hint.set_wrap(True)
        self.hint.set_ellipsize(Pango.EllipsizeMode.NONE)
        body.append(self.hint)
        bar = box()
        bar.append(label("Recent jobs", "title-4", True))
        self.restore = button("Restore results", lambda: self.request("results", {"action": "restore"}))
        self.clear = button("Clear results", lambda: self.request("results", {"action": "clear"}))
        self.clear.set_tooltip_text("Hide finished jobs on both dashboards. Keep files and routing statistics.")
        self.restore.set_visible(False)
        bar.append(self.restore)
        bar.append(self.clear)
        body.append(bar)
        self.jobs = box(True, 0)
        self.jobs.add_css_class("card")
        body.append(self.jobs)
        footer = label("ComfyUI may keep models in VRAM while idle. Clearing results keeps your files.", "dim-label")
        body.append(footer)
        self.enable_controls(False)
        self.connect("map", self.on_map)
        self.connect("unmap", self.on_unmap)

    def on_map(self, *_):
        self.request()
        if not self.timer:
            self.timer = GLib.timeout_add_seconds(3, self.request)

    def on_unmap(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def enable_controls(self, enabled):
        for b in (*self.buttons.values(), self.clear, self.restore):
            b.set_sensitive(enabled)

    def request(self, path=None, payload=None):
        if self.busy:
            if path:
                GLib.timeout_add(150, lambda: (self.request(path, payload), False)[1])
            return True
        self.busy = True
        if path:
            self.enable_controls(False)
            self.local.release.set_sensitive(False)
            self.remote.release.set_sensitive(False)
            if path == "release":
                self.status.set_label("Releasing idle ComfyUI memory…")
        def work():
            notice = None
            if path:
                try:
                    reply = api(path, payload)
                    if path == "release":
                        gpu = "4090" if payload["target"] == "worker" else "Blackwell"
                        mib = reply.get("released")
                        if mib is None:
                            msg = "Cleanup requested. Check VRAM after refresh."
                        elif mib < 1:
                            msg = "No additional ComfyUI memory released."
                        else:
                            msg = "Released " + (size(mib) if mib >= 1024 else f"{mib} MiB") + "."
                        notice = f"{gpu} · {msg}"
                except HTTPError as exc:
                    notice = "ComfyUI is busy. Try again when idle." if exc.code == 409 else "Could not confirm your change."
                except Exception:
                    notice = "Could not confirm your change."
            try:
                result = api("status")
            except Exception:
                result = None
            GLib.idle_add(self.render, result, path, notice)
        threading.Thread(target=work, daemon=True).start()
        return True

    def render(self, d, path=None, notice=None):
        self.busy = False
        self.enable_controls(bool(d))
        if not d:
            self.status.set_label("Router offline · Retrying…")
            self.local.update({})
            self.remote.update({})
            self.hint.set_label("Waiting for the workstation routing connection." if WORKER
                                else "Open GPU Routing to start ComfyUI.")
            if path:
                self.window.toast("Could not confirm your change.")
            return False
        self.status.set_label("Updated " + time.strftime("%X"))
        self.local.update(d["local"])
        self.remote.update(d["remote"])
        if d.get("routed"):
            self.remote.release.set_sensitive(False)
        if notice:
            self.window.toast(notice)
        for key, b in self.buttons.items():
            (b.add_css_class if key == d["mode"] else b.remove_css_class)("suggested-action")
        self.hint.set_label(MODES[d["mode"]][1])
        self.restore.set_visible(bool(d.get("hidden")))
        self.clear.set_sensitive(any(r[0][6] not in ("queued", "running") for r in d["runs"]))
        if path == "results" and not notice:
            self.window.toast("Finished jobs hidden. Your files are unchanged." if d.get("hidden") else "Results restored.")
        if self.last == d["runs"]:
            return False
        self.last = d["runs"]
        while self.jobs.get_first_child():
            self.jobs.remove(self.jobs.get_first_child())
        if not self.last:
            empty = label("No recent jobs to show.", "dim-label")
            inset(empty, 16)
            self.jobs.append(empty)
        for (jid, model, place, why, when, seconds, status), events in self.last:
            if self.jobs.get_first_child():
                self.jobs.append(Gtk.Separator())
            row = box(True, 4)
            inset(row, 12)
            title = box(False, 18)
            title.append(label(time.strftime("%H:%M:%S", time.localtime(when)), "dim-label"))
            title.append(label(model, "heading", True))
            title.append(label(PLACEMENT.get(place, place), "heading"))
            title.append(label(status.capitalize(), "success" if status == "success" else "dim-label"))
            title.append(label("—" if seconds is None else f"{seconds:.2f} s"))
            row.append(title)
            notes = [why] + [f"{task} · " + (f"4090 · {n/1048576:.2f} MiB" if ok else "local fallback")
                             for task, duration, n, ok in events]
            for note in notes:
                row.append(label(note, "dim-label"))
            row.set_tooltip_text(jid + "\n" + "\n".join(notes))
            self.jobs.append(row)
        return False
