"""slimcode.gui - one window, no dialogs, its own look.

Left sidebar: Projects / Files / Map. Main area: Chat tab + code tabs per project.
Bottom of the chat: model chip, thinking level, toggles. Settings is a page, not a popup.
"""
import base64
import math
import re
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource  # noqa: E402
    GtkSource.init()
    HAS_SOURCE = True
except Exception:
    HAS_SOURCE = False

from .core import (COMMANDS, IGNORE, IMG_MIME, THINK_LEVELS, Config, Session,  # noqa: E402
                   build_graph, format_output_message, is_trusted, list_projects, needs_root,
                   new_project, risk_note, run_command, suggest, trust_prefix)
from .themes import ORDER, THEMES, build_css  # noqa: E402

APP_ID = "dev.slimcode.App"


# ====================================================================== tiny helpers
def ui(fn, *args):
    """Run fn(*args) on the GTK main thread."""
    def run():
        fn(*args)
        return False
    GLib.idle_add(run)


def clear(box):
    while (c := box.get_first_child()):
        box.remove(c)


def lbl(text="", css=(), **kw):
    kw.setdefault("xalign", 0)
    w = Gtk.Label(label=text, **kw)
    for c in css:
        w.add_css_class(c)
    return w


def btn(text, cb=None, css=(), tip=None, **kw):
    b = Gtk.Button(label=text, **kw)
    for c in css:
        b.add_css_class(c)
    if tip:
        b.set_tooltip_text(tip)
    if cb:
        b.connect("clicked", lambda *_: cb())
    return b


def vbox(spacing=0, css=(), **kw):
    b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **kw)
    for c in css:
        b.add_css_class(c)
    return b


def hbox(spacing=0, css=(), **kw):
    b = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing, **kw)
    for c in css:
        b.add_css_class(c)
    return b


def set_on(widget, on):
    (widget.add_css_class if on else widget.remove_css_class)("on")


def text_body(text, wrap=True):
    return Gtk.Label(label=text, xalign=0, selectable=True, wrap=wrap,
                     wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=100)


