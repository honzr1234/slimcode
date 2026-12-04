"""slimcode.themes - palettes and the GTK CSS that gives the app its own look (not GNOME's)."""

THEMES = {
    "claude-dark": dict(name="Claude Dark", dark=True, bg="#262624", side="#1f1e1d", card="#30302e",
                        hover="#3a3a37", fg="#faf9f5", dim="#a09f98", accent="#d97757", accent_fg="#ffffff",
                        border="#3d3d3a", ok="#7fb685", err="#e5736a", info="#6a9bcc"),
    "claude": dict(name="Claude", dark=False, bg="#faf9f5", side="#f0eee6", card="#ffffff",
                   hover="#e8e6dc", fg="#141413", dim="#73726c", accent="#d97757", accent_fg="#ffffff",
                   border="#e3e0d5", ok="#3f8f58", err="#c4423a", info="#3d77b0"),
    "opencode": dict(name="OpenCode", dark=True, bg="#0a0a0a", side="#141414", card="#1e1e1e",
                     hover="#2a2a2a", fg="#eeeeee", dim="#808080", accent="#fab283", accent_fg="#0a0a0a",
                     border="#484848", ok="#7fd88f", err="#e06c75", info="#5c9cf5"),
    "mono-dark": dict(name="Mono Dark", dark=True, bg="#000000", side="#0a0a0a", card="#141414",
                      hover="#222222", fg="#ffffff", dim="#8a8a8a", accent="#ffffff", accent_fg="#000000",
                      border="#2a2a2a", ok="#d0d0d0", err="#ffffff", info="#bdbdbd"),
    "mono-light": dict(name="Mono Light", dark=False, bg="#ffffff", side="#f4f4f4", card="#fafafa",
                       hover="#e8e8e8", fg="#000000", dim="#6b6b6b", accent="#000000", accent_fg="#ffffff",
                       border="#dcdcdc", ok="#333333", err="#000000", info="#444444"),
}
ORDER = ["claude-dark", "claude", "opencode", "mono-dark", "mono-light"]

_STATIC = """
window, window * { font-family: "Inter", "Noto Sans", "Cantarell", sans-serif; font-size: 13px; }
window { background-color: @bg; color: @fg; }
.mono, .mono *, textview.mono text { font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace; font-size: 12px; }

windowhandle, .titlebar { background-color: @side; padding: 0; margin: 0; border: none; box-shadow: none; border-radius: 0; }
.appbar { background-color: @side; border-bottom: 1px solid @border; padding: 0 6px 0 10px; min-height: 40px; }
.appbar button { min-height: 28px; min-width: 28px; padding: 0 8px; }
windowcontrols { margin: 0; padding: 0; }
windowcontrols button { border-radius: 6px; min-width: 30px; }
windowcontrols button.close:hover { background-color: @err; color: #ffffff; }
.sidebar { background-color: @side; }
paned > separator { min-width: 7px; background-color: transparent; background-image: none;
                    box-shadow: inset 1px 0 @border; }
paned > separator:hover { background-color: alpha(@accent, 0.25); }
.webframe { background-color: @card; border: 1px solid @border; border-radius: 12px; overflow: hidden; }

button { background: none; background-color: transparent; border: 1px solid transparent; box-shadow: none;
         text-shadow: none; outline: none; color: @fg; padding: 4px 10px; min-height: 0; min-width: 0;
         border-radius: 8px; }
button:hover { background-color: @hover; }
button:checked, button:active { background-color: @hover; }
button:disabled { opacity: 0.45; }
button.accent { background-color: @accent; color: @accent_fg; font-weight: 600; }
button.accent:hover { background-color: shade(@accent, 1.1); }
button.round { border-radius: 999px; padding: 6px 12px; }
button.chip { border-color: @border; border-radius: 999px; padding: 2px 10px; color: @dim; font-size: 12px; }
button.chip:hover { color: @fg; }
button.chip.on { background-color: alpha(@accent, 0.16); border-color: @accent; color: @accent; }
button.navtab { color: @dim; padding: 4px 10px; border-radius: 6px; font-weight: 600; font-size: 12px; }
button.navtab.on { color: @fg; background-color: @hover; }
button.rowbtn { border-radius: 6px; padding: 3px 6px; }
button.rowbtn.current { background-color: alpha(@accent, 0.16); }
button.ctxdot { color: @dim; font-size: 10px; padding: 2px 6px; }
button.ctxdot.on { color: @accent; }
button.suggest { border-radius: 8px; padding: 5px 8px; }
button.suggest.sel { background-color: alpha(@accent, 0.16); }
button.link { color: @accent; padding: 2px 6px; }

.tabbar { background-color: @bg; border-bottom: 1px solid @border; padding: 4px 8px 0 8px; }
.tab { border-radius: 8px 8px 0 0; }
.tab button { border-radius: 8px 8px 0 0; color: @dim; }
.tab.active { background-color: @card; box-shadow: inset 0 -2px @accent; }
.tab.active button { color: @fg; }

entry, passwordentry { background-color: @card; color: @fg; border: 1px solid @border; border-radius: 8px;
                       padding: 6px 8px; box-shadow: none; outline: none; min-height: 0; }
entry:focus-within, passwordentry:focus-within { border-color: @accent; }
entry text, passwordentry text { background: transparent; color: @fg; }

textview, textview text { background-color: transparent; color: @fg; }
textview.plain, textview.plain text { background-color: transparent; }
.codeview, .codeview text { background-color: @card; }

.card { background-color: @card; border: 1px solid @border; border-radius: 14px; padding: 14px; }
.composer { background-color: @card; border: 1px solid @border; border-radius: 16px; }
.composer:focus-within { border-color: @accent; }
.panel { background-color: @card; border: 1px solid @border; border-radius: 14px; padding: 8px; }
.msg-user { background-color: @card; border: 1px solid @border; border-radius: 14px; padding: 8px 12px; }
.codeblock { background-color: @side; border: 1px solid @border; border-radius: 10px; padding: 8px 10px; }
.diffcard { background-color: @side; border: 1px solid @border; border-radius: 12px; padding: 8px 10px; }

.h1 { font-size: 30px; font-weight: 700; }
.h2 { font-size: 16px; font-weight: 700; }
.bold { font-weight: 600; }
.dim { color: @dim; }
.small { font-size: 11px; }
.accent-text { color: @accent; }
.ok { color: @ok; }
.err { color: @err; }

scrollbar { background: none; }
scrollbar slider { background-color: alpha(@fg, 0.22); border-radius: 8px; min-width: 6px; min-height: 6px; }
scrollbar slider:hover { background-color: alpha(@fg, 0.4); }
separator { background-color: @border; min-width: 1px; min-height: 1px; }
tooltip, tooltip * { background-color: @card; color: @fg; border-radius: 6px; }
.toast { background-color: @fg; color: @bg; border-radius: 999px; padding: 8px 16px; }
"""


def build_css(t: dict) -> str:
    colors = "".join(f"@define-color {k} {t[k]};\n" for k in
                     ("bg", "side", "card", "hover", "fg", "dim", "accent", "accent_fg", "border", "ok", "err", "info"))
    return colors + _STATIC
