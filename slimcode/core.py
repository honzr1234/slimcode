"""slimcode.core - shared engine for the GUI and the TUI.

One request per prompt, SEARCH/REPLACE edits applied locally, tiny symbol map,
local file auto-selection, collapsed history. No tool-calling loops.
"""
import ast
import base64
import difflib
import itertools
import json
import posixpath
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

import httpx

CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "slimcode" / "config.json"

DEFAULTS = {
    "model": "gemini/gemini-2.5-flash",
    "providers": {
        "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                   "key_env": "GEMINI_API_KEY", "api_key": "",
                   "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"]},
        "ollama": {"base_url": "http://localhost:11434/v1", "key_env": "", "api_key": "",
                   "models": ["qwen2.5-coder:7b"]},
        "openai": {"base_url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY",
                   "api_key": "", "models": ["gpt-4o-mini", "gpt-4o"]},
        "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                       "api_key": "", "models": ["deepseek/deepseek-chat"]},
    },
    "workspace": str(Path.home() / "Documents" / "SlimCode"),   # new projects are created here
    "projects": [],          # extra folders opened from outside the workspace
    "last": "",              # last open project
    "theme": "claude-dark",
    "thinking": "auto",      # auto (send nothing) | off | low | medium | high
    "auto_files": True,      # pick files from the prompt locally + honour NEED requests
    "map_tokens": 1000,      # budget for the symbol map
    "history_turns": 6,
    "retry_attempts": 4,     # extra attempts after a network error / 429 / 5xx (0 = off)
    "max_file_kb": 400,      # biggest file /add will send whole (use file:10-200 for a part of bigger ones)
    "collapse_code": True,   # GUI: code blocks and diffs in chat start collapsed
    "sidebar_width": 300,
    "trusted_cmds": [],      # command prefixes that run without asking (simple commands only)
    "cmd_timeout": 120,      # seconds before a running command is stopped
    "full_repo_tokens": 0,   # >0: send the whole repo if it is smaller than this many tokens
}
THINK_LEVELS = ["auto", "off", "low", "medium", "high"]

CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".c", ".h", ".cpp", ".hpp",
            ".java", ".kt", ".cs", ".rb", ".php", ".sh", ".lua", ".swift"}
TEXT_EXT = CODE_EXT | {".md", ".toml", ".json", ".txt", ".yml", ".yaml", ".html", ".css", ".ini", ".cfg"}
IGNORE = {"node_modules", "__pycache__", "venv", ".venv", "target", "dist", "build"}

EDIT_PROMPT = """You are an expert engineer editing code in the user's repo.
Be terse: no preamble, no restating unchanged code, no long explanations.
To change code reply ONLY with SEARCH/REPLACE blocks in exactly this format:

path/to/file.py
<<<<<<< SEARCH
exact existing lines (as few as needed to be unique)
=======
replacement lines
>>>>>>> REPLACE

New file: leave SEARCH empty. Only edit files shown in <files>.
If you need a file you cannot see, reply with just: NEED: path/to/file
(one per line, nothing else).

If a shell command must be run (install, test, build), add a line: RUN: <one-line command>
The user approves each command and you will not see its output unless they send it back.
Never use sudo. Prefer few, safe, non-interactive commands."""
ASK_PROMPT = ("You are an expert engineer answering questions about the user's code. "
              "Be concise and precise. Do not output SEARCH/REPLACE blocks.")

COMMANDS = [
    ("/add", "[-f] <files | file:10-200>", "add files or a line range (-f forces text)"),
    ("/drop", "[files]", "remove files from the context"),
    ("/ls", "", "list files in the context"),
    ("/model", "[provider/model]", "pick the model"),
    ("/think", "[level]", "thinking level: auto, off, low, medium, high"),
    ("/connect", "[provider]", "set an API key"),
    ("/provider", "<name> <url>", "add an OpenAI-compatible provider"),
    ("/fetch", "[provider]", "download the provider's model list"),
    ("/addmodel", "<provider/model>", "add a model id by hand"),
    ("/auto", "", "toggle automatic file selection"),
    ("/map", "", "toggle the repo map"),
    ("/ask", "<question>", "ask without editing files"),
    ("/run", "<command>", "run a shell command in the project"),
    ("/image", "<path>", "attach an image to your next message"),
    ("/approve", "[n|all]", "(terminal) run proposed commands"),
    ("/skip", "", "(terminal) dismiss proposed commands"),
    ("/send", "", "(terminal) send the last command output to the AI"),
    ("/undo", "", "revert the last edits"),
    ("/retry", "", "resend the last request"),
    ("/clear", "", "forget chat history"),
    ("/help", "", "show commands"),
]

_STOP = {"a", "an", "the", "me", "i", "please", "can", "you", "want", "to", "make", "create",
         "build", "write", "need", "my", "new", "some", "simple", "that", "for", "of", "and", "with"}