def collapsible(title, body, expanded=False, extras=(), css="codeblock"):
    """Header row that folds the body away - code and diffs in chat start collapsed so they take no room."""
    card = vbox(0, css=[css])
    rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=expanded, child=body)
    arrow = lbl("▾" if expanded else "▸", ["dim"])
    inner = hbox(8)
    inner.append(arrow)
    inner.append(lbl(title, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
    head_btn = Gtk.Button(hexpand=True)
    head_btn.add_css_class("rowbtn")
    head_btn.set_child(inner)

    def toggle():
        v = not rev.get_reveal_child()
        rev.set_reveal_child(v)
        arrow.set_text("▾" if v else "▸")
    head_btn.connect("clicked", lambda *_: toggle())
    head = hbox(4)
    head.append(head_btn)
    for e in extras:
        head.append(e)
    card.append(head)
    card.append(rev)
    return card


# ====================================================================== sidebar panels
class FilesPanel(Gtk.Box):
    """Collapsible project tree. Click a file to open it in a tab, click the dot to add it to the context."""

    def __init__(self, page):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.page, self.open_dirs = page, set()
        head = hbox(4)
        head.append(lbl(page.root.name, ["bold"], hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        head.append(btn("⟳", self.refresh, ["chip"], "Refresh"))
        head.append(btn("⊟", self.collapse, ["chip"], "Collapse all"))
        self.rows = vbox()
        self.append(head)
        self.append(Gtk.ScrolledWindow(vexpand=True, child=self.rows, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.refresh()

    def collapse(self):
        self.open_dirs.clear()
        self.refresh()

    def refresh(self):
        clear(self.rows)
        self._walk("", 0)

    def _walk(self, rel, depth):
        try:
            entries = sorted((self.page.root / rel).iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            return
        for p in entries[:400]:
            if p.name.startswith(".") or p.name in IGNORE:
                continue
            r = f"{rel}/{p.name}" if rel else p.name
            self._row(p.name, r, depth, p.is_dir())
            if p.is_dir() and r in self.open_dirs:
                self._walk(r, depth + 1)

    def _row(self, name, rel, depth, is_dir):
        h = hbox()
        b = Gtk.Button(hexpand=True)
        b.add_css_class("rowbtn")
        inner = hbox(6, margin_start=depth * 14)
        glyph = ("▾" if rel in self.open_dirs else "▸") if is_dir else "·"
        inner.append(lbl(glyph, ["dim"]))
        inner.append(lbl(name, ellipsize=Pango.EllipsizeMode.END))
        b.set_child(inner)
        if is_dir:
            b.connect("clicked", lambda *_: self._toggle(rel))
        else:
            b.connect("clicked", lambda *_: self.page.open_file(rel))
        h.append(b)
        if not is_dir:
            dot = Gtk.Button(label="●", tooltip_text="In context - sent with every prompt")
            dot.add_css_class("ctxdot")
            set_on(dot, rel in self.page.session.files)
            dot.connect("clicked", lambda *_: self.page.toggle_ctx(rel))
            h.append(dot)
        self.rows.append(h)

    def _toggle(self, rel):
        self.open_dirs.symmetric_difference_update({rel})
        self.refresh()


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


EXTRA_COLORS = ["#c678dd", "#e5c07b", "#56b6c2", "#98c379", "#e06c75", "#61afef"]


class Web(Gtk.DrawingArea):
    """The project as a spiderweb: files are nodes, imports are strands. Click a node to open the file."""

    def __init__(self, page):
        super().__init__(hexpand=True, vexpand=True)
        self.set_size_request(120, 160)
        self.page = page
        self.nodes, self.edges, self.adj, self.dirs = [], [], [], []
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self.auto_fit, self.hover, self.drag, self.timer, self.ticks = True, -1, None, 0, 0
        self.mx = self.my = 0.0
        self.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._dbegin)
        drag.connect("drag-update", self._dupdate)
        drag.connect("drag-end", self._dend)
        self.add_controller(drag)
        sc = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        sc.connect("scroll", self._scroll)
        self.add_controller(sc)
        mo = Gtk.EventControllerMotion()
        mo.connect("motion", self._motion)
        mo.connect("leave", lambda *_: self._set_hover(-1))
        self.add_controller(mo)
        self.connect("destroy", lambda *_: self._stop())

    # ---- data + physics
    def set_graph(self, g):
        n = len(g["nodes"])
        self.nodes = []
        for i, nd in enumerate(g["nodes"]):
            ang, rad = i * 2.399963, 40.0 * math.sqrt(i + 1)      # sunflower spiral start: even and deterministic
            self.nodes.append(dict(id=nd["id"], x=math.cos(ang) * rad, y=math.sin(ang) * rad, vx=0.0, vy=0.0,
                                   size=nd["size"], syms=nd["syms"], dir=nd["dir"], pinned=False, r=5.0))
        self.edges = g["edges"]
        self.adj = [[] for _ in range(n)]
        for a, b in self.edges:
            self.adj[a].append(b)
            self.adj[b].append(a)
        self.dirs = sorted({nd["dir"] for nd in self.nodes})
        for i, nd in enumerate(self.nodes):
            nd["r"] = min(15.0, 4.0 + math.sqrt(nd["size"] / 2500.0) + 0.7 * len(self.adj[i]))
        self.auto_fit, self.ticks, self.hover = True, 0, -1
        self._start()
        self.queue_draw()

    def _start(self):
        if not self.timer:
            self.timer = GLib.timeout_add(33, self._tick)

    def _stop(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def _tick(self):
        if not self.nodes:
            self.timer = 0
            return False
        speed = 0.0
        for _ in range(2 if len(self.nodes) <= 90 else 1):
            speed = self._step()
        self.ticks += 1
        if self.auto_fit and self.ticks % 4 == 0:
            self._fit()
        self.queue_draw()
        if self.ticks > 420 or (self.ticks > 60 and speed < 0.03):
            if self.auto_fit:
                self._fit()
            self.timer = 0
            return False
        return True

    def _step(self):
        nodes, n = self.nodes, len(self.nodes)
        fx, fy = [0.0] * n, [0.0] * n
        for i in range(n):
            ax, ay = nodes[i]["x"], nodes[i]["y"]
            for j in range(i + 1, n):
                dx, dy = ax - nodes[j]["x"], ay - nodes[j]["y"]
                d2 = dx * dx + dy * dy + 0.5
                if d2 > 160000:
                    continue
                k = 2200.0 / (d2 * math.sqrt(d2))
                fx[i] += dx * k
                fy[i] += dy * k
                fx[j] -= dx * k
                fy[j] -= dy * k
        for a, b in self.edges:
            dx, dy = nodes[b]["x"] - nodes[a]["x"], nodes[b]["y"] - nodes[a]["y"]
            d = math.sqrt(dx * dx + dy * dy) + 0.01
            f = 0.035 * (d - 55.0) / d
            fx[a] += dx * f
            fy[a] += dy * f
            fx[b] -= dx * f
            fy[b] -= dy * f
        total = 0.0
        for i, nd in enumerate(nodes):
            if nd["pinned"]:
                nd["vx"] = nd["vy"] = 0.0
                continue
            vx = (nd["vx"] + fx[i] - 0.010 * nd["x"]) * 0.80
            vy = (nd["vy"] + fy[i] - 0.010 * nd["y"]) * 0.80
            sp = math.hypot(vx, vy)
            if sp > 12:
                vx, vy = vx * 12 / sp, vy * 12 / sp
            nd["vx"], nd["vy"] = vx, vy
            nd["x"] += vx
            nd["y"] += vy
            total += sp
        return total / max(n, 1)

    def fit(self):
        self.auto_fit = True
        self._fit()
        self.queue_draw()

    def _fit(self):
        w, h = self.get_width(), self.get_height()
        if not self.nodes or w < 20 or h < 20:
            return
        xs, ys = [nd["x"] for nd in self.nodes], [nd["y"] for nd in self.nodes]
        bw, bh = max(max(xs) - min(xs), 1.0), max(max(ys) - min(ys), 1.0)
        self.scale = max(0.1, min((w - 70) / bw, (h - 70) / bh, 2.5))
        self.ox = w / 2 - (max(xs) + min(xs)) / 2 * self.scale
        self.oy = h / 2 - (max(ys) + min(ys)) / 2 * self.scale

    # ---- drawing
    def _draw(self, area, cr, w, h):
        t = self.page.win.theme
        fg, acc = _rgb(t["fg"]), _rgb(t["accent"])
        if not self.nodes:
            cr.set_source_rgba(*fg, 0.5)
            cr.set_font_size(13)
            cr.move_to(w / 2 - 60, h / 2)
            cr.show_text("No code files yet")
            return
        sc, ox, oy, nodes = self.scale, self.ox, self.oy, self.nodes
        # the web itself: faint rings and spokes around the middle of the project
        cx = ox + sum(n["x"] for n in nodes) / len(nodes) * sc
        cy = oy + sum(n["y"] for n in nodes) / len(nodes) * sc
        maxr, step = math.hypot(w, h), max(40.0 * sc, 24.0)
        cr.set_line_width(0.7)
        cr.set_source_rgba(*fg, 0.06)
        for k in range(1, min(16, int(maxr / step) + 1)):
            cr.new_sub_path()
            cr.arc(cx, cy, k * step, 0, 2 * math.pi)
        cr.stroke()
        for k in range(14):
            ang = k * math.pi / 7
            cr.move_to(cx, cy)
            cr.line_to(cx + math.cos(ang) * maxr, cy + math.sin(ang) * maxr)
        cr.stroke()

        hov = self.hover
        near = (set(self.adj[hov]) | {hov}) if 0 <= hov < len(nodes) else None
        cr.set_line_width(0.9)
        cr.set_source_rgba(*fg, 0.22 if near is None else 0.08)
        for a, b in self.edges:
            cr.move_to(ox + nodes[a]["x"] * sc, oy + nodes[a]["y"] * sc)
            cr.line_to(ox + nodes[b]["x"] * sc, oy + nodes[b]["y"] * sc)
        cr.stroke()
        if near is not None:
            cr.set_line_width(1.8)
            cr.set_source_rgba(*acc, 0.95)
            for b in self.adj[hov]:
                cr.move_to(ox + nodes[hov]["x"] * sc, oy + nodes[hov]["y"] * sc)
                cr.line_to(ox + nodes[b]["x"] * sc, oy + nodes[b]["y"] * sc)
            cr.stroke()

        palette = [t["accent"], t["info"], t["ok"]] + EXTRA_COLORS
        didx = {d: i for i, d in enumerate(self.dirs)}
        cr.set_font_size(11)
        for i, nd in enumerate(nodes):
            sx, sy = ox + nd["x"] * sc, oy + nd["y"] * sc
            rr = max(3.0, nd["r"] * sc ** 0.5)
            dim = near is not None and i not in near
            col = _rgb(palette[didx[nd["dir"]] % len(palette)])
            cr.set_source_rgba(*col, 0.08 if dim else 0.22)
            cr.new_path()
            cr.arc(sx, sy, rr * 1.9, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgba(*col, 0.35 if dim else 1.0)
            cr.new_path()
            cr.arc(sx, sy, rr, 0, 2 * math.pi)
            cr.fill()
            if i == hov:
                cr.set_source_rgba(*fg, 0.9)
                cr.set_line_width(1.6)
                cr.new_path()
                cr.arc(sx, sy, rr + 3, 0, 2 * math.pi)
                cr.stroke()
            if i == hov or (near and i in near) or rr >= 9 or sc > 1.5:
                cr.set_source_rgba(*fg, 0.35 if dim else 0.95)
                cr.move_to(sx + rr + 4, sy + 4)
                cr.show_text(nd["id"].rsplit("/", 1)[-1])

    # ---- interaction
    def _hit(self, x, y):
        best, bd = -1, 1e9
        for i, nd in enumerate(self.nodes):
            sx, sy = self.ox + nd["x"] * self.scale, self.oy + nd["y"] * self.scale
            d = math.hypot(sx - x, sy - y)
            if d <= max(3.0, nd["r"] * self.scale ** 0.5) + 4 and d < bd:
                best, bd = i, d
        return best

    def _set_hover(self, i):
        if i == self.hover:
            return
        self.hover = i
        if i >= 0:
            nd = self.nodes[i]
            tip = nd["id"] + f"\n{len(self.adj[i])} links" + "".join("\n" + s.strip() for s in nd["syms"][:6])
            self.set_tooltip_text(tip)
            self.set_cursor_from_name("pointer")
        else:
            self.set_tooltip_text(None)
            self.set_cursor_from_name(None)
        self.queue_draw()

    def _motion(self, ctl, x, y):
        self.mx, self.my = x, y
        if not self.drag:
            self._set_hover(self._hit(x, y))

    def _scroll(self, ctl, dx, dy):
        ns = max(0.1, min(6.0, self.scale * 1.12 ** (-dy)))
        f = ns / self.scale
        self.ox = self.mx - (self.mx - self.ox) * f
        self.oy = self.my - (self.my - self.oy) * f
        self.scale, self.auto_fit = ns, False
        self.queue_draw()
        return True

    def _dbegin(self, g, x, y):
        i = self._hit(x, y)
        self.drag = {"i": i, "ox": self.ox, "oy": self.oy, "moved": False}
        if i >= 0:
            self.drag["nx"], self.drag["ny"] = self.nodes[i]["x"], self.nodes[i]["y"]

    def _dupdate(self, g, dx, dy):
        d = self.drag
        if not d:
            return
        if abs(dx) + abs(dy) > 4:
            d["moved"] = True
        if not d["moved"]:
            return
        self.auto_fit = False
        if d["i"] >= 0:
            nd = self.nodes[d["i"]]
            nd["pinned"] = True
            nd["x"], nd["y"] = d["nx"] + dx / self.scale, d["ny"] + dy / self.scale
            self.ticks = min(self.ticks, 250)
            self._start()
        else:
            self.ox, self.oy = d["ox"] + dx, d["oy"] + dy
        self.queue_draw()

    def _dend(self, g, dx, dy):
        d, self.drag = self.drag, None
        if d and d["i"] >= 0 and not d["moved"]:
            self.page.open_file(self.nodes[d["i"]]["id"])


class WebPanel(Gtk.Box):
    def __init__(self, page, big=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.page = page
        head = hbox(4)
        head.append(lbl("Project web", ["bold"], hexpand=True))
        if not big:
            head.append(btn("⤢", page.open_map, ["chip"], "Open large in a tab"))
        head.append(btn("Fit", lambda: self.web.fit(), ["chip"], "Fit to view"))
        head.append(btn("⟳", self.refresh, ["chip"], "Rebuild"))
        self.web = Web(page)
        self.info = lbl("", ["dim", "small"], wrap=True)
        frame = vbox(0, css=["webframe"], vexpand=True)
        frame.append(self.web)
        self.append(head)
        self.append(frame)
        self.append(self.info)
        self.refresh()

    def refresh(self):
        files, root = self.page.session.repo_files(), self.page.root

        def work():
            try:
                g = build_graph(root, files)
            except Exception as e:
                ui(self.info.set_text, f"map failed: {e}")
                return
            ui(self._ready, g)
        threading.Thread(target=work, daemon=True).start()

    def _ready(self, g):
        self.web.set_graph(g)
        self.info.set_text(f"{len(g['nodes'])} files · {len(g['edges'])} links"
                           + (" (first 200 shown)" if g["truncated"] else "")
                           + " — click a file to open it, drag to move, scroll to zoom")


class Sidebar(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.win = win
        self.add_css_class("sidebar")
        self.set_size_request(200, -1)
        for m in ("top", "bottom", "start", "end"):
            getattr(self, f"set_margin_{m}")(10)
        self.append(btn("＋  New project", win.go_home, ["accent"]))
        tabs = hbox(4)
        self.tab_btns = {}
        for key, title in (("projects", "Projects"), ("files", "Files"), ("map", "Map")):
            b = btn(title, lambda k=key: self.show_tab(k), ["navtab"])
            self.tab_btns[key] = b
            tabs.append(b)
        self.append(tabs)
        self.stack = Gtk.Stack(vexpand=True)
        self.proj_box = vbox(2)
        self.stack.add_named(Gtk.ScrolledWindow(child=self.proj_box, hscrollbar_policy=Gtk.PolicyType.NEVER), "projects")
        self.files_stack, self.map_stack = Gtk.Stack(), Gtk.Stack()
        for s in (self.files_stack, self.map_stack):
            s.add_named(lbl("Open a project to see it here.", ["dim"], margin_top=8), "none")
        self.stack.add_named(self.files_stack, "files")
        self.stack.add_named(self.map_stack, "map")
        self.append(self.stack)
        self.show_tab("projects")

    def show_tab(self, key):
        self.stack.set_visible_child_name(key)
        for k, b in self.tab_btns.items():
            set_on(b, k == key)

    def add_project_panels(self, page):
        self.files_stack.add_named(page.files_panel, str(page.root))
        self.map_stack.add_named(page.map_panel, str(page.root))

    def select(self, page):
        self.files_stack.set_visible_child_name(str(page.root))
        self.map_stack.set_visible_child_name(str(page.root))

    def refresh_projects(self):
        clear(self.proj_box)
        cur = str(self.win.current.root) if self.win.current else ""
        items = list_projects(self.win.cfg)
        if not items:
            self.proj_box.append(lbl("No projects yet. Describe one on the home screen.", ["dim"], wrap=True))
        for name, path in items:
            b = Gtk.Button()
            b.add_css_class("rowbtn")
            if path == cur:
                b.add_css_class("current")
            col = vbox(0)
            col.append(lbl(name, ["bold"], ellipsize=Pango.EllipsizeMode.END))
            col.append(lbl(path.replace(str(Path.home()), "~"), ["dim", "small"], ellipsize=Pango.EllipsizeMode.MIDDLE))
            b.set_child(col)
            b.connect("clicked", lambda *_, p=path: self.win.open_project(p))
            self.proj_box.append(b)


# ====================================================================== code viewer
class CodeView(Gtk.Box):
    def __init__(self, page, rel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.page, self.rel = page, rel
        self.path = page.root / rel
        head = hbox(6, margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        head.append(lbl(rel, ["mono", "dim"], hexpand=True, ellipsize=Pango.EllipsizeMode.START))
        self.ctx_btn = btn("", self._ctx, ["chip"])
        head.append(self.ctx_btn)
        head.append(btn("Copy", self._copy, ["chip"]))
        head.append(btn("Reload", self.reload, ["chip"]))
        if HAS_SOURCE:
            self.buf = GtkSource.Buffer()
            self.view = GtkSource.View.new_with_buffer(self.buf)
            self.view.set_show_line_numbers(True)
            self.view.set_highlight_current_line(True)
            lang = GtkSource.LanguageManager.get_default().guess_language(rel, None)
            if lang:
                self.buf.set_language(lang)
            self.buf.set_highlight_syntax(True)
        else:
            self.view = Gtk.TextView()
            self.buf = self.view.get_buffer()
        self.view.set_editable(False)
        self.view.set_cursor_visible(False)
        self.view.set_monospace(True)
        self.view.set_left_margin(10)
        self.view.set_top_margin(8)
        self.view.add_css_class("mono")
        self.view.add_css_class("codeview")
        self.append(head)
        self.append(Gtk.ScrolledWindow(vexpand=True, hexpand=True, child=self.view))
        self.on_theme()
        self.reload()

    def on_theme(self):
        if not HAS_SOURCE:
            return
        mgr = GtkSource.StyleSchemeManager.get_default()
        ids = ["Adwaita-dark", "classic-dark", "oblivion"] if self.page.win.theme["dark"] else ["Adwaita", "classic", "tango"]
        for i in ids:
            sch = mgr.get_scheme(i)
            if sch:
                self.buf.set_style_scheme(sch)
                break

    def _ctx(self):
        self.page.toggle_ctx(self.rel)
        self.update_ctx()

    def update_ctx(self):
        inctx = self.rel in self.page.session.files
        self.ctx_btn.set_label("✓ In context" if inctx else "Add to context")
        set_on(self.ctx_btn, inctx)

    def _copy(self):
        b = self.buf
        self.get_clipboard().set_text(b.get_text(b.get_start_iter(), b.get_end_iter(), False))
        self.page.win.toast("Copied")

    def reload(self):
        try:
            size = self.path.stat().st_size
            with self.path.open("rb") as fh:
                data = fh.read(400_000)
            if b"\0" in data[:8192]:
                text = "(binary file)"
            else:
                text = data.decode("utf-8", "replace")
                if size > 400_000:
                    text += f"\n\n… showing the first 400 KB of {size / 1048576:.1f} MB"
        except OSError:
            text = "(cannot read this file)"
        self.buf.set_text(text, -1)
        self.text = text
        self.update_ctx()

    def goto(self, symbol):
        pat = re.compile(r"\b(?:def|class|function|fn|func|struct|interface|impl|type)\s+" + re.escape(symbol) + r"\b")
        offset = 0
        for line in self.text.split("\n"):
            if pat.search(line):
                it = self.buf.get_iter_at_offset(offset)
                self.buf.place_cursor(it)
                GLib.idle_add(lambda: (self.view.scroll_to_iter(it, 0.05, True, 0.0, 0.25), False)[1])
                return
            offset += len(line) + 1


# ====================================================================== model panel (inline, not a popup)
class ModelPanel(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("panel")
        self.win = win
        top = hbox(6)
        self.search = Gtk.Entry(placeholder_text="Search models, or type provider/model and press Enter", hexpand=True)
        self.search.connect("changed", lambda *_: self.fill())
        self.search.connect("activate", lambda *_: self._custom())
        top.append(self.search)
        top.append(btn("Providers & keys →", win.show_settings, ["link"]))
        self.list = vbox(2)
        self.append(top)
        self.append(Gtk.ScrolledWindow(min_content_height=60, max_content_height=300, propagate_natural_height=True,
                                       child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.fill()

    def fill(self):
        clear(self.list)
        cfg, q = self.win.cfg, self.search.get_text().strip().lower()
        last = None
        for name, ok in cfg.model_choices():
            if q and q not in name.lower():
                continue
            prov = name.split("/", 1)[0]
            if prov != last:
                last = prov
                h = hbox(6, margin_top=6)
                h.append(lbl(prov.upper(), ["dim", "small", "bold"]))
                h.append(lbl("● connected" if ok else "needs API key", ["ok" if ok else "dim", "small"]))
                self.list.append(h)
            b = Gtk.Button()
            b.add_css_class("suggest")
            if name == cfg["model"]:
                b.add_css_class("sel")
            row = hbox(8)
            row.append(lbl(("✓ " if name == cfg["model"] else "   ") + name.split("/", 1)[1], hexpand=True))
            b.set_child(row)
            b.connect("clicked", lambda *_, n=name: self.win.set_model(n))
            self.list.append(b)

    def _custom(self):
        v = self.search.get_text().strip()
        if "/" in v:
            self.win.set_model(v)


def prep_image(data, mime="image/png"):
    """Shrink big screenshots (max 1600px, JPEG when large) so images cost fewer tokens. -> (mime, bytes)"""
    try:
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
        w, h = pb.get_width(), pb.get_height()
        big = max(w, h) > 1600
        if big:
            s = 1600 / max(w, h)
            pb = pb.scale_simple(int(w * s), int(h * s), GdkPixbuf.InterpType.BILINEAR)
        if big or len(data) > 400_000:
            ok, out = pb.save_to_bufferv("jpeg", ["quality"], ["85"])
            if ok:
                return "image/jpeg", bytes(out)
    except Exception:
        pass
    return mime, data


class CommandCard(Gtk.Box):
    """A shell command the AI (or you) wants to run. Nothing runs without your say-so."""

    def __init__(self, page, cmd, approved=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("diffcard")
        self.page, self.cmd, self.cancel_flag, self.output, self.res = page, cmd, False, "", None
        self.risk = risk_note(cmd)
        self.title = lbl("", ["bold"])
        self.append(self.title)
        self.append(lbl(cmd, ["mono"], wrap=True, selectable=True, max_width_chars=100,
                        wrap_mode=Pango.WrapMode.WORD_CHAR))
        self.out = Gtk.Label(xalign=0, selectable=True, wrap=True, wrap_mode=Pango.WrapMode.CHAR,
                             css_classes=["mono"])
        self.scroller = Gtk.ScrolledWindow(max_content_height=240, propagate_natural_height=True, child=self.out,
                                           hscrollbar_policy=Gtk.PolicyType.NEVER, visible=False)
        self.append(self.scroller)
        self.actions = hbox(6)
        self.append(self.actions)
        if approved or is_trusted(page.win.cfg, cmd):
            self.start()
        else:
            self.pending()

    def _actions(self, *buttons):
        clear(self.actions)
        for b in buttons:
            self.actions.append(b)

    def pending(self):
        if needs_root(self.cmd):
            self.title.set_text("This needs root - slimcode can't type your password. Run it in a terminal.")
            self.title.add_css_class("err")
            self._actions(btn("Copy command", lambda: (self.get_clipboard().set_text(self.cmd),
                                                       self.page.win.toast("Copied")), ["chip"]),
                          btn("Dismiss", self._dismiss, ["chip"]))
            return
        self.title.set_text("Run this command?" + (f"   ⚠ {self.risk}" if self.risk else ""))
        acts = [btn("▶ Run", self.start, ["chip", "on"])]
        if not self.risk:
            pre = trust_prefix(self.cmd)
            acts.append(btn(f'Always allow "{pre}"', lambda: self._trust(pre), ["chip"],
                            "Run this kind of command without asking (simple commands only)"))
        acts.append(btn("Skip", self._dismiss, ["chip"]))
        self._actions(*acts)

    def _trust(self, pre):
        cfg = self.page.win.cfg
        if pre not in cfg["trusted_cmds"]:
            cfg["trusted_cmds"].append(pre)
            cfg.save()
        self.page.win.toast(f'"{pre}" will run without asking (Settings → Running commands)')
        self.start()

    def _dismiss(self):
        self.title.set_text("Skipped")
        self.title.add_css_class("dim")
        clear(self.actions)

    def start(self):
        self.cancel_flag = False
        self.title.remove_css_class("err")
        self.title.set_text("Running…")
        self.scroller.set_visible(True)
        self.out.set_text("")
        self._actions(btn("■ Stop", lambda: setattr(self, "cancel_flag", True), ["chip"]))
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        last = [0.0]

        def on_out(text):
            if time.time() - last[0] > 0.12:
                last[0] = time.time()
                ui(self._show, text)
        res = run_command(self.cmd, self.page.root, self.page.win.cfg["cmd_timeout"], on_out,
                          lambda: self.cancel_flag)
        ui(self._finished, res)

    def _show(self, text):
        self.out.set_text(text[-6000:])
        a = self.scroller.get_vadjustment()
        GLib.idle_add(lambda: (a.set_value(a.get_upper() - a.get_page_size()), self.page.scroll_end(), False)[2])

    def _finished(self, res):
        self.res, self.output = res, res["output"]
        if self.output.strip():
            self._show(self.output)
        else:
            self.out.set_text("(no output)")
        if res["cancelled"]:
            t, bad = "■ Stopped", False
        elif res["timed_out"]:
            t, bad = f"⏱ Timed out after {self.page.win.cfg['cmd_timeout']}s", True
        elif res["code"] == 0:
            t, bad = f"✓ Done in {res['seconds']:.1f}s", False
        else:
            t, bad = f"✗ Failed (exit {res['code']})", True
        self.title.set_text(t)
        if bad:
            self.title.add_css_class("err")
        self._actions(btn("Send output to AI ↑", self._send, ["chip", "on"], "Give the AI this output (trimmed)"),
                      btn("Copy output", lambda: (self.get_clipboard().set_text(self.output),
                                                  self.page.win.toast("Copied")), ["chip"]),
                      btn("Run again", self.start, ["chip"]))
        p = self.page
        p.files_panel.refresh()
        p.map_panel.refresh()
        p.update_toolbar()

    def _send(self):
        if self.page.busy:
            self.page.win.toast("Wait for the current reply to finish")
            return
        self.page.submit(format_output_message(self.cmd, self.res), False)


# ====================================================================== project page
THINK_LABELS = {"auto": "Auto", "off": "Off", "low": "Low", "medium": "Med", "high": "High"}


class ProjectPage(Gtk.Box):
    def __init__(self, win, root):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win, self.root = win, Path(root).resolve()
        self.session = Session(win.cfg, self.root)
        self.busy, self.ask_mode, self.last_req = False, False, None
        self.attachments = []
        self.sugg, self.sugg_idx, self.sugg_btns = [], 0, []
        self.code_views, self.tab_widgets = {}, {}
        self.files_panel, self.map_panel = FilesPanel(self), WebPanel(self)
        self.big_map = None

        self.tabbar = hbox(2, css=["tabbar"])
        self.content = Gtk.Stack(vexpand=True, hexpand=True)
        self.content.add_named(self._build_chat(), "chat")
        self._add_tab("chat", "Chat", False)
        self.show_tab("chat")
        self.append(self.tabbar)
        self.append(self.content)
        self.update_toolbar()
        self.add_note("Type / for commands. Click ● beside a file to add it to the context - "
                      "slimcode also picks files named in your prompt on its own.")

    # ---------------------------------------------------------------- tabs
    def _add_tab(self, key, title, closable):
        w = hbox()
        w.add_css_class("tab")
        w.append(btn(title, lambda: self.show_tab(key)))
        if closable:
            w.append(btn("×", lambda: self.close_tab(key), tip="Close"))
        self.tabbar.append(w)
        self.tab_widgets[key] = w

    def show_tab(self, key):
        self.content.set_visible_child_name(key)
        for k, w in self.tab_widgets.items():
            (w.add_css_class if k == key else w.remove_css_class)("active")
        self.active = key

    def open_map(self):
        if "map" not in self.tab_widgets:
            self.big_map = WebPanel(self, big=True)
            self.big_map.set_margin_top(12)
            self.big_map.set_margin_bottom(12)
            self.big_map.set_margin_start(16)
            self.big_map.set_margin_end(16)
            self.content.add_named(self.big_map, "map")
            self._add_tab("map", "Web", True)
        self.show_tab("map")

    def close_tab(self, key):
        if key == "map" and self.big_map:
            self.content.remove(self.big_map)
            self.big_map = None
        v = self.code_views.pop(key, None)
        if v:
            self.content.remove(v)
        w = self.tab_widgets.pop(key, None)
        if w:
            self.tabbar.remove(w)
        self.show_tab("chat")

    def open_file(self, rel, symbol=None):
        key = "f:" + rel
        if key not in self.code_views:
            v = CodeView(self, rel)
            self.code_views[key] = v
            self.content.add_named(v, key)
            self._add_tab(key, Path(rel).name, True)
        else:
            self.code_views[key].reload()
        self.show_tab(key)
        if symbol:
            self.code_views[key].goto(symbol)

    def toggle_ctx(self, rel):
        if rel in self.session.files:
            self.session.drop(rel)
        else:
            ok, msg = self.session.add_file(rel)
            if not ok:
                self.add_note(msg, "err")
                self.win.toast("Too big to add whole - see the chat", 3500)
        self.files_panel.refresh()
        for v in self.code_views.values():
            v.update_ctx()
        self.update_toolbar()

    def on_theme(self):
        for v in self.code_views.values():
            v.on_theme()
        self.map_panel.web.queue_draw()
        if self.big_map:
            self.big_map.web.queue_draw()

    # ---------------------------------------------------------------- chat + composer
    def _build_chat(self):
        root = vbox()
        self.chat = vbox(14, margin_top=18, margin_bottom=18, margin_start=24, margin_end=24)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True, child=self.chat,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        root.append(self.scroll)
        root.append(self._build_composer())
        return root

    def _build_composer(self):
        outer = vbox(8, margin_start=24, margin_end=24, margin_bottom=16)
        self.sug_box = vbox(0, css=["panel"])
        self.sug_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, child=self.sug_box)
        self.model_panel = ModelPanel(self.win)
        self.model_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, child=self.model_panel)

        card = vbox(2, css=["composer"])
        self.att_box = hbox(8, margin_start=12, margin_top=10, visible=False)
        card.append(self.att_box)
        dt = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        dt.connect("drop", self._drop)
        card.add_controller(dt)
        self.entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=4,
                                  left_margin=12, right_margin=12)
        kc = Gtk.EventControllerKey()
        kc.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        kc.connect("key-pressed", self.on_key)
        self.entry.add_controller(kc)
        self.entry.get_buffer().connect("changed", self.on_changed)
        card.append(Gtk.ScrolledWindow(min_content_height=52, max_content_height=200, propagate_natural_height=True,
                                       child=self.entry, hscrollbar_policy=Gtk.PolicyType.NEVER))

        bar = hbox(6, margin_start=8, margin_end=8, margin_bottom=8, margin_top=2)
        self.model_btn = btn("", self.toggle_model_panel, ["chip"], "Choose model")
        bar.append(self.model_btn)
        bar.append(lbl("Thinking", ["dim", "small"], margin_start=6))
        self.think_btns = {}
        for lv in THINK_LEVELS:
            b = btn(THINK_LABELS[lv], lambda lv=lv: self.win.set_thinking(lv), ["chip"],
                    "Higher = better answers, more tokens" if lv in ("medium", "high") else None)
            self.think_btns[lv] = b
            bar.append(b)
        self.auto_chip = btn("Auto files", self._toggle_auto, ["chip"], "Pick files from your prompt automatically")
        self.map_chip = btn("Map", self._toggle_map, ["chip"], "Send the small project symbol map")
        self.ask_chip = btn("Ask only", self._toggle_ask, ["chip"], "Answer questions without editing files")
        for b in (self.auto_chip, self.map_chip, self.ask_chip):
            bar.append(b)
        bar.append(Gtk.Box(hexpand=True))
        self.ctx_lbl = lbl("", ["dim", "small"])
        bar.append(self.ctx_lbl)
        self.send_btn = btn("↑", self.send, ["accent", "round"], "Send (Enter)")
        self.stop_btn = btn("■", lambda: setattr(self.session, "cancel", True), ["accent", "round"], "Stop",
                            visible=False)
        bar.append(self.send_btn)
        bar.append(self.stop_btn)
        card.append(bar)

        outer.append(self.sug_rev)
        outer.append(self.model_rev)
        outer.append(card)
        return outer

    def update_toolbar(self):
        cfg = self.win.cfg
        self.model_btn.set_label(cfg["model"] + "  ▾")
        for lv, b in self.think_btns.items():
            set_on(b, cfg["thinking"] == lv)
        set_on(self.auto_chip, cfg["auto_files"])
        set_on(self.map_chip, self.session.use_map)
        set_on(self.ask_chip, self.ask_mode)
        self.ctx_lbl.set_text(self.session.status_short())
        self.ctx_lbl.set_tooltip_text(self.session.status())
        self.model_panel.fill()

    def toggle_model_panel(self):
        show = not self.model_rev.get_reveal_child()
        self.model_rev.set_reveal_child(show)
        if show:
            self.sug_rev.set_reveal_child(False)
            self.model_panel.fill()
            self.model_panel.search.grab_focus()
        else:
            self.entry.grab_focus()

    def _toggle_auto(self):
        self.win.cfg["auto_files"] = not self.win.cfg["auto_files"]
        self.win.cfg.save()
        self.update_toolbar()

    def _toggle_map(self):
        self.session.use_map = not self.session.use_map
        self.update_toolbar()

    def _toggle_ask(self):
        self.ask_mode = not self.ask_mode
        self.update_toolbar()

    # ---------------------------------------------------------------- chat widgets
    def scroll_end(self):
        a = self.scroll.get_vadjustment()
        a.set_value(a.get_upper() - a.get_page_size())
        return False

    def add(self, w):
        self.chat.append(w)
        GLib.idle_add(self.scroll_end)

    def add_user(self, text, images=()):
        card = vbox(6, css=["msg-user"], halign=Gtk.Align.START)
        shown = [im for im in images if im.get("tex")]
        if shown:
            row = hbox(6)
            for im in shown:
                pic = Gtk.Image.new_from_paintable(im["tex"])
                pic.set_pixel_size(120)
                row.append(pic)
            card.append(row)
        card.append(text_body(text))
        self.add(card)

    def add_bot(self):
        box = vbox(8, halign=Gtk.Align.START)
        live = text_body("thinking…")
        live.add_css_class("dim")
        box.append(live)
        self.add(box)
        return box, live

    def add_note(self, text, css="dim"):
        self.add(lbl(text, [css, "small"], wrap=True, selectable=True))

    def code_card(self, lang, code):
        n = code.count("\n") + 1
        body = Gtk.ScrolledWindow(propagate_natural_height=True, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                  child=Gtk.Label(label=code, xalign=0, selectable=True, css_classes=["mono"],
                                                  margin_top=6))
        copy = btn("Copy", lambda: (self.get_clipboard().set_text(code), self.win.toast("Copied")), ["chip"])
        return collapsible(f"{lang} · {n} line{'s' if n != 1 else ''}", body,
                           expanded=not self.win.cfg["collapse_code"], extras=[copy])

    def render_reply(self, box, text):
        """Paragraphs as text; ``` fences as collapsed code cards."""
        clear(box)
        pos = 0
        for m in re.finditer(r"```([^\n]*)\n(.*?)(?:```|\Z)", text, re.S):
            pre = text[pos:m.start()].strip()
            if pre:
                box.append(text_body(pre))
            box.append(self.code_card(m.group(1).strip() or "code", m.group(2).rstrip("\n")))
            pos = m.end()
        rest = text[pos:].strip()
        if rest:
            box.append(text_body(rest))

    def add_diff(self, e):
        if e["err"]:
            card = vbox(4, css=["diffcard"])
            card.append(lbl(f"✗ {e['path']} - {e['err']}", ["err"], wrap=True))
            self.add(card)
            return
        tv = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.NONE)
        tv.add_css_class("mono")
        tv.add_css_class("plain")
        buf = tv.get_buffer()
        buf.create_tag("add", foreground="#3fb950")
        buf.create_tag("del", foreground="#f0616d")
        buf.create_tag("hunk", foreground="#58a6ff")
        adds = dels = 0
        for line in e["diff"].splitlines(True):
            start = buf.get_end_iter().get_offset()
            buf.insert(buf.get_end_iter(), line)
            tag = None
            if line.startswith(("+++", "---", "@@")):
                tag = "hunk"
            elif line.startswith("+"):
                tag, adds = "add", adds + 1
            elif line.startswith("-"):
                tag, dels = "del", dels + 1
            if tag:
                buf.apply_tag_by_name(tag, buf.get_iter_at_offset(start), buf.get_end_iter())
        body = Gtk.ScrolledWindow(child=tv, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                  vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        title = ("＋ " if e["created"] else "✎ ") + e["path"] + f"    +{adds} −{dels}"
        self.add(collapsible(title, body, expanded=not self.win.cfg["collapse_code"], css="diffcard",
                             extras=[btn("Open", lambda p=e["path"]: self.open_file(p), ["chip"])]))

    # ---------------------------------------------------------------- input + inline command menu
    def get_text(self):
        b = self.entry.get_buffer()
        return b.get_text(b.get_start_iter(), b.get_end_iter(), False)

    def on_changed(self, buf):
        v = self.get_text()
        self.sugg = [] if "\n" in v else suggest(self.win.cfg, self.session, v)
        self.sugg_idx, self.sugg_btns = 0, []
        clear(self.sug_box)
        if not self.sugg:
            self.sug_rev.set_reveal_child(False)
            return
        self.model_rev.set_reveal_child(False)
        for i, (_, lab, desc) in enumerate(self.sugg):
            b = Gtk.Button()
            b.add_css_class("suggest")
            row = hbox(14)
            row.append(lbl(lab, ["bold", "accent-text"]))
            row.append(lbl(desc, ["dim"], hexpand=True, ellipsize=Pango.EllipsizeMode.END))
            b.set_child(row)
            b.connect("clicked", lambda *_, i=i: self.accept(i))
            self.sug_box.append(b)
            self.sugg_btns.append(b)
        self._hl()
        self.sug_rev.set_reveal_child(True)

    def _hl(self):
        for i, b in enumerate(self.sugg_btns):
            (b.add_css_class if i == self.sugg_idx else b.remove_css_class)("sel")

    def accept(self, idx=None):
        if not self.sugg:
            return
        b = self.entry.get_buffer()
        b.set_text(self.sugg[self.sugg_idx if idx is None else idx][0], -1)
        b.place_cursor(b.get_end_iter())
        self.entry.grab_focus()

    def on_key(self, ctl, keyval, keycode, state):
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_v, Gdk.KEY_V) and self._paste_image():
            return True
        menu = self.sug_rev.get_reveal_child() and bool(self.sugg)
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if shift:
                return False
            v = self.get_text().strip()
            if menu and v.startswith("/") and " " not in v and v not in {c for c, _, _ in COMMANDS}:
                self.accept()
            else:
                self.send()
            return True
        if keyval == Gdk.KEY_Escape:
            self.sug_rev.set_reveal_child(False)
            self.model_rev.set_reveal_child(False)
            return True
        if menu:
            if keyval == Gdk.KEY_Tab:
                self.accept()
                return True
            if keyval in (Gdk.KEY_Down, Gdk.KEY_Up):
                self.sugg_idx = (self.sugg_idx + (1 if keyval == Gdk.KEY_Down else -1)) % len(self.sugg)
                self._hl()
                return True
        return False

    # ---------------------------------------------------------------- sending
    def send(self):
        text = self.get_text().strip()
        if self.busy or (not text and not self.attachments):
            return
        self.entry.get_buffer().set_text("", -1)
        self.sug_rev.set_reveal_child(False)
        if text.startswith("/") and not text.startswith("/ask "):
            self.command(text)
            return
        ask = self.ask_mode or text.startswith("/ask ")
        text = text[5:] if text.startswith("/ask ") else text
        imgs, self.attachments = self.attachments, []
        self._render_attachments()
        self.submit(text or "Look at the attached image.", ask, imgs)

    def submit(self, text, ask=False, images=None):
        if self.busy:
            return
        images = images or []
        self.last_req = (text, ask, images)
        self.add_user(text, images)
        box, live = self.add_bot()
        self._start(text, ask, box, live, images)

    def _start(self, text, ask, box, live, images):
        self.busy = True
        self.send_btn.set_visible(False)
        self.stop_btn.set_visible(True)
        threading.Thread(target=self._worker, args=(text, ask, box, live, images), daemon=True).start()

    def retry(self, text, ask, box, images=None):
        """Manual retry: reuse the failed reply slot, no duplicate user bubble."""
        if self.busy:
            return
        clear(box)
        live = text_body("thinking…")
        live.add_css_class("dim")
        box.append(live)
        self._start(text, ask, box, live, images or [])

    def _worker(self, text, ask, box, live, images):
        last = [0.0]

        def delta(b):
            if time.time() - last[0] > 0.08:
                last[0] = time.time()
                ui(lambda: (live.set_text(b), live.remove_css_class("dim"), self.scroll_end()))

        try:
            res = self.session.turn(text, ask, delta, lambda s: ui(self.add_note, s), images=images)
        except Exception as e:
            ui(self._done, box, None, e, text, ask, images)
            return
        ui(self._done, box, res, None, text, ask, images)

    def _done(self, box, res, err, text="", ask=False, images=None):
        self.busy = False
        self.send_btn.set_visible(True)
        self.stop_btn.set_visible(False)
        if err:
            clear(box)
            msg = str(err)
            busy = getattr(err, "status", None) in (429, 503, 529)
            box.append(lbl("The model is busy" if busy else "Request failed", ["bold"]))
            box.append(lbl(msg, ["dim"], wrap=True, selectable=True, max_width_chars=100))
            if getattr(err, "retryable", False):
                box.append(lbl(f"Already retried automatically {self.win.cfg['retry_attempts']} times.", ["dim", "small"]))
            row = hbox(8)
            row.append(btn("↻ Retry", lambda: self.retry(text, ask, box, images), ["chip", "on"],
                           "Send the same request again"))
            if "API key" in msg:
                row.append(btn("Open Settings", self.win.show_settings, ["link"]))
            box.append(row)
        else:
            self.render_reply(box, res["text"] or "(no text)")
            for e in res["edits"]:
                self.add_diff(e)
                key = "f:" + e["path"]
                if key in self.code_views:
                    self.code_views[key].reload()
            for c in res.get("commands", []):
                self.add(CommandCard(self, c))
        self.files_panel.refresh()
        self.map_panel.refresh()
        if self.big_map:
            self.big_map.refresh()
        self.update_toolbar()
        self.win.sidebar.refresh_projects()
        GLib.idle_add(self.scroll_end)

    # ---------------------------------------------------------------- image attachments (paste, drop, /image)
    def add_attachment(self, data, mime):
        if len(self.attachments) >= 4:
            self.win.toast("Up to 4 images per message")
            return
        try:
            tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
        except Exception:
            tex = None
        self.attachments.append({"mime": mime, "data": base64.b64encode(data).decode(), "tex": tex})
        self._render_attachments()

    def _render_attachments(self):
        clear(self.att_box)
        self.att_box.set_visible(bool(self.attachments))
        for i, im in enumerate(self.attachments):
            item = hbox(2)
            if im["tex"]:
                pic = Gtk.Image.new_from_paintable(im["tex"])
                pic.set_pixel_size(56)
                item.append(pic)
            else:
                item.append(lbl("image"))
            item.append(btn("×", lambda i=i: self._remove_attachment(i), ["chip"], "Remove"))
            self.att_box.append(item)

    def _remove_attachment(self, i):
        del self.attachments[i]
        self._render_attachments()

    def _paste_image(self):
        """Ctrl+V: attach an image from the clipboard. Returns False so normal text paste still works."""
        cb = self.get_clipboard()
        fm = cb.get_formats()
        has_img = fm.contain_gtype(Gdk.Texture) or fm.contain_mime_type("image/png")
        has_txt = fm.contain_mime_type("text/plain") or fm.contain_mime_type("text/plain;charset=utf-8")
        if not has_img or has_txt:
            return False
        cb.read_texture_async(None, self._got_texture)
        return True

    def _got_texture(self, cb, res):
        try:
            tex = cb.read_texture_finish(res)
            png = tex.save_to_png_bytes().get_data()
        except Exception:
            self.win.toast("Couldn't read the pasted image")
            return
        mime, data = prep_image(png)
        self.add_attachment(data, mime)

    def _drop(self, target, value, x, y):
        got = False
        for f in value.get_files():
            p = f.get_path()
            if p and Path(p).suffix.lower() in IMG_MIME:
                self._attach_path(p)
                got = True
        return got

    def _attach_path(self, path):
        try:
            p = Path(path).expanduser()
            if p.suffix.lower() not in IMG_MIME:
                raise ValueError("not an image (png, jpg, webp or gif)")
            if p.stat().st_size > 8_000_000:
                raise ValueError("image is bigger than 8 MB")
            mime, data = prep_image(p.read_bytes(), IMG_MIME[p.suffix.lower()])
        except (OSError, ValueError) as e:
            self.add_note(f"can't attach: {e}", "err")
            return
        self.add_attachment(data, mime)

    # ---------------------------------------------------------------- slash commands
    def command(self, text):
        cmd, _, arg = text.partition(" ")
        arg, s, cfg, win = arg.strip(), self.session, self.win.cfg, self.win
        if cmd == "/add":
            toks = arg.split()
            force = any(t in ("-f", "--force") for t in toks)
            for pat in [t for t in toks if t not in ("-f", "--force")]:
                hits = [f for f in s.repo_files() if f == pat or Path(f).match(pat)] or [pat]
                for h in hits[:40]:
                    ok, msg = s.add_file(h, force)
                    self.add_note(msg, "dim" if ok else "err")
        elif cmd == "/drop":
            if arg:
                for pat in arg.split():
                    s.drop(pat)
            else:
                s.drop()
            self.add_note("dropped")
        elif cmd == "/ls":
            self.add_note("\n".join(sorted(s.files)) or "no files in context")
        elif cmd == "/model":
            if arg:
                win.set_model(arg)
            else:
                self.toggle_model_panel()
        elif cmd == "/think":
            if arg in THINK_LEVELS:
                win.set_thinking(arg)
            else:
                self.add_note("levels: " + ", ".join(THINK_LEVELS))
        elif cmd == "/connect":
            win.show_settings()
        elif cmd == "/provider":
            parts = arg.split()
            if len(parts) == 2:
                cfg.add_provider(*parts)
                self.add_note(f"added provider {parts[0]} - add its key in Settings")
            else:
                self.add_note("usage: /provider <name> <base_url>")
        elif cmd == "/fetch":
            win.fetch_models(arg or cfg["model"].partition("/")[0], self.add_note)
        elif cmd == "/addmodel":
            prov, _, name = arg.partition("/")
            if prov in cfg["providers"] and name:
                cfg.add_model(prov, name)
                self.add_note(f"added {arg}")
            else:
                self.add_note("usage: /addmodel provider/model")
        elif cmd == "/auto":
            self._toggle_auto()
        elif cmd == "/map":
            self._toggle_map()
        elif cmd == "/undo":
            n = s.undo_last()
            self.add_note(f"reverted {n} file(s)" if n else "nothing to undo")
            for v in self.code_views.values():
                v.reload()
        elif cmd == "/clear":
            s.history.clear()
            self.add_note("history cleared")
        elif cmd == "/run":
            if arg:
                self.add(CommandCard(self, arg, approved=True))
            else:
                self.add_note("usage: /run <command>")
        elif cmd == "/image":
            if arg:
                self._attach_path(arg)
            else:
                self.add_note("usage: /image <path>   (or paste with Ctrl+V, or drop an image on the box)")
        elif cmd in ("/approve", "/skip", "/send"):
            self.add_note("In the desktop app, use the buttons on the command card.")
        elif cmd == "/retry":
            if self.last_req:
                self.submit(*self.last_req)
            else:
                self.add_note("nothing to retry")
        elif cmd == "/help":
            self.add_note("\n".join(f"{c} {a}   {d}" for c, a, d in COMMANDS))
        else:
            self.add_note(f"unknown command {cmd}")
        self.files_panel.refresh()
        self.update_toolbar()


# ====================================================================== home + settings pages
class Home(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER,
                         halign=Gtk.Align.CENTER)
        self.win = win
        self.append(lbl("What are we building?", ["h1"], halign=Gtk.Align.CENTER))
        self.sub = lbl("", ["dim"], halign=Gtk.Align.CENTER)
        self.append(self.sub)
        self.model_panel = ModelPanel(win)
        self.model_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, child=self.model_panel)
        self.model_rev.set_size_request(760, -1)
        self.append(self.model_rev)

        card = vbox(6, css=["composer"])
        card.set_size_request(760, -1)
        self.entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=6,
                                  left_margin=14, right_margin=14)
        kc = Gtk.EventControllerKey()
        kc.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        kc.connect("key-pressed", self._key)
        self.entry.add_controller(kc)
        card.append(Gtk.ScrolledWindow(min_content_height=90, max_content_height=240, propagate_natural_height=True,
                                       child=self.entry, hscrollbar_policy=Gtk.PolicyType.NEVER))
        bar = hbox(6, margin_start=10, margin_end=10, margin_bottom=10)
        self.model_btn = btn("", self.toggle_model_panel, ["chip"], "Choose model")
        bar.append(self.model_btn)
        bar.append(lbl("Thinking", ["dim", "small"], margin_start=6))
        self.think_btns = {}
        for lv in THINK_LEVELS:
            b = btn(THINK_LABELS[lv], lambda lv=lv: win.set_thinking(lv), ["chip"])
            self.think_btns[lv] = b
            bar.append(b)
        bar.append(Gtk.Box(hexpand=True))
        self.key_lbl = lbl("", ["small", "err"])
        bar.append(self.key_lbl)
        bar.append(btn("Start project ↑", self.start, ["accent"]))
        card.append(bar)
        self.append(card)
        self.recent = vbox(2, margin_top=10)
        self.recent.set_size_request(760, -1)
        self.append(self.recent)
        self.refresh()

    def toggle_model_panel(self):
        show = not self.model_rev.get_reveal_child()
        self.model_rev.set_reveal_child(show)
        if show:
            self.model_panel.fill()
            self.model_panel.search.grab_focus()
        else:
            self.entry.grab_focus()

    def _key(self, ctl, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.model_rev.set_reveal_child(False)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not state & Gdk.ModifierType.SHIFT_MASK:
            self.start()
            return True
        return False

    def start(self):
        b = self.entry.get_buffer()
        text = b.get_text(b.get_start_iter(), b.get_end_iter(), False).strip()
        if text:
            b.set_text("", -1)
            self.win.start_from_prompt(text)

    def refresh(self, focus=False):
        cfg = self.win.cfg
        self.sub.set_text("Describe it - slimcode creates the project folder for you in "
                          + cfg["workspace"].replace(str(Path.home()), "~"))
        self.model_btn.set_label(cfg["model"] + "  ▾")
        for lv, b in self.think_btns.items():
            set_on(b, cfg["thinking"] == lv)
        prov = cfg["model"].partition("/")[0]
        self.key_lbl.set_text("" if cfg.connected(prov) else f"needs {prov} API key")
        self.model_panel.fill()
        clear(self.recent)
        items = list_projects(cfg)[:6]
        if items:
            self.recent.append(lbl("Recent", ["dim", "small", "bold"]))
        for name, path in items:
            b = Gtk.Button()
            b.add_css_class("rowbtn")
            r = hbox(10)
            r.append(lbl(name, ["bold"]))
            r.append(lbl(path.replace(str(Path.home()), "~"), ["dim", "small"], hexpand=True,
                         ellipsize=Pango.EllipsizeMode.MIDDLE))
            b.set_child(r)
            b.connect("clicked", lambda *_, p=path: self.win.open_project(p))
            self.recent.append(b)
        if focus:
            self.entry.grab_focus()


def stepper(value, lo, hi, step, on_change):
    box, cur = hbox(6), [value]
    v = lbl(str(value), ["bold"], width_chars=7, xalign=0.5)

    def bump(d):
        cur[0] = max(lo, min(hi, cur[0] + d * step))
        v.set_text(str(cur[0]))
        on_change(cur[0])
    box.append(btn("−", lambda: bump(-1), ["chip"]))
    box.append(v)
    box.append(btn("+", lambda: bump(1), ["chip"]))
    return box


class Settings(Gtk.ScrolledWindow):
    def __init__(self, win):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, hexpand=True)
        self.win = win

    def row(self, title, sub, widget):
        r = hbox(12)
        col = vbox(0, hexpand=True)
        col.append(lbl(title, ["bold"]))
        if sub:
            col.append(lbl(sub, ["dim", "small"], wrap=True))
        r.append(col)
        r.append(widget)
        return r

    def rebuild(self):
        win, cfg = self.win, self.win.cfg
        col = vbox(18, halign=Gtk.Align.CENTER, margin_top=24, margin_bottom=40, margin_start=24, margin_end=24)
        col.set_size_request(740, -1)
        head = hbox(12)
        head.append(btn("← Back", win.back, ["chip"]))
        head.append(lbl("Settings", ["h1"]))
        col.append(head)

        # --- appearance
        card = vbox(10, css=["card"])
        card.append(lbl("Appearance", ["h2"]))
        themes = hbox(8)
        for key in ORDER:
            t = THEMES[key]
            b = Gtk.Button()
            b.add_css_class("chip")
            set_on(b, cfg["theme"] == key)
            inner = hbox(6)
            inner.append(Gtk.Label(use_markup=True, label=f'<span foreground="{t["accent"]}">●</span>'
                                                          f'<span foreground="{t["fg"]}">●</span>'))
            inner.append(lbl(t["name"]))
            b.set_child(inner)
            b.connect("clicked", lambda *_, k=key: win.apply_theme(k))
            themes.append(b)
        card.append(themes)
        col.append(card)

        # --- workspace
        card = vbox(10, css=["card"])
        card.append(lbl("Workspace", ["h2"]))
        card.append(lbl("New projects are created here, by slimcode, from what you describe. "
                        "Anything you drop into this folder shows up in Projects.", ["dim"], wrap=True))
        ws = Gtk.Entry(text=cfg["workspace"], hexpand=True)
        r = hbox(8)
        r.append(ws)
        r.append(btn("Save", lambda: (cfg.__setitem__("workspace", ws.get_text().strip()), cfg.save(),
                                      win.sidebar.refresh_projects(), win.toast("Workspace saved")), ["chip"]))
        card.append(r)
        card.append(lbl("Open a folder from somewhere else", ["bold"], margin_top=6))
        op = Gtk.Entry(placeholder_text="/path/to/folder", hexpand=True)
        r = hbox(8)
        r.append(op)
        r.append(btn("Open", lambda: win.open_project(op.get_text().strip()), ["chip"]))
        card.append(r)
        col.append(card)

        # --- efficiency
        card = vbox(12, css=["card"])
        card.append(lbl("Efficiency", ["h2"]))
        auto = btn("On" if cfg["auto_files"] else "Off", None, ["chip"])
        set_on(auto, cfg["auto_files"])

        def flip():
            cfg["auto_files"] = not cfg["auto_files"]
            cfg.save()
            auto.set_label("On" if cfg["auto_files"] else "Off")
            set_on(auto, cfg["auto_files"])
            win.refresh_pages()
        auto.connect("clicked", lambda *_: flip())
        card.append(self.row("Auto-select files", "Add files named in your prompt, and files the model asks for", auto))

        def setter(key):
            return lambda v: (cfg.__setitem__(key, v), cfg.save(), win.refresh_pages())
        card.append(self.row("Symbol map budget", "Tokens for the overview of files not in context",
                             stepper(cfg["map_tokens"], 0, 8000, 250, setter("map_tokens"))))
        card.append(self.row("History turns", "Past exchanges re-sent with each prompt",
                             stepper(cfg["history_turns"], 0, 20, 1, setter("history_turns"))))
        collapse = btn("On" if cfg["collapse_code"] else "Off", None, ["chip"])
        set_on(collapse, cfg["collapse_code"])

        def flip_collapse():
            cfg["collapse_code"] = not cfg["collapse_code"]
            cfg.save()
            collapse.set_label("On" if cfg["collapse_code"] else "Off")
            set_on(collapse, cfg["collapse_code"])
        collapse.connect("clicked", lambda *_: flip_collapse())
        card.append(self.row("Collapse code in chat", "Code blocks and diffs start folded so they take no space", collapse))
        card.append(self.row("Biggest file to send whole (KB)", "Bigger files are refused - add a part with /add file:100-400",
                             stepper(cfg["max_file_kb"], 50, 8000, 50, setter("max_file_kb"))))
        card.append(self.row("Auto-retry failed requests", "Extra attempts after a network error or a 429/5xx reply (0 = off)",
                             stepper(cfg["retry_attempts"], 0, 8, 1, setter("retry_attempts"))))
        card.append(self.row("Send whole repo below (tokens)", "0 = off. Handy for big-context models like Gemini",
                             stepper(cfg["full_repo_tokens"], 0, 500000, 5000, setter("full_repo_tokens"))))
        col.append(card)

        # --- commands
        card = vbox(12, css=["card"])
        card.append(lbl("Running commands", ["h2"]))
        card.append(lbl("The AI can propose shell commands. Each one asks first (Run / Skip) and never runs sudo. "
                        "'Always allow' on a card adds a simple command here so it runs without asking.",
                        ["dim"], wrap=True))
        card.append(self.row("Command timeout (seconds)", "Long-running commands are stopped after this",
                             stepper(cfg["cmd_timeout"], 5, 1800, 15, setter("cmd_timeout"))))
        for pre in list(cfg["trusted_cmds"]):
            r = hbox(8)
            r.append(lbl(pre, ["mono"], hexpand=True))
            r.append(btn("Remove", lambda p=pre: (cfg["trusted_cmds"].remove(p), cfg.save(), self.rebuild()), ["chip"]))
            card.append(r)
        if not cfg["trusted_cmds"]:
            card.append(lbl("No always-allowed commands.", ["dim", "small"]))
        col.append(card)

        # --- providers
        col.append(lbl("Providers & API keys", ["h2"]))
        for name, p in list(cfg["providers"].items()):
            card = vbox(8, css=["card"])
            top = hbox(8)
            top.append(lbl(name, ["h2"], hexpand=True))
            top.append(lbl("● connected" if cfg.connected(name) else "needs API key",
                           ["ok" if cfg.connected(name) else "dim"]))
            card.append(top)
            key = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="API key", hexpand=True)
            key.set_text(p.get("api_key", ""))
            r = hbox(8)
            r.append(key)
            r.append(btn("Save key", lambda n=name, k=key: (cfg.set_key(n, k.get_text()), win.toast(f"Saved key for {n}"),
                                                           win.refresh_pages(), self.rebuild()), ["chip"]))
            card.append(r)
            url = Gtk.Entry(text=p["base_url"], hexpand=True)
            r = hbox(8)
            r.append(url)
            r.append(btn("Save URL", lambda n=name, u=url: (cfg["providers"][n].__setitem__("base_url", u.get_text().strip().rstrip("/")),
                                                           cfg.save(), win.toast("Saved")), ["chip"]))
            card.append(r)
            count = lbl(f"{len(p['models'])} models", ["dim"], hexpand=True)
            am = Gtk.Entry(placeholder_text="add model id", width_chars=18)
            r = hbox(8)
            r.append(count)
            r.append(am)

            def add_model(n=name, e=am, c=count):
                if e.get_text().strip():
                    cfg.add_model(n, e.get_text().strip())
                    e.set_text("")
                    c.set_text(f"{len(cfg['providers'][n]['models'])} models")
                    win.refresh_pages()

            def fetch(n=name, c=count):
                win.fetch_models(n, lambda m: (win.toast(m), c.set_text(f"{len(cfg['providers'][n]['models'])} models")))
            r.append(btn("Add", add_model, ["chip"]))
            r.append(btn("Fetch list", fetch, ["chip"], "Download the model list from the provider"))
            card.append(r)
            col.append(card)

        card = vbox(8, css=["card"])
        card.append(lbl("Add provider", ["h2"]))
        card.append(lbl("Any OpenAI-compatible endpoint: Groq, LM Studio, vLLM, a company proxy…", ["dim"]))
        nm = Gtk.Entry(placeholder_text="name, e.g. groq", width_chars=16)
        ur = Gtk.Entry(placeholder_text="https://api.groq.com/openai/v1", hexpand=True)
        r = hbox(8)
        r.append(nm)
        r.append(ur)

        def add_provider():
            n, u = nm.get_text().strip(), ur.get_text().strip()
            if n and n.replace("-", "").replace("_", "").isalnum() and u.startswith("http") and n not in cfg["providers"]:
                cfg.add_provider(n, u)
                self.rebuild()
            else:
                win.toast("Need a new unique name and an http(s) URL")
        r.append(btn("Add", add_provider, ["chip"]))
        card.append(r)
        col.append(card)
        self.set_child(col)


# ====================================================================== window
class Window(Gtk.ApplicationWindow):
    def __init__(self, app, cfg):
        super().__init__(application=app, title="Slim Code", default_width=1320, default_height=840)
        self.set_icon_name(APP_ID)
        self.cfg, self.pages, self.current, self.prev_view = cfg, {}, None, "home"
        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.theme = THEMES["claude-dark"]
        self._load_theme(cfg["theme"])

        # own title bar (no GNOME header bar)
        bar = hbox(6, css=["appbar"])
        bar.append(btn("☰", self.toggle_sidebar, tip="Toggle sidebar (Ctrl+B)"))
        bar.append(lbl("Slim Code", ["bold"], margin_start=4))
        self.crumb = lbl("", ["dim"])
        bar.append(self.crumb)
        bar.append(Gtk.Box(hexpand=True))
        bar.append(btn("◐", self.cycle_theme, tip="Next theme"))
        bar.append(btn("⚙", self.toggle_settings, tip="Settings (Ctrl+,)"))
        bar.append(Gtk.WindowControls(side=Gtk.PackType.END))
        self.set_titlebar(Gtk.WindowHandle(child=bar))

        self.sidebar = Sidebar(self)
        self.main = Gtk.Stack(hexpand=True, vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.home, self.settings = Home(self), Settings(self)
        self.main.add_named(self.home, "home")
        self.main.add_named(self.settings, "settings")
        self._pos_timer = 0
        body = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True, resize_start_child=False,
                         shrink_start_child=False, shrink_end_child=False)
        body.set_start_child(self.sidebar)
        body.set_end_child(self.main)
        body.set_position(int(cfg["sidebar_width"]))
        body.connect("notify::position", self._sidebar_moved)
        self.paned = body

        self.toast_lbl = lbl("", ["toast"])
        self.toast_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE, halign=Gtk.Align.CENTER,
                                      valign=Gtk.Align.END, margin_bottom=110, child=self.toast_lbl)
        self.toast_rev.set_can_target(False)
        overlay = Gtk.Overlay(child=body)
        overlay.add_overlay(self.toast_rev)
        self.set_child(overlay)

        kc = Gtk.EventControllerKey()
        kc.connect("key-pressed", self._global_key)
        self.add_controller(kc)

        self.sidebar.refresh_projects()
        last = cfg["last"]
        if last and Path(last).is_dir():
            self.open_project(last)
        else:
            self.home.refresh(True)

    # ---------------------------------------------------------------- theme
    def _load_theme(self, key):
        self.theme = THEMES.get(key, THEMES["claude-dark"])
        css = build_css(self.theme)
        try:
            self.css.load_from_string(css)
        except AttributeError:
            self.css.load_from_data(css.encode())
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", self.theme["dark"])

    def apply_theme(self, key):
        self.cfg["theme"] = key
        self.cfg.save()
        self._load_theme(key)
        for p in self.pages.values():
            p.on_theme()
        if self.main.get_visible_child_name() == "settings":
            self.settings.rebuild()

    def cycle_theme(self):
        self.apply_theme(ORDER[(ORDER.index(self.cfg["theme"]) + 1) % len(ORDER)] if self.cfg["theme"] in ORDER else ORDER[0])
        self.toast(self.theme["name"])

    # ---------------------------------------------------------------- navigation
    def _global_key(self, ctl, keyval, keycode, state):
        if state & Gdk.ModifierType.CONTROL_MASK:
            if keyval == Gdk.KEY_b:
                self.toggle_sidebar()
                return True
            if keyval == Gdk.KEY_comma:
                self.toggle_settings()
                return True
            if keyval == Gdk.KEY_n:
                self.go_home()
                return True
        return False

    def toggle_sidebar(self):
        self.sidebar.set_visible(not self.sidebar.get_visible())

    def _sidebar_moved(self, paned, _):
        if not self.sidebar.get_visible():
            return
        pos = paned.get_position()
        if pos < 200 or pos > 640:
            paned.set_position(max(200, min(640, pos)))
            return
        if self._pos_timer:
            GLib.source_remove(self._pos_timer)
        self._pos_timer = GLib.timeout_add(500, self._save_width, pos)

    def _save_width(self, pos):
        self._pos_timer = 0
        self.cfg["sidebar_width"] = pos
        self.cfg.save()
        return False

    def toast(self, msg, ms=2200):
        self.toast_lbl.set_text(msg)
        self.toast_rev.set_reveal_child(True)
        GLib.timeout_add(ms, lambda: (self.toast_rev.set_reveal_child(False), False)[1])

    def go_home(self):
        self.home.refresh(True)
        self.current = None
        self.crumb.set_text("")
        self.main.set_visible_child_name("home")
        self.sidebar.show_tab("projects")
        self.sidebar.refresh_projects()

    def show_settings(self):
        view = self.main.get_visible_child_name()
        if view != "settings":
            self.prev_view = view
        self.settings.rebuild()
        self.main.set_visible_child_name("settings")

    def toggle_settings(self):
        if self.main.get_visible_child_name() == "settings":
            self.back()
        else:
            self.show_settings()

    def back(self):
        self.main.set_visible_child_name(self.prev_view if self.main.get_child_by_name(self.prev_view) else "home")

    def open_project(self, path):
        path = str(Path(path).expanduser().resolve())
        if not Path(path).is_dir():
            self.toast("Folder not found")
            return None
        page = self.pages.get(path)
        if not page:
            page = ProjectPage(self, path)
            self.pages[path] = page
            self.main.add_named(page, "p:" + path)
            self.sidebar.add_project_panels(page)
            ws = Path(self.cfg["workspace"]).expanduser().resolve()
            if Path(path).parent != ws and path not in self.cfg["projects"]:
                self.cfg["projects"].append(path)
        self.current = page
        self.cfg["last"] = path
        self.cfg.save()
        self.sidebar.select(page)
        self.sidebar.refresh_projects()
        self.crumb.set_text("  ·  " + page.root.name)
        self.main.set_visible_child_name("p:" + path)
        page.entry.grab_focus()
        return page

    def start_from_prompt(self, text):
        """Home screen: create the project folder by itself, open it, send the prompt."""
        page = self.open_project(new_project(self.cfg, text))
        if page:
            self.sidebar.show_tab("files")
            page.submit(text, False)

    # ---------------------------------------------------------------- shared settings actions
    def refresh_pages(self):
        for p in self.pages.values():
            p.update_toolbar()
        self.home.refresh()

    def set_model(self, name):
        prov, _, m = name.partition("/")
        if prov not in self.cfg["providers"] or not m:
            self.toast("Use provider/model")
            return
        self.cfg.add_model(prov, m)
        self.cfg["model"] = name
        self.cfg.save()
        for p in self.pages.values():
            p.model_rev.set_reveal_child(False)
        self.home.model_rev.set_reveal_child(False)
        self.refresh_pages()
        if not self.cfg.connected(prov):
            self.toast(f"Add an API key for {prov}")
            self.show_settings()

    def set_thinking(self, level):
        self.cfg["thinking"] = level
        self.cfg.save()
        self.refresh_pages()

    def fetch_models(self, prov, report):
        if prov not in self.cfg["providers"]:
            report(f"unknown provider {prov}")
            return

        def work():
            try:
                ids = self.cfg.fetch_models(prov)
                ui(report, f"{prov}: {len(ids)} models available")
                ui(self.refresh_pages)
            except Exception as e:
                ui(report, f"fetch failed: {e}")
        threading.Thread(target=work, daemon=True).start()


class App(Gtk.Application):
    def __init__(self, path=None):
        super().__init__(application_id=APP_ID)
        self.path = path
        GLib.set_application_name("Slim Code")

    def do_activate(self):
        win = self.props.active_window or Window(self, Config())
        win.present()
        if self.path:
            win.open_project(self.path)
            self.path = None


def run(path=None):
    sys.exit(App(path).run([sys.argv[0]]))
