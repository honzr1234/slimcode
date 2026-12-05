# Slim Code

A token-frugal AI coding agent with its own desktop app (GTK4) and a terminal UI.

- **One request per prompt.** No tool-calling loops. The model answers with SEARCH/REPLACE blocks, applied locally.
- **Lean context.** Only files you add (or that slimcode picks from your prompt) are sent in full; the rest is a tiny symbol map. Old edits are collapsed in history.
- **Creates projects itself.** Describe what you want on the home screen; the folder is created in your workspace (`~/Documents/SlimCode`).
- **One window.** Sidebar (Projects / Files / Map), chat + code tabs, model and thinking level in the bottom bar, settings as a page.
- **Themes:** Claude Dark, Claude, OpenCode, Mono Dark, Mono Light.
- **Commands with your permission.** The AI can propose shell commands (`RUN: pytest`); each shows a card with Run / Skip. Nothing runs without a click. `sudo` is never run, risky ones are flagged, and "Always allow" lets simple commands like `pytest` run without asking. Output can be sent back to the AI with one click.
- **Images.** Paste a screenshot with Ctrl+V, drop an image on the box, or `/image path`. Big images are shrunk to save tokens and are sent with that message only.
- **Big files are safe.** `/add` never loads a huge file; add a slice with `/add file:100-400`. If a text file is wrongly called binary: `/add -f file`.
- **Any OpenAI-compatible provider:** Gemini, OpenAI, OpenRouter, Ollama, Groq, LM Studio…

## Install

### Arch (AUR)
Put this repo on GitHub, edit `url=` in `PKGBUILD`, then either submit `slimcode-git` to the AUR or:
```
git clone https://github.com/honzr1234/slimcode && cd slimcode
makepkg -si
```
With an AUR helper once published: `yay -S slimcode-git`

### Any distro (no root)
```
git clone https://github.com/honzr1234/slimcode && cd slimcode
./install.sh --deps     # installs GTK4/PyGObject/httpx via pacman, apt, dnf or zypper
```
Uninstall: `./install.sh --uninstall`

## Run
```
slimcode               # desktop app (or launch "Slim Code" from the app menu)
slimcode ~/some/folder # open an existing folder
slimcode --tui         # terminal UI
```
First run: Settings (⚙) → add an API key. Keys live in `~/.config/slimcode/config.json` (mode 600).

## Shortcuts
Ctrl+B sidebar · Ctrl+, settings · Ctrl+N home · `/` command menu · Tab complete · Enter send · Shift+Enter newline