def est_tokens(s: str) -> int:
    return len(s) // 4


# ------------------------------------------------------------------ config
class Config:
    def __init__(self):
        self.data = json.loads(json.dumps(DEFAULTS))
        if CONFIG_PATH.exists():
            try:
                for k, v in json.loads(CONFIG_PATH.read_text()).items():
                    if k == "providers":
                        for n, p in v.items():
                            self.data["providers"].setdefault(n, {}).update(p)
                    else:
                        self.data[k] = v
            except Exception:
                pass
        if os.environ.get("SLIMCODE_MODEL"):
            self.data["model"] = os.environ["SLIMCODE_MODEL"]

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def save(self):
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(self.data, indent=2))
        CONFIG_PATH.chmod(0o600)

    def key(self, prov):
        p = self.data["providers"].get(prov, {})
        return p.get("api_key") or (os.environ.get(p["key_env"], "") if p.get("key_env") else "")

    def connected(self, prov):
        p = self.data["providers"].get(prov)
        if not p:
            return False
        local = any(x in p["base_url"] for x in ("localhost", "127.0.0.1"))
        return bool(self.key(prov)) or local

    def set_key(self, prov, key):
        self.data["providers"][prov]["api_key"] = key.strip()
        self.save()

    def add_provider(self, name, base_url):
        self.data["providers"][name] = {"base_url": base_url.rstrip("/"), "key_env": "",
                                        "api_key": "", "models": []}
        self.save()

    def add_model(self, prov, name):
        ms = self.data["providers"][prov]["models"]
        if name not in ms:
            ms.append(name)
        self.save()

    def model_choices(self):
        """[(provider/model, connected)] - connected providers first."""
        out = [(f"{p}/{m}", self.connected(p)) for p, d in self.data["providers"].items()
               for m in d["models"]]
        return sorted(out, key=lambda x: not x[1])

    def fetch_models(self, prov):
        p = self.data["providers"][prov]
        h = {"Authorization": "Bearer " + self.key(prov)} if self.key(prov) else {}
        r = httpx.get(p["base_url"].rstrip("/") + "/models", headers=h, timeout=20)
        r.raise_for_status()
        ids = {(m.get("id") or "").removeprefix("models/") for m in r.json().get("data", [])}
        ids.discard("")
        p["models"] = sorted(set(p["models"]) | ids)
        self.save()
        return sorted(ids)


# ------------------------------------------------------------------ projects (workspace)
def slugify(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP][:4]
    return "-".join(words)[:40].strip("-") or time.strftime("project-%Y%m%d-%H%M")


def new_project(cfg: Config, text: str, explicit: bool = False) -> str:
    """Create a project folder inside the workspace by itself. Name comes from the prompt (free, local)."""
    ws = Path(cfg["workspace"]).expanduser()
    ws.mkdir(parents=True, exist_ok=True)
    base = (re.sub(r"[^\w.-]+", "-", text.strip()).strip("-") if explicit else slugify(text)) or slugify("")
    p, n = ws / base, 2
    while p.exists():
        p = ws / f"{base}-{n}"
        n += 1
    p.mkdir()
    try:
        subprocess.run(["git", "init", "-q", str(p)], check=True, capture_output=True)
    except Exception:
        pass
    return str(p)


def list_projects(cfg: Config):
    """[(name, path)] - everything in the workspace plus folders opened from elsewhere, newest first."""
    ws = Path(cfg["workspace"]).expanduser()
    items = []
    if ws.is_dir():
        items = [(p.stat().st_mtime, p) for p in ws.iterdir() if p.is_dir() and not p.name.startswith(".")]
    for e in cfg["projects"]:
        p = Path(e)
        if p.is_dir() and all(p != q for _, q in items):
            items.append((p.stat().st_mtime, p))
    items.sort(key=lambda x: -x[0])
    return [(p.name, str(p)) for _, p in items]


# ------------------------------------------------------------------ repo helpers
_files_cache: dict = {}


def repo_files(root: Path):
    hit = _files_cache.get(root)
    if hit and time.time() - hit[0] < 3:
        return hit[1]
    try:   # tracked + untracked (but not ignored) files
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard"],
                             capture_output=True, text=True, check=True).stdout.split("\n")
        res = sorted({f for f in out if f and (root / f).is_file()})
    except Exception:
        res = []
        for p in root.rglob("*"):
            parts = p.relative_to(root).parts
            if p.is_file() and not any(x in IGNORE or x.startswith(".") for x in parts):
                res.append("/".join(parts))
        res.sort()
    _files_cache[root] = (time.time(), res)
    return res


