"""slimcode.tui - terminal UI. Type / for the command menu, Tab to complete, ctrl+k for models."""
import time
from pathlib import Path

from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .core import (COMMANDS, IMG_MIME, THINK_LEVELS, Config, Session, format_output_message, is_trusted,
                   load_image, risk_note, needs_root, run_command, suggest, trim_output)


class PromptInput(Input):
    BINDINGS = [
        Binding("tab", "complete", "complete", priority=True, show=False),
        Binding("down", "next", "next", priority=True, show=False),
        Binding("up", "prev", "prev", priority=True, show=False),
        Binding("escape", "close_menu", "close", priority=True, show=False),
    ]

    def action_complete(self): self.app.accept_suggestion()
    def action_next(self): self.app.move_suggestion(1)
    def action_prev(self): self.app.move_suggestion(-1)
    def action_close_menu(self): self.app.hide_suggestions()


class ModelPicker(ModalScreen):
    BINDINGS = [("escape", "cancel", "Cancel"), ("down", "focus_list", "")]
    DEFAULT_CSS = """
    ModelPicker { align: center middle; }
    #box { width: 72; height: auto; max-height: 80%; background: #1f1e1d;
           border: round #d97757; padding: 1 2; }
    #models { height: auto; max-height: 18; margin-top: 1; }
    """

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg, self.names = cfg, []

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Label("[b]Select a model[/]   [dim]✓ connected  · needs a key[/]")
            yield Input(placeholder="filter, or type provider/model + Enter to use a new one", id="filter")
            yield OptionList(id="models")

    def on_mount(self):
        self.fill("")
        self.query_one("#filter").focus()

    def fill(self, q):
        ol = self.query_one("#models", OptionList)
        ol.clear_options()
        self.names = []
        for name, ok in self.cfg.model_choices():
            if q.lower() in name.lower():
                ol.add_option(Option(Text(("✓ " if ok else "· ") + name, style="" if ok else "dim")))
                self.names.append(name)
        if self.names:
            ol.highlighted = 0

    def on_input_changed(self, ev):
        ev.stop()
        self.fill(ev.value)

    def on_input_submitted(self, ev):
        ev.stop()
        v = ev.value.strip()
        if self.names:
            self.dismiss(self.names[self.query_one("#models", OptionList).highlighted or 0])
        elif "/" in v:
            self.dismiss(v)

    def on_option_list_option_selected(self, ev):
        ev.stop()
        self.dismiss(self.names[ev.option_index])

    def action_focus_list(self): self.query_one("#models").focus()
    def action_cancel(self): self.dismiss(None)


