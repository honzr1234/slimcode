"""slimcode command line:  slimcode [--tui] [folder]"""
import argparse
import sys

from . import __version__


def main():
    ap = argparse.ArgumentParser(prog="slimcode", description="Token-frugal AI coding agent")
    ap.add_argument("path", nargs="?", help="project folder to open")
    ap.add_argument("--tui", action="store_true", help="terminal UI instead of the desktop app")
    ap.add_argument("--version", action="version", version=f"slimcode {__version__}")
    a = ap.parse_args()
    if a.tui:
        from .tui import run as run_tui
        return run_tui(a.path or ".")
    try:
        from .gui import run
    except (ImportError, ValueError) as e:
        print(f"Desktop app needs GTK4 + PyGObject ({e}).\nStarting the terminal UI instead.", file=sys.stderr)
        from .tui import run as run_tui
        return run_tui(a.path or ".")
    run(a.path)