_GENERIC = re.compile(r"^\s*(?:export\s+)?(?:pub\s+)?(?:async\s+)?(?:function|class|fn|func|def|struct|interface|impl|type)\s+\w+[^\n{;]*", re.M)
_NAME = re.compile(r"(?:function|class|fn|func|def|struct|interface|impl|type)\s+(\w+)")


def symbol_name(line: str):
    m = _NAME.search(line)
    return m.group(1) if m else None


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


_TEXT_BYTES = bytes([7, 8, 9, 10, 12, 13, 27]) + bytes(range(32, 256))
_MAGIC = (b"\x89PNG", b"%PDF", b"PK\x03\x04", b"\x7fELF", b"\x1f\x8b", b"GIF8", b"\xff\xd8\xff", b"SQLite format")


def binary_reason_bytes(chunk: bytes):
    """None if the bytes look like text, else a short reason. Tolerates UTF-8/16 BOMs, cp1250, a few stray NULs."""
    if not chunk or chunk.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return None
    if chunk.startswith(_MAGIC):
        return "known binary format"
    bad = len(chunk.translate(None, _TEXT_BYTES))
    if bad / len(chunk) > 0.10:
        return f"{bad * 100 // len(chunk)}% control bytes"
    return None


def binary_reason(path: Path):
    try:
        with path.open("rb") as fh:
            return binary_reason_bytes(fh.read(8192))
    except OSError:
        return "unreadable"


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8", "replace").replace("\x00", "")