class ConnectScreen(ModalScreen):
    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ConnectScreen { align: center middle; }
    #cbox { width: 64; height: auto; background: #1f1e1d; border: round #d97757; padding: 1 2; }
    #cbox Input, #cbox Select { margin-top: 1; }
    #btns { margin-top: 1; height: 3; }
    """

    def __init__(self, cfg: Config, prov=None):
        super().__init__()
        self.cfg = cfg
        self.prov = prov if prov in cfg["providers"] else next(iter(cfg["providers"]))

    def compose(self) -> ComposeResult:
        with Vertical(id="cbox"):
            yield Label("[b]Connect a provider[/]")
            yield Select([(p, p) for p in self.cfg["providers"]], value=self.prov,
                         allow_blank=False, id="prov")
            yield Input(placeholder="API key (saved to ~/.config/slimcode/config.json, mode 600)",
                        password=True, id="key")
            with Horizontal(id="btns"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Cancel", id="cancel")

    def on_mount(self): self.query_one("#key").focus()

    def _save(self):
        key = self.query_one("#key", Input).value.strip()
        prov = self.query_one("#prov", Select).value
        if key:
            self.cfg.set_key(prov, key)
            self.dismiss(prov)
        else:
            self.dismiss(None)

    def on_input_submitted(self, ev):
        ev.stop()
        self._save()

    def on_button_pressed(self, ev):
        self._save() if ev.button.id == "save" else self.dismiss(None)

    def action_cancel(self): self.dismiss(None)


class SlimTUI(App):
    CSS = """
    Screen { background: #262624; }
    #title { height: 1; background: #1f1e1d; color: #d97757; padding: 0 1; text-style: bold; }
    #chat { padding: 0 1; }
    .you { color: #d97757; margin-top: 1; }
    .bot { margin-top: 1; }
    #suggest { display: none; height: auto; max-height: 9; background: #30302e;
               border: round #3d3d3a; margin: 0 1; }
    #status { height: 1; background: #1f1e1d; color: #a09f98; padding: 0 1; }
    Input { border: tall #3d3d3a; background: #30302e; }
    Input:focus { border: tall #d97757; }
    """
    BINDINGS = [("ctrl+k", "pick_model", "Models"), ("ctrl+l", "clear_screen", "Clear"),
                ("ctrl+q", "quit", "Quit")]

    def __init__(self, root: Path):
        super().__init__()
        self.cfg = Config()
        self.session = Session(self.cfg, root)
        self.sugg = []
        self.last_req = None
        self.images, self.pending_cmds, self.last_cmd = [], [], None

    def compose(self) -> ComposeResult:
        yield Static(f" Slim Code · {self.session.root.name}", id="title")
        yield VerticalScroll(id="chat")
        yield OptionList(id="suggest")
        yield Static("", id="status")
        yield PromptInput(placeholder="Ask or edit...   type / for commands", id="prompt")
        yield Footer()

    def on_mount(self):
        self.say("[b #d97757]Slim Code[/] - one request per prompt. Type [b]/[/] for commands, "
                 "[b]ctrl+k[/] to pick a model.")
        prov = self.cfg["model"].partition("/")[0]
        if not self.cfg.connected(prov):
            self.say(f"[yellow]No API key for {prov}. Type /connect {prov}[/]")
        self.refresh_status()
        self.query_one("#prompt").focus()

    def say(self, content, cls="bot"):
        w = Static(content, classes=cls)
        chat = self.query_one("#chat")
        chat.mount(w)
        chat.scroll_end(animate=False)
        return w

    def refresh_status(self):
        self.query_one("#status").update(self.session.status())

    def action_clear_screen(self): self.query_one("#chat").remove_children()

    # ---- command menu
    def on_input_changed(self, ev):
        if ev.input.id == "prompt":
            self.update_suggestions(ev.value)

    def update_suggestions(self, value):
        self.sugg = suggest(self.cfg, self.session, value)
        ol = self.query_one("#suggest", OptionList)
        ol.clear_options()
        if not self.sugg:
            ol.display = False
            return
        ol.add_options([Option(Text.assemble((label, "bold #d97757"), ("  " + desc, "dim")))
                        for _, label, desc in self.sugg])
        ol.highlighted = 0
        ol.display = True

    def hide_suggestions(self):
        self.sugg = []
        self.query_one("#suggest").display = False

    def move_suggestion(self, d):
        ol = self.query_one("#suggest", OptionList)
        if self.sugg:
            ol.highlighted = ((ol.highlighted or 0) + d) % len(self.sugg)

    def accept_suggestion(self, idx=None):
        if not self.sugg:
            return
        ol = self.query_one("#suggest", OptionList)
        if idx is None:
            idx = ol.highlighted or 0
        inp = self.query_one("#prompt", Input)
        inp.value = self.sugg[idx][0]
        inp.cursor_position = len(inp.value)
        inp.focus()

    def on_option_list_option_selected(self, ev):
        if ev.option_list.id == "suggest":
            self.accept_suggestion(ev.option_index)

    # ---- input
    def on_input_submitted(self, ev):
        if ev.input.id != "prompt":
            return
        text = ev.value.strip()
        if (self.sugg and text.startswith("/") and " " not in text
                and text not in {c for c, _, _ in COMMANDS}):
            self.accept_suggestion()
            return
        ev.input.value = ""
        self.hide_suggestions()
        if not text:
            return
        if text.startswith("/") and not text.startswith("/ask "):
            self.command(text)
            return
        ask = text.startswith("/ask ")
        if ask:
            text = text[5:]
        self.say(Text("❯ " + text, style="bold #d97757"), "you")
        self.last_req = (text, ask)
        imgs, self.images = self.images, []
        w = self.say(Text("thinking…", style="dim"))
        self.run_turn(text, ask, w, imgs)

    def command(self, text):
        cmd, _, arg = text.partition(" ")
        arg, s, cfg = arg.strip(), self.session, self.cfg
        if cmd == "/add":
            toks = arg.split()
            force = any(x in ("-f", "--force") for x in toks)
            for pat in [x for x in toks if x not in ("-f", "--force")]:
                hits = [f for f in s.repo_files() if f == pat or Path(f).match(pat)] or [pat]
                for h in hits[:40]:
                    ok, msg = s.add_file(h, force)
                    self.say(Text(msg, style="green" if ok else "red"))
        elif cmd == "/drop":
            if arg:
                for pat in arg.split():
                    s.drop(pat)
            else:
                s.drop()
            self.say("[yellow]dropped[/]")
        elif cmd == "/ls":
            self.say("\n".join(sorted(s.files)) or "[dim]no files in context[/]")
        elif cmd == "/model":
            self.set_model(arg) if arg else self.action_pick_model()
        elif cmd == "/think":
            if arg in THINK_LEVELS:
                cfg["thinking"] = arg
                cfg.save()
                self.say(f"thinking: [b]{arg}[/]")
            else:
                self.say("levels: " + ", ".join(THINK_LEVELS))
        elif cmd == "/connect":
            self.push_screen(ConnectScreen(cfg, arg or None), self.after_connect)
        elif cmd == "/provider":
            parts = arg.split()
            if len(parts) == 2:
                cfg.add_provider(parts[0], parts[1])
                self.say(f"[green]added provider {parts[0]}[/] - now /connect {parts[0]}")
            else:
                self.say("usage: /provider <name> <base_url>")
        elif cmd == "/fetch":
            self.fetch(arg or cfg["model"].partition("/")[0])
        elif cmd == "/addmodel":
            prov, _, name = arg.partition("/")
            if prov in cfg["providers"] and name:
                cfg.add_model(prov, name)
                self.say(f"[green]added {arg}[/]")
            else:
                self.say("usage: /addmodel provider/model")
        elif cmd == "/auto":
            cfg["auto_files"] = not cfg["auto_files"]
            cfg.save()
            self.say(f"auto file selection: {'on' if cfg['auto_files'] else 'off'}")
        elif cmd == "/map":
            s.use_map = not s.use_map
            self.say(f"repo map: {'on' if s.use_map else 'off'}")
        elif cmd == "/undo":
            n = s.undo_last()
            self.say(f"[yellow]reverted {n} file(s)[/]" if n else "[dim]nothing to undo[/]")
        elif cmd == "/clear":
            s.history.clear()
            self.say("[yellow]history cleared[/]")
        elif cmd == "/run":
            if arg:
                self.run_cmd(arg)
            else:
                self.say("usage: /run <command>")
        elif cmd == "/image":
            try:
                self.images.append(load_image(arg))
                self.say(f"[green]attached {arg}[/] - sent with your next message")
            except ValueError as e:
                self.say(f"[red]{e}[/]")
        elif cmd == "/approve":
            todo = list(self.pending_cmds) if arg in ("", "all") else \
                   [self.pending_cmds[int(arg) - 1]] if arg.isdigit() and 0 < int(arg) <= len(self.pending_cmds) else []
            for c in todo:
                self.pending_cmds.remove(c)
            if todo:
                self.run_many(todo)
            else:
                self.say("[dim]nothing to approve[/]")
        elif cmd == "/skip":
            self.pending_cmds.clear()
            self.say("[yellow]skipped[/]")
        elif cmd == "/send":
            if self.last_cmd:
                text = format_output_message(*self.last_cmd)
                self.say(Text("❯ (command output)", style="bold #d97757"), "you")
                self.run_turn(text, False, self.say(Text("thinking…", style="dim")), [])
            else:
                self.say("[dim]no command output yet[/]")
        elif cmd == "/retry":
            if self.last_req:
                w = self.say(Text("retrying…", style="dim"))
                self.run_turn(*self.last_req, w, [])
            else:
                self.say("[dim]nothing to retry[/]")
        elif cmd == "/help":
            self.say("\n".join(f"[b #d97757]{c}[/] {a}  [dim]{d}[/]" for c, a, d in COMMANDS))
        else:
            self.say(f"[red]unknown command {cmd}[/]")
        self.refresh_status()

    # ---- models / keys
    def action_pick_model(self):
        self.push_screen(ModelPicker(self.cfg), self.set_model)

    def set_model(self, name):
        if not name:
            return
        prov, _, m = name.partition("/")
        if prov not in self.cfg["providers"] or not m:
            self.say("[red]use provider/model[/]")
            return
        self.cfg.add_model(prov, m)
        self.cfg["model"] = name
        self.cfg.save()
        self.say(f"model: [b]{name}[/]")
        if not self.cfg.connected(prov):
            self.push_screen(ConnectScreen(self.cfg, prov), self.after_connect)
        self.refresh_status()

    def after_connect(self, prov):
        if prov:
            self.say(f"[green]connected {prov}[/]")
        self.refresh_status()

    @work(thread=True)
    def fetch(self, prov):
        ui = self.call_from_thread
        if prov not in self.cfg["providers"]:
            ui(self.say, f"[red]unknown provider {prov}[/]")
            return
        try:
            ids = self.cfg.fetch_models(prov)
            ui(self.say, f"[green]{prov}: {len(ids)} models available - press ctrl+k[/]")
        except Exception as e:
            ui(self.say, f"[red]fetch failed: {e}[/]")

    # ---- shell commands (always with your permission)
    def propose(self, c):
        risk = risk_note(c)
        if needs_root(c):
            self.say(Text(f"✋ needs root, run it yourself: {c}", style="yellow"))
        elif not risk and is_trusted(self.cfg, c):
            self.say(Text(f"▶ auto-allowed: {c}", style="dim"))
            self.run_many([c])
        else:
            self.pending_cmds.append(c)
            n = len(self.pending_cmds)
            self.say(Text.assemble((f"▶ #{n} ", "bold #d97757"), (c, "bold"),
                                   (("   ⚠ " + risk) if risk else "", "yellow"),
                                   (f"   /approve {n}   /skip", "dim")))

    @work(thread=True)
    def run_many(self, cmds):
        ui = self.call_from_thread
        for c in cmds:
            ui(self.say, Text(f"$ {c}", style="bold"))
            res = run_command(c, self.session.root, self.cfg["cmd_timeout"])
            self.last_cmd = (c, res)
            status = "timed out" if res["timed_out"] else f"exit {res['code']}"
            ui(self.say, Panel(Text(trim_output(res["output"]) or "(no output)"), title=status,
                               border_style="green" if res["code"] == 0 else "red"))
        ui(self.say, Text("/send gives the AI this output", style="dim"))

    def run_cmd(self, c):
        self.run_many([c])

    # ---- the request
    @work(thread=True, exclusive=True)
    def run_turn(self, text, ask, widget, images=None):
        ui, last = self.call_from_thread, [0.0]

        def delta(b):
            if time.time() - last[0] > 0.06:
                last[0] = time.time()
                ui(widget.update, Text(b))
                ui(self.query_one("#chat").scroll_end, animate=False)

        try:
            res = self.session.turn(text, ask, delta, lambda s: ui(self.say, Text(s, style="dim")), images=images)
        except Exception as e:
            ui(widget.update, Text(f"error: {e}   (type /retry to send it again)", style="red"))
            return
        ui(widget.update, Markdown(res["text"] or "(no text)"))
        for e in res["edits"]:
            if e["err"]:
                ui(self.say, Panel(Text(e["err"], style="red"), title=f"✗ {e['path']}", border_style="red"))
            else:
                ui(self.say, Panel(Syntax(e["diff"], "diff", theme="ansi_dark"),
                                   title=f"✎ {e['path']}", border_style="green"))
        for c in res.get("commands", []):
            ui(self.propose, c)
        ui(self.refresh_status)


def run(path="."):
    SlimTUI(Path(path)).run()