def outline(path: Path):
    try:
        if path.stat().st_size > 1_000_000:       # never parse huge files
            return []
        src = path.read_text(errors="ignore")
    except Exception:
        return []
    if path.suffix == ".py":
        try:
            out = []
            for n in ast.parse(src).body:
                if isinstance(n, ast.ClassDef):
                    out.append(f"class {n.name}")
                    out += [f"  def {m.name}" for m in n.body
                            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append(f"def {n.name}")
            return out[:40]
        except SyntaxError:
            pass
    return [m.group(0).strip()[:80] for m in _GENERIC.finditer(src)][:40]


# ------------------------------------------------------------------ project web (dependency graph)
GRAPH_EXT = CODE_EXT | {".html", ".css"}
GRAPH_MAX = 200
_JS_IMPORT = re.compile(r"""(?:from|import|require\()\s*\(?\s*['"](\.{1,2}(?:/[^'"]*)?)['"]""")
_C_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
_HTML_REF = re.compile(r"""(?:src|href)=["']([^"':?#]+)["']""")


def build_graph(root, files):
    """Files as nodes, imports/includes/references as edges. -> {"nodes": [...], "edges": [(i, j)], "truncated": bool}"""
    root = Path(root)
    allf = [f for f in files if Path(f).suffix in GRAPH_EXT]
    files = allf[:GRAPH_MAX]
    idx = {f: i for i, f in enumerate(files)}
    mods = {}
    for f in files:
        mods.setdefault(f.rsplit(".", 1)[0], f)
        if Path(f).name == "__init__.py":
            mods.setdefault(posixpath.dirname(f), f)

    def py_find(cand):
        for pre in ("", "src/"):
            if pre + cand in mods:
                return mods[pre + cand]
        hits = [k for k in mods if k.endswith("/" + cand)]
        return mods[min(hits, key=len)] if hits else None

    def py_edges(f, src):
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return set()
        out, d = set(), posixpath.dirname(f)
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                out.update(t for a in n.names if (t := py_find(a.name.replace(".", "/"))))
            elif isinstance(n, ast.ImportFrom):
                mod = (n.module or "").replace(".", "/")
                if n.level:
                    base = d
                    for _ in range(n.level - 1):
                        base = posixpath.dirname(base)
                    cands = [posixpath.normpath(posixpath.join(base, mod)) if mod else base]
                    cands += [posixpath.normpath(posixpath.join(base, mod, a.name)) for a in n.names]
                    out.update(mods[x] for x in cands if x in mods)
                else:
                    if mod and (t := py_find(mod)):
                        out.add(t)
                    out.update(t for a in n.names if (t := py_find((mod + "/" if mod else "") + a.name)))
        return out

    def rel_find(f, spec, exts):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(f), spec))
        return next((base + e for e in exts if base + e in idx), None)

    stems = {}
    for f in files:
        s = Path(f).stem.lower()
        if len(s) >= 4:
            stems.setdefault(s, []).append(f)

    edges = set()
    for f in files:
        p = root / f
        try:
            if p.stat().st_size > 300_000:
                continue
            src = p.read_text(errors="ignore")
        except OSError:
            continue
        ext, targets = Path(f).suffix, set()
        if ext == ".py":
            targets = py_edges(f, src)
        elif ext in (".js", ".ts", ".tsx", ".jsx"):
            for m in _JS_IMPORT.finditer(src):
                if t := rel_find(f, m.group(1), ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", "/index.ts", "/index.tsx", "/index.js")):
                    targets.add(t)
        elif ext in (".c", ".h", ".cpp", ".hpp"):
            for m in _C_INCLUDE.finditer(src):
                t = rel_find(f, m.group(1), ("",)) or next((x for x in files if posixpath.basename(x) == posixpath.basename(m.group(1))), None)
                if t:
                    targets.add(t)
        elif ext == ".html":
            for m in _HTML_REF.finditer(src):
                if t := rel_find(f, m.group(1), ("",)):
                    targets.add(t)
        elif ext != ".css":      # languages without an import resolver: link files that mention each other
            low = {w.lower() for w in re.findall(r"[A-Za-z_]\w{3,}", src)}
            targets = {t for s, fs in stems.items() if s in low for t in fs}
            targets = set(sorted(targets)[:8])
        for t in targets:
            if t != f and t in idx:
                edges.add((min(idx[f], idx[t]), max(idx[f], idx[t])))
    nodes = []
    for f in files:
        try:
            size = (root / f).stat().st_size
        except OSError:
            size = 0
        nodes.append({"id": f, "size": size, "syms": outline(root / f)[:8],
                      "dir": f.split("/", 1)[0] if "/" in f else "."})
    return {"nodes": nodes, "edges": sorted(edges)[:900], "truncated": len(allf) > len(files)}


# ------------------------------------------------------------------ edits
def parse_blocks(text: str):
    lines, blocks, last, i = text.split("\n"), [], "", 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip() == "<<<<<<< SEARCH":
            s, r = [], []
            i += 1
            while i < len(lines) and lines[i].strip() != "=======":
                s.append(lines[i]); i += 1
            i += 1
            while i < len(lines) and lines[i].strip() != ">>>>>>> REPLACE":
                r.append(lines[i]); i += 1
            blocks.append((last, "\n".join(s), "\n".join(r)))
        elif ln.strip() and not ln.strip().startswith("```"):
            last = ln.strip().strip("`*:").strip()
        i += 1
    return blocks


def strip_blocks(text: str) -> str:
    had_edits = "<<<<<<< SEARCH" in text
    text = re.sub(r"<<<<<<< SEARCH\n.*?>>>>>>> REPLACE\n?", "(edit)\n", text, flags=re.S)
    text = re.sub(r"^(NEED|RUN):.*$", "", text, flags=re.M)
    if had_edits:   # the fences around edit blocks are noise; real code fences in answers stay
        text = re.sub(r"^```\w*\s*$", "", text, flags=re.M)
    text = re.sub(r"```\w*\n\s*```", "", text)          # fences left empty after removing RUN lines
    return text.strip()


def compute_edit(root: Path, rel: str, search: str, replace: str):
    p = (root / rel).resolve()
    if root not in p.parents:
        return None, None, "path outside project"
    if p.exists() and p.stat().st_size > 5_000_000:
        return None, None, "file too large to edit"
    old = p.read_text() if p.exists() else None
    if not search.strip():
        if old is None:
            return None, replace + "\n", None
        return old, old + ("" if old.endswith("\n") else "\n") + replace + "\n", None
    if old is None:
        return None, None, "file not found"
    if search in old:
        return old, old.replace(search, replace, 1), None
    ol, sl = old.split("\n"), [x.strip() for x in search.split("\n")]
    n = len(sl)
    for k in range(len(ol) - n + 1):
        if [x.strip() for x in ol[k:k + n]] == sl:
            return old, "\n".join(ol[:k] + replace.split("\n") + ol[k + n:]), None
    return old, None, "SEARCH text not found"


# ------------------------------------------------------------------ images
IMG_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def load_image(path, max_bytes=8_000_000):
    """Read an image file -> {"mime", "data" (base64)} for a vision-capable model."""
    p = Path(path).expanduser()
    mime = IMG_MIME.get(p.suffix.lower())
    if not mime:
        raise ValueError("not an image (png, jpg, webp or gif)")
    if not p.is_file():
        raise ValueError(f"not found: {path}")
    if p.stat().st_size > max_bytes:
        raise ValueError(f"image is {human(p.stat().st_size)} - the limit is 8 MB")
    return {"mime": mime, "data": base64.b64encode(p.read_bytes()).decode()}


# ------------------------------------------------------------------ shell commands (always with the user's permission)
INTERPRETERS = {"python", "python3", "node", "bash", "sh", "zsh", "ruby", "perl", "php", "deno", "bun", "env", "xargs", "eval", "exec"}
TWO_WORD = {"git", "npm", "pnpm", "yarn", "cargo", "go", "docker", "pip", "pip3", "make", "systemctl", "flatpak"}
_ROOT = re.compile(r"(^|[;&|(]\s*)(sudo|doas|su)\b")
_RISKY = [
    (r"\b(rm|rmdir|unlink|shred)\b", "deletes files"),
    (r"\b(mkfs|wipefs|fdisk|parted)\b|\bdd\s+if=", "can destroy disks"),
    (r"(curl|wget)[^|;]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "pipes a download into a shell"),
    (r"\bch(mod|own)\s+-R", "changes permissions recursively"),
    (r">\s*/dev/(sd|nvme|mmcblk)", "writes to a disk device"),
    (r"\bgit\s+(push|reset\s+--hard|clean\s+-\w*f|checkout\s+--\s)", "can overwrite or discard work"),
    (r":\(\)\s*\{", "fork bomb"),
    (r"\b(shutdown|reboot|poweroff|halt)\b", "shuts the machine down"),
]


def needs_root(cmd: str) -> bool:
    return bool(_ROOT.search(cmd))


def risk_note(cmd: str):
    for pat, why in _RISKY:
        if re.search(pat, cmd):
            return why
    return None


def trust_prefix(cmd: str) -> str:
    w = cmd.split()
    if not w:
        return cmd
    if w[0] in INTERPRETERS:
        return cmd                       # interpreters can run anything: trust only this exact command
    return " ".join(w[:2]) if w[0] in TWO_WORD and len(w) > 1 else w[0]


def is_trusted(cfg, cmd: str) -> bool:
    """Runs without asking only if it matches a trusted prefix AND has no shell tricks (; | & > $ ` ( ) newline)."""
    if risk_note(cmd) or needs_root(cmd) or re.search(r"[;&|<>`$()\\\n]", cmd):
        return False
    return any(cmd == p or cmd.startswith(p + " ") for p in cfg["trusted_cmds"])


def parse_commands(text: str):
    return [m.group(1).strip() for m in re.finditer(r"^RUN:\s*(.+?)\s*$", text, re.M)][:5]


def run_command(cmd, cwd, timeout=120, on_output=None, cancel=lambda: False, keep=200_000):
    """Run one shell command in cwd. No stdin, output ring-buffered (memory-safe), killable, with a timeout."""
    env = dict(os.environ, TERM="dumb", PAGER="cat", GIT_PAGER="cat", NO_COLOR="1")
    t0 = time.time()
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=env, start_new_session=True)
    except OSError as e:
        return {"code": -1, "output": f"could not start: {e}", "timed_out": False, "cancelled": False, "seconds": 0.0}
    state = {"buf": "", "dropped": False}

    def reader():
        for chunk in iter(lambda: proc.stdout.read1(4096), b""):
            buf = state["buf"] + chunk.decode("utf-8", "replace")
            if len(buf) > keep:
                buf, state["dropped"] = buf[-keep:], True
            state["buf"] = buf
            if on_output:
                on_output(("[… earlier output dropped …]\n" if state["dropped"] else "") + buf)
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    timed_out = cancelled = False
    while proc.poll() is None:
        if cancel():
            cancelled = True
        elif time.time() - t0 > timeout:
            timed_out = True
        if cancelled or timed_out:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except OSError:
                    break
                try:
                    proc.wait(2)
                    break
                except subprocess.TimeoutExpired:
                    continue
            break
        time.sleep(0.05)
    th.join(2)
    out = ("[… earlier output dropped …]\n" if state["dropped"] else "") + state["buf"]
    return {"code": proc.returncode, "output": out, "timed_out": timed_out, "cancelled": cancelled,
            "seconds": time.time() - t0}


def trim_output(out: str, head=500, tail=3000) -> str:
    out = out.strip()
    if len(out) <= head + tail:
        return out
    return out[:head] + f"\n[… {len(out) - head - tail} chars omitted …]\n" + out[-tail:]


def format_output_message(cmd, res) -> str:
    st = "timed out" if res.get("timed_out") else f"exit {res.get('code')}"
    return f"I ran `{cmd}` ({st}). Output:\n```\n{trim_output(res.get('output', '')) or '(no output)'}\n```"


# ------------------------------------------------------------------ session
RETRY_CODES = {408, 409, 425, 429, 500, 502, 503, 504, 529}
NET_ERRORS = (getattr(httpx, "TransportError", OSError), OSError)


def clean_error(text: str) -> str:
    """Provider error bodies are JSON (sometimes a list). Show just the human message."""
    def dig(d):
        if isinstance(d, list):
            for x in d:
                if m := dig(x):
                    return m
            return None
        if isinstance(d, dict):
            e = d.get("error", d)
            if isinstance(e, str):
                return e
            if isinstance(e, dict):
                return e.get("message") or e.get("detail") or e.get("status")
            return d.get("message") or d.get("detail")
        return None
    try:
        msg = dig(json.loads(text))
    except Exception:
        msg = None
    return " ".join((msg or text or "").split())[:300]


class RequestError(RuntimeError):
    """A failed model request. retryable=True for network problems, 429 and 5xx."""

    def __init__(self, msg, retryable=False, retry_after=None, status=None):
        super().__init__(msg)
        self.retryable, self.retry_after, self.status = retryable, retry_after, status


class Session:
    """One project: its context files, history, undo stack and requests."""

    def __init__(self, cfg: Config, root):
        self.cfg = cfg
        self.root = Path(root).resolve()
        self.files: set = set()
        self.ranges: dict = {}          # rel -> (first_line, last_line) for partial adds
        self.history: list = []
        self.undo_stack: list = []
        self.use_map = True
        self.cancel = False
        self.last = (0, 0, 0)       # in, out, cached
        self.total = [0, 0]
        self._outlines: dict = {}

    # -- files
    def repo_files(self):
        return repo_files(self.root)

    def add_file(self, spec, force=False):
        """Add a file (or 'file:10-200' line range) to the context. -> (ok, message). Never loads big files."""
        rel, rng = spec, None
        if m := re.match(r"^(.*):(\d+)-(\d+)$", spec):
            rel, rng = m.group(1), (int(m.group(2)), int(m.group(3)))
        p = self.safe(rel)
        if not p:
            return False, f"not found: {rel}"
        why = None if force else binary_reason(p)
        if why:
            return False, f"{rel} looks binary ({why}) - not added. If it really is text: /add -f {rel}"
        size = p.stat().st_size
        if rng:
            a, b = rng
            if b < a or b - a >= 5000:
                return False, "line range must be 1-5000 lines, e.g. file:100-400"
            self.ranges[rel] = rng
            self.files.add(rel)
            return True, f"+ {rel} (lines {a}-{b})"
        limit = self.cfg["max_file_kb"] * 1024
        if size > limit:
            return False, (f"{rel} is {human(size)} (~{size // 4:,} tokens) - too big to send whole. "
                           f"Add a part instead: /add {rel}:1-400")
        self.ranges.pop(rel, None)
        self.files.add(rel)
        return True, f"+ {rel} (~{size // 4:,} tokens)"

    def drop(self, pat=None):
        if pat is None:
            self.files.clear()
        else:
            self.files = {f for f in self.files if not (f == pat or Path(f).match(pat))}
        self.ranges = {k: v for k, v in self.ranges.items() if k in self.files}

    def read_ctx(self, f):
        """Read a context file with a hard memory cap (streams line ranges, truncates the rest)."""
        p, limit = self.root / f, self.cfg["max_file_kb"] * 1024
        try:
            if f in self.ranges:
                a, b = self.ranges[f]
                with p.open("r", errors="replace") as fh:
                    return "".join(itertools.islice(fh, a - 1, b)).replace("\x00", "")
            with p.open("rb") as fh:
                data = fh.read(limit + 1)
            return decode_text(data[:limit]) + ("\n…[file truncated]" if len(data) > limit else "")
        except OSError:
            return ""

    def safe(self, rel):
        p = (self.root / rel).resolve()
        return p if (self.root in p.parents and p.is_file()) else None

    def _outline(self, f):
        p = self.root / f
        mt = p.stat().st_mtime
        c = self._outlines.get(f)
        if not c or c[0] != mt:
            c = self._outlines[f] = (mt, outline(p) if p.suffix in CODE_EXT else [])
        return c[1]

    def repo_map(self):
        budget, out, size = self.cfg["map_tokens"] * 4, [], 0
        for f in self.repo_files():
            if f in self.files or not (self.root / f).exists() or (self.root / f).suffix not in CODE_EXT:
                continue
            block = f + ":\n" + "".join(f"  {s}\n" for s in self._outline(f))
            if size + len(block) > budget:
                out.append("...(map truncated)\n")
                break
            out.append(block)
            size += len(block)
        return "".join(out)

    def context_files(self):
        limit = self.cfg["full_repo_tokens"]
        if limit:
            cap = self.cfg["max_file_kb"] * 1024
            allf = [f for f in self.repo_files()
                    if (self.root / f).suffix in CODE_EXT and (self.root / f).stat().st_size <= cap]
            if sum((self.root / f).stat().st_size for f in allf) // 4 <= limit:
                return sorted(set(allf) | self.files)
        return sorted(self.files)

    def autoselect(self, text):
        """Pick likely files from the prompt, locally - zero extra tokens."""
        words = {w.strip(".") for w in re.findall(r"[\w./-]{3,}", text.lower())}
        scores = {}
        for f in self.repo_files():
            p = self.root / f
            if f in self.files or p.suffix not in TEXT_EXT or not p.exists() or p.stat().st_size > 60_000:
                continue
            low, base, stem = f.lower(), Path(f).name.lower(), Path(f).stem.lower()
            s = 0
            if low in words or base in words:
                s += 10
            elif len(stem) >= 4 and stem in words:
                s += 6
            for line in self._outline(f):
                n = symbol_name(line)
                if n and len(n) >= 4 and n.lower() in words:
                    s += 2
            if s:
                scores[f] = s
        return [f for f, _ in sorted(scores.items(), key=lambda x: -x[1])[:5]]

    # -- prompt
    def system_message(self, ask=False):
        parts = [ASK_PROMPT if ask else EDIT_PROMPT]
        if self.use_map and (m := self.repo_map()):
            parts.append("<repo_map>\n" + m + "</repo_map>")
        body = []
        for f in self.context_files():
            label = f" (lines {self.ranges[f][0]}-{self.ranges[f][1]})" if f in self.ranges else ""
            body.append(f"{f}{label}\n```\n{self.read_ctx(f)}\n```")
        if body:
            parts.append("<files>\n" + "\n".join(body) + "\n</files>")
        return "\n\n".join(parts)

    def build_messages(self, text, ask):
        msgs = [{"role": "system", "content": self.system_message(ask)}]
        for role, content in self.history[-self.cfg["history_turns"] * 2:]:
            msgs.append({"role": role, "content": content})
        imgs = getattr(self, "_images", None) or []
        if imgs:     # images are sent with this turn only (never stored in history)
            content = [{"type": "text", "text": text}] + [
                {"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['data']}"}} for i in imgs]
        else:
            content = text
        msgs.append({"role": "user", "content": content})
        return msgs

    # -- network
    def _stream(self, messages):
        prov, _, name = self.cfg["model"].partition("/")
        p = self.cfg["providers"].get(prov)
        if not p:
            raise RuntimeError(f"unknown provider '{prov}' - pick a model first")
        if not self.cfg.connected(prov):
            raise RuntimeError(f"no API key for {prov} - add one in Settings")
        headers = {"Authorization": "Bearer " + self.cfg.key(prov)} if self.cfg.key(prov) else {}
        level = self.cfg["thinking"]
        use = {"usage": True, "think": level != "auto"}
        try:
            for _ in range(3):
                body = {"model": name, "messages": messages, "stream": True}
                if use["usage"]:
                    body["stream_options"] = {"include_usage": True}
                if use["think"]:
                    body["reasoning_effort"] = ("minimal" if prov == "openai" else "none") if level == "off" else level
                with httpx.stream("POST", p["base_url"].rstrip("/") + "/chat/completions", json=body,
                                  headers=headers, timeout=httpx.Timeout(30.0, read=None)) as r:
                    if r.status_code != 200:
                        r.read()
                        t = r.text
                        if r.status_code == 400:      # provider dislikes an optional field: drop it, retry
                            if use["usage"] and "stream_options" in t:
                                use["usage"] = False
                                continue
                            if use["think"] and "reasoning" in t.lower():
                                use["think"] = False
                                continue
                        wait = None
                        try:
                            wait = min(30, int(float(getattr(r, "headers", {}).get("retry-after", ""))))
                        except (ValueError, TypeError, AttributeError):
                            pass
                        raise RequestError(clean_error(t) or f"HTTP {r.status_code}", r.status_code in RETRY_CODES, wait,
                                           r.status_code)
                    for line in r.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        obj = json.loads(data)
                        if obj.get("usage"):
                            yield "usage", obj["usage"]
                        for ch in obj.get("choices") or []:
                            if d := (ch.get("delta") or {}).get("content"):
                                yield "text", d
                    return
        except NET_ERRORS as e:
            raise RequestError(f"connection problem: {e}", True) from e

    def _request_retry(self, text, ask, on_delta, note):
        """Auto-retry transient failures (network, 429, 5xx) with a short back-off."""
        tries = max(0, int(self.cfg["retry_attempts"])) + 1
        for attempt in range(tries):
            try:
                return self._request(text, ask, on_delta)
            except RequestError as e:
                if not e.retryable or attempt == tries - 1 or self.cancel:
                    raise
                wait = e.retry_after or (2, 6, 12, 20, 30)[min(attempt, 4)]
                note(f"{str(e)[:110]} - retrying in {wait}s ({attempt + 1}/{tries - 1})")
                for _ in range(wait * 10):
                    if self.cancel:
                        return "", (0, 0, 0)
                    time.sleep(0.1)
        return "", (0, 0, 0)

    def _request(self, text, ask, on_delta):
        msgs = self.build_messages(text, ask)
        buf, usage = "", {}
        for kind, val in self._stream(msgs):
            if self.cancel:
                break
            if kind == "usage":
                usage = val
            else:
                buf += val
                if on_delta:
                    on_delta(buf)
        i = usage.get("prompt_tokens") or est_tokens(json.dumps(msgs))
        o = usage.get("completion_tokens") or est_tokens(buf)
        c = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
        return buf, (i, o, c)

    # -- the one public call
    def turn(self, text, ask=False, on_delta=None, on_note=None, images=None):
        """Blocking. Returns {"text", "edits", "usage"}. Run it in a thread."""
        note = on_note or (lambda s: None)
        self.cancel = False
        self._images = images or []
        if self.cfg["auto_files"]:
            added = self.autoselect(text)
            if added:
                self.files.update(added)
                note("auto-added " + ", ".join(added))
        tin = tout = tcached = 0
        buf = ""
        for _ in range(3):                      # at most 2 extra rounds for NEED requests
            buf, (i, o, c) = self._request_retry(text, ask, on_delta, note)
            tin, tout, tcached = tin + i, tout + o, tcached + c
            needs = [f for f in re.findall(r"^NEED:\s*(\S+)", buf, re.M)
                     if self.safe(f) and f not in self.files]
            if needs and not ask and not parse_blocks(buf) and not self.cancel:
                if self.cfg["auto_files"]:
                    added = []
                    for f in needs:
                        ok, msg = self.add_file(f)
                        if ok:
                            added.append(f)
                        else:
                            note(msg)
                    if added:
                        note("model asked for " + ", ".join(added) + " - added, retrying")
                        continue
                    break
                note("model wants: " + ", ".join(needs) + " (auto-select is off; add them)")
            break
        self.last = (tin, tout, tcached)
        self.total[0] += tin
        self.total[1] += tout
        if self.cancel:
            note("stopped")
            self._images = []
            return {"text": strip_blocks(buf), "edits": [], "commands": [], "usage": self.last}
        edits = [] if ask else self.apply(buf)
        commands = [] if ask else parse_commands(buf)
        collapsed = re.sub(r"<<<<<<< SEARCH\n.*?>>>>>>> REPLACE\n?", "[edit applied]\n", buf, flags=re.S)
        collapsed = re.sub(r"^RUN:\s*(.+)$", r"[proposed command: \1]", collapsed, flags=re.M)
        self.history += [("user", text + (" [image attached]" if self._images else "")), ("assistant", collapsed[:700])]
        self._images = []
        return {"text": strip_blocks(buf), "edits": edits, "commands": commands, "usage": self.last}

    def apply(self, buf):
        results, undo = [], []
        for rel, search, replace in parse_blocks(buf):
            old, new, err = compute_edit(self.root, rel, search, replace)
            if err:
                results.append({"path": rel, "err": err, "diff": "", "created": False})
                continue
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(new)
            undo.append((rel, old))
            self.files.add(rel)
            _files_cache.pop(self.root, None)
            diff = "".join(difflib.unified_diff((old or "").splitlines(True), new.splitlines(True),
                                                rel, rel, n=2))
            results.append({"path": rel, "err": None, "diff": diff, "created": old is None})
        if undo:
            self.undo_stack.append(undo)
        return results

    def undo_last(self):
        if not self.undo_stack:
            return 0
        batch = self.undo_stack.pop()
        for rel, old in batch:
            p = self.root / rel
            p.unlink(missing_ok=True) if old is None else p.write_text(old)
        _files_cache.pop(self.root, None)
        return len(batch)

    def status(self):
        i, o, c = self.last
        return (f"{self.cfg['model']} | think {self.cfg['thinking']} | files {len(self.files)} | "
                f"ctx ~{est_tokens(self.system_message())} tok | last {i} in ({c} cached) / {o} out | "
                f"session {self.total[0]} in / {self.total[1]} out")

    def status_short(self):
        i, o, c = self.last
        return f"ctx ~{est_tokens(self.system_message())} · last {i}↑ {o}↓" + (f" ({c} cached)" if c else "")


# ------------------------------------------------------------------ autocomplete (shared)
def suggest(cfg: Config, session: Session, value: str):
    """-> [(completion, label, description)] for the command box."""
    if not value.startswith("/"):
        return []
    if " " not in value:
        return [(c + (" " if a else ""), c, f"{a}  {d}".strip()) for c, a, d in COMMANDS
                if c.startswith(value)]
    cmd = value.split(" ", 1)[0]
    head = value[:value.rfind(" ") + 1]
    part = value[len(head):].lower()
    if cmd == "/add":
        pool = [f for f in session.repo_files() if f not in session.files]
    elif cmd == "/drop":
        pool = sorted(session.files)
    elif cmd == "/model":
        pool = [m for m, _ in cfg.model_choices()]
    elif cmd == "/think":
        pool = THINK_LEVELS
    elif cmd in ("/connect", "/fetch"):
        pool = list(cfg["providers"])
    else:
        return []
    hits = sorted((p for p in pool if part in p.lower()), key=lambda p: (not p.lower().startswith(part), p))
    return [(head + p, p, "") for p in hits[:8]]
