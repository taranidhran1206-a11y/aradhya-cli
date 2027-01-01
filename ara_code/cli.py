"""Aradhya Code: Aradhya as a coding agent in your terminal.

  ara                      start a session in this folder (sets her up the first time)
  ara "fix the failing test"   start with a request
  ara -p "explain this repo"   answer once and exit (for scripts)
  ara -c                   continue the last session in this folder
  ara setup                set her up again: your name, brain, model, how careful she is
  ara model                switch brain or model
  ara login [engine]       sign in (Google, OpenRouter) or save a key
  ara logout [engine]      remove a saved key or sign-in
  ara auth                 what she's connected to
  ara doctor               check everything works
  ara telemetry [on|off]   anonymous usage stats (see README); DO_NOT_TRACK=1 also turns them off
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import __version__, engines, skills, soul, telemetry, termcaps
from .agent import Agent
from .providers import ProviderError, make_provider, provider_for, with_backups
from .tools import ToolBox
from .ui import TerminalUI, GOLD, MUTED, RED, FAINT

HOME = engines.HOME
SESSIONS = HOME / "sessions"
MODES = ["default", "accept-edits", "yolo"]

HELP = """[bold]Commands[/bold]
  /help              this help
  /clear             start a fresh conversation
  /compact           summarize the conversation to free up context
  /init              write an ARADHYA.md describing this project (her project memory)
  /mode [name]       default (asks first) · accept-edits · yolo (never asks)
  /model [name]      switch the model, or pick another brain
  /backup            brains she switches to when hers is out of quota or down
  /login [brain]     sign in on the website (openrouter, google) or add a brain
  /key <brain> <key> paste a key (checked before saving)
  /skills            her skills (playbooks); /<skill-name> runs one
  /learn [what]      save how she did something as a skill
  /memory            what she remembers about you and your setup
  /soul [edit]       her personality file, SOUL.md
  /leo, /aradhya     switch persona
  /resume            pick an earlier session from this folder
  /todos             show the task list
  /status            model, folder, tokens used
  /exit              quit

[bold]Keys[/bold]
  Enter send · Alt+Enter new line · Shift+Tab change mode · Esc interrupt her
  @ pick a file · ? shortcuts · Ctrl+C clear input · Ctrl+C twice quit
  Start a line with [bold]![/bold] to run a shell command yourself, e.g. [bold]!git status[/bold]
"""

INIT_PROMPT = (
    "Explore this project and write ARADHYA.md in the working directory: a short guide for future you. "
    "Include what the project is, how to build/run/test it (exact commands), the layout of important "
    "folders, code style conventions you can see, and gotchas. Keep it under 80 lines. If ARADHYA.md "
    "already exists, improve it instead of replacing good content.")


def load_env():
    """Read KEY=value lines from .env files: ~/.aradhya/.env, the Aradhya repo, then the current folder."""
    candidates = [HOME / ".env", Path(__file__).resolve().parent.parent / ".env", Path.cwd() / ".env"]
    for f in candidates:
        if not f.exists():
            continue
        for line in f.read_text("utf-8-sig", "replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v and "your-" not in v:
                    os.environ.setdefault(k.strip(), v)


# ─────────────────────────── sessions ───────────────────────────

def save_session(path, agent, cwd):
    SESSIONS.mkdir(parents=True, exist_ok=True)
    first = next((m["text"] for m in agent.history if m["role"] == "user"), "")
    data = {"cwd": str(cwd), "updated": time.time(), "title": first[:80], "persona": agent.persona,
            "history": agent.history, "tokens": [agent.tokens_in, agent.tokens_out]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def list_sessions(cwd):
    out = []
    if not SESSIONS.exists():
        return out
    for f in SESSIONS.glob("*.json"):
        try:
            d = json.loads(f.read_text("utf-8-sig"))
        except (OSError, ValueError):
            continue
        if Path(d.get("cwd", "")) == Path(cwd):
            out.append((f, d))
    out.sort(key=lambda x: x[1].get("updated", 0), reverse=True)
    return out


def new_session_path():
    return SESSIONS / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")


# ─────────────────────────── input ───────────────────────────

COMMANDS = [
    ("/help", "Show commands and keys"), ("/clear", "Start a fresh conversation"),
    ("/compact", "Summarize the chat to free up context"), ("/init", "Write ARADHYA.md for this project"),
    ("/mode", "default · accept-edits · yolo"), ("/model", "Show or switch the model"),
    ("/backup", "Backup brains if hers fails"), ("/login", "Sign in on the website"), ("/key", "Paste a key"),
    ("/skills", "Her skills; /<name> runs one"), ("/learn", "Save what she just did as a skill"),
    ("/memory", "What she remembers"), ("/soul", "Her personality (SOUL.md)"),
    ("/resume", "Pick up an earlier session here"), ("/todos", "Show her task list"),
    ("/status", "Model, folder, tokens used"), ("/leo", "Switch to Leo (sharp, cold)"),
    ("/aradhya", "Switch back to Aradhya"), ("/exit", "Quit"),
]
BASH_PINK = "#F06FA8"


def make_reader(ui, agent, toolbox):
    """Claude Code-style input: ruled box, status line, / menu, @ files, shift+tab modes."""
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.application.current import get_app
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.styles import Style as PStyle
    except ImportError:
        return lambda: input("> ")
    from .tools import SKIP_DIRS
    from .ui import mode_label, mode_color

    HOME.mkdir(parents=True, exist_ok=True)
    state = {"ctrlc": 0.0, "help": False, "files": [], "files_at": 0.0}

    def files():
        if time.time() - state["files_at"] > 15:
            out = []
            for root, dirs, names in os.walk(toolbox.cwd):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
                rel = os.path.relpath(root, toolbox.cwd)
                for n in sorted(names):
                    out.append(n if rel == "." else os.path.join(rel, n).replace("\\", "/"))
                if len(out) > 5000:
                    break
            state["files"], state["files_at"] = out, time.time()
        return state["files"]

    def skill_list():
        if time.time() - state.get("skills_at", 0) > 10:
            try:
                state["skills"] = skills.all_skills(toolbox.cwd)
            except Exception:
                state["skills"] = []
            state["skills_at"] = time.time()
        return state["skills"]

    class AraCompleter(Completer):
        def get_completions(self, doc, event):
            text = doc.text_before_cursor
            if text.startswith("/") and " " not in text:
                for name, desc in COMMANDS:
                    if name.startswith(text.lower()):
                        yield Completion(name, start_position=-len(text), display=name, display_meta=desc)
                for sk in skill_list():
                    if ("/" + sk.name).startswith(text.lower()):
                        d = sk.description if len(sk.description) < 60 else sk.description[:57] + "…"
                        yield Completion("/" + sk.name, start_position=-len(text), display="/" + sk.name,
                                         display_meta="skill · " + d)
                return
            word = doc.get_word_before_cursor(WORD=True)
            if word.startswith("@"):
                q = word[1:].lower()
                hits = [f for f in files() if q in f.lower()]
                hits.sort(key=lambda f: (not os.path.basename(f).lower().startswith(q), len(f)))
                for f in hits[:12]:
                    yield Completion("@" + f + " ", start_position=-len(word), display=f)

    kb = KeyBindings()
    empty = Condition(lambda: not get_app().current_buffer.text)

    @kb.add("escape", "enter")
    def _(event):
        event.current_buffer.insert_text("\n")

    @kb.add("enter")
    def _(event):
        buf = event.current_buffer
        cs = buf.complete_state
        if cs and cs.current_completion:
            buf.apply_completion(cs.current_completion)
            if not buf.text.startswith("/"):
                return
        elif cs and cs.completions and buf.text.startswith("/"):
            buf.apply_completion(cs.completions[0])
        buf.validate_and_handle()

    @kb.add("s-tab")
    def _(event):
        toolbox.mode = MODES[(MODES.index(toolbox.mode) + 1) % len(MODES)]

    @kb.add("?", filter=empty)
    def _(event):
        state["help"] = not state["help"]

    @kb.add("c-c")
    def _(event):
        buf = event.current_buffer
        if buf.text:
            buf.reset()
            return
        if time.time() - state["ctrlc"] < 2:
            event.app.exit(exception=EOFError)
        state["ctrlc"] = time.time()

    def width():
        try:
            return get_app().output.get_size().columns
        except Exception:
            return 80

    def bashing():
        try:
            return get_app().current_buffer.text.startswith("!")
        except Exception:
            return False

    def message():
        c = BASH_PINK if bashing() else FAINT
        return [(f"fg:{c}", "─" * width() + "\n"), (f"fg:{BASH_PINK} bold" if bashing() else "fg:#D6D8DE", "> ")]

    def toolbar():
        w = width()
        c = BASH_PINK if bashing() else FAINT
        out = [(f"fg:{c}", "─" * w + "\n")]
        if state["help"]:
            rows = [("! for bash mode", "/ for commands", "shift+tab to change mode"),
                    ("@ for file paths", "esc to interrupt her", "alt+enter for a new line"),
                    ("ctrl+c to clear input", "ctrl+c twice to quit", "/help for everything")]
            for r in rows:
                out.append((f"fg:{MUTED}", "  " + "".join(x.ljust(28) for x in r) + "\n"))
            return out
        if time.time() - state["ctrlc"] < 2:
            left, lc = "  Press Ctrl-C again to exit", MUTED
        elif bashing():
            left, lc = "  ! for bash mode", BASH_PINK
        elif toolbox.mode != "default":
            left, lc = f"  ▸▸ {mode_label(toolbox.mode)} (shift+tab to cycle)", mode_color(toolbox.mode)
        else:
            left, lc = "  ? for shortcuts", MUTED
        who = "Leo" if agent.persona == "leo" else "Aradhya"
        used = agent.size_chars() / 600_000
        ctx = f"Context left until auto-compact: {max(0, int(100 - used * 100))}% · " if used > 0.5 else ""
        right = f"{ctx}{who} · {agent.provider.model}  "
        out.append((f"fg:{lc}", left))
        out.append(("", " " * max(1, w - len(left) - len(right))))
        out.append((f"fg:{MUTED}", right))
        return out

    style = PStyle.from_dict({
        "bottom-toolbar": "noreverse bg:default",
        "completion-menu": "bg:default",
        "completion-menu.completion": f"bg:default fg:{MUTED}",
        "completion-menu.completion.current": f"bg:default fg:{GOLD} bold",
        "completion-menu.meta.completion": f"bg:default fg:{FAINT}",
        "completion-menu.meta.completion.current": f"bg:default fg:{MUTED}",
        "scrollbar.background": "bg:default", "scrollbar.button": "bg:default",
    })
    from prompt_toolkit.layout.dimension import Dimension

    class AraSession(PromptSession):
        """Keeps the status line right under the input instead of at the bottom of the terminal."""
        def _get_default_buffer_control_height(self):
            buf = self.default_buffer
            w = max(10, width() - 2)
            lines = sum(max(1, -(-len(l) // w)) for l in (buf.text.split("\n") or [""]))
            cs = buf.complete_state
            menu = min(len(cs.completions), 12) if cs and cs.completions else 0
            h = lines + menu
            return Dimension(min=h, max=h, preferred=h)

    session = AraSession(history=FileHistory(str(HOME / "code_history")), key_bindings=kb, multiline=True,
                         completer=AraCompleter(), complete_while_typing=True, style=style,
                         reserve_space_for_menu=0, erase_when_done=True, refresh_interval=0.5)

    def read():
        state["help"] = False
        return session.prompt(message, bottom_toolbar=toolbar, prompt_continuation="  ")
    return read


# ─────────────────────────── main ───────────────────────────

def setup_console():
    termcaps.setup_console()


LEARN_HEAD = skills.LEARN_PROMPT[:30]

SUBCOMMANDS = ("setup", "model", "login", "logout", "auth", "doctor", "backup")


def run_subcommand(argv):
    from . import onboarding
    ui = TerminalUI(interactive=True)
    cmd, rest = argv[0], argv[1:]
    if cmd == "setup":
        return 0 if onboarding.setup(ui, first_run=not engines.CONFIG.exists()) else 1
    if cmd == "model":
        return 0 if onboarding.switch(ui) else 1
    if cmd == "login":
        client = None
        if "--client" in rest:
            i = rest.index("--client")
            client = rest[i + 1] if i + 1 < len(rest) else None
            rest = rest[:i] + rest[i + 2:]
            if not client:
                ui.error("Give the path: ara login google --client client_secret.json")
                return 1
        return onboarding.do_login(ui, rest[0] if rest else None, client)
    if cmd == "logout":
        return onboarding.do_logout(ui, rest[0] if rest else None)
    if cmd == "auth":
        return onboarding.auth_status(ui)
    if cmd == "doctor":
        return onboarding.doctor(ui)
    if cmd == "backup":
        return onboarding.backup_cmd(ui, " ".join(rest))
    return 1


def main(argv=None):
    setup_console()
    load_env()
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "telemetry":
        return telemetry.command(print, argv[1:])
    try:
        run = telemetry.Run(argv)
    except Exception:
        run = None
    try:
        code = _main(argv)
    except SystemExit as e:   # argparse: --version, --help, bad options
        if run:
            run.finish(e.code if isinstance(e.code, int) else (0 if e.code is None else 1))
        raise
    except BaseException as e:
        if run:
            run.finish(1, e)
        raise
    if run:
        run.finish(code)
    return code


def _main(argv):
    if argv and argv[0] in SUBCOMMANDS and not any(a.startswith("-") and a not in ("--client",) for a in argv[1:2]):
        try:
            return run_subcommand(argv)
        except KeyboardInterrupt:
            return 130
    ap = argparse.ArgumentParser(prog="ara", description="Aradhya Code: Aradhya as a coding agent in your terminal.",
                                 epilog="More: ara setup · ara model · ara backup · ara login · ara logout · ara auth · ara doctor · ara telemetry")
    ap.add_argument("prompt", nargs="*", help="what you want done")
    ap.add_argument("-p", "--print", action="store_true", help="answer once, print, exit")
    ap.add_argument("-c", "--continue", dest="cont", action="store_true", help="continue the last session here")
    ap.add_argument("-r", "--resume", action="store_true", help="pick a session to resume")
    ap.add_argument("--model", help="model name (default gemini-flash-latest)")
    ap.add_argument("--provider", help="google | gemini | openrouter | openai | anthropic | nous | groq | deepseek | "
                                       "xai | mistral | ollama | lmstudio | hermes | custom")
    ap.add_argument("--base-url", help="OpenAI-compatible endpoint, e.g. http://localhost:8642/v1 for Hermes")
    ap.add_argument("--accept-edits", action="store_true", help="don't ask before editing files")
    ap.add_argument("--yolo", action="store_true", help="never ask (careful)")
    ap.add_argument("--leo", action="store_true", help="start in Leo mode")
    ap.add_argument("--cwd", help="work in this folder")
    ap.add_argument("--version", action="version", version=f"Aradhya Code {__version__}")
    args = ap.parse_args(argv)

    cwd = Path(args.cwd or os.getcwd()).resolve()
    persona = "leo" if args.leo else "aradhya"
    saved_mode = engines.load_config().get("mode")
    mode = ("yolo" if args.yolo else "accept-edits" if args.accept_edits
            else saved_mode if saved_mode in MODES else "default")
    prompt = " ".join(args.prompt).strip()
    if not sys.stdin.isatty() and not prompt:
        prompt = sys.stdin.read().strip()

    ui = TerminalUI(interactive=not args.print, persona=persona)
    try:
        provider = make_provider(args.provider, args.model, args.base_url)
    except ProviderError as e:
        if str(e) != "NOT_SET_UP":
            ui.error(str(e))
            return 1
        if not ui.interactive:
            ui.error("She isn't set up yet. Run: ara setup")
            return 1
        from . import onboarding
        if not onboarding.setup(ui, first_run=True):
            return 1
        saved = engines.load_config().get("mode")
        if not (args.yolo or args.accept_edits) and saved in MODES:
            mode = saved
        try:
            provider = make_provider(args.provider, args.model, args.base_url)
        except ProviderError as e2:
            ui.error(str(e2))
            return 1
    except ImportError:
        ui.error("Missing package. Run: pip install rich prompt_toolkit")
        return 1
    soul.ensure_soul()
    skills.seed()
    toolbox = ToolBox(cwd, ui, mode)
    agent = Agent(provider, toolbox, ui, persona)

    session_path = new_session_path()
    toolbox.session_path = session_path
    if args.cont or args.resume:
        sessions = list_sessions(cwd)
        if not sessions:
            ui.info("No earlier session in this folder. Starting fresh.")
        else:
            pick = sessions[0]
            if args.resume:
                pick = choose_session(ui, sessions) or sessions[0]
            session_path, data = pick
            toolbox.session_path = session_path
            agent.history = data.get("history", [])
            agent.persona = ui.persona = data.get("persona", persona)
            agent.tokens_in, agent.tokens_out = data.get("tokens", [0, 0])

    if args.print:
        if not prompt:
            ui.error("Give a prompt with -p.")
            return 1
        try:
            agent.run(prompt)
        except KeyboardInterrupt:
            return 130
        save_session(session_path, agent, cwd)
        return 0

    recent = [(d.get("updated", 0), d.get("title") or "(empty)") for _, d in list_sessions(cwd)]
    ui.banner(cwd, provider.model, mode, __version__, recent)
    started = time.time()
    if agent.history:
        ui.info(f"  Resumed: {next((m['text'][:70] for m in agent.history if m['role'] == 'user'), '')}\n")
    read = make_reader(ui, agent, toolbox)
    pending = prompt
    while True:
        if pending:
            text, pending = pending, ""
            ui.user(text)
        else:
            try:
                text = read().strip()
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            if text.strip():
                ui.user(text.strip())
        if not text:
            continue
        if text.startswith("!"):
            ui.tool_start(f"Bash({text[1:].strip()})", True)
            res = toolbox.t_bash(text[1:].strip())
            ui.tool_end(res.summary, res.ok, res.display)
            agent.history.append({"role": "user", "text": f"(I ran `{text[1:].strip()}` myself. Output:)\n{res.output[:4000]}"})
            agent.history.append({"role": "assistant", "text": "Noted.", "tool_calls": []})
            continue
        if text.startswith("/"):
            r = slash(text, ui, agent, toolbox, cwd)
            if r == "exit":
                break
            if r == "clear":
                session_path = toolbox.session_path = new_session_path()
            if isinstance(r, tuple) and r[0] == "resume":
                session_path = toolbox.session_path = r[1]
            if isinstance(r, tuple) and r[0] == "run":
                pending = r[1]
                ui.info("  " + r[1][:60] + ("…" if len(r[1]) > 60 else ""), style=MUTED)
            continue
        try:
            agent.run(text)
            if agent.last_steps >= 8 and not agent.last_learned and not text.startswith(LEARN_HEAD):
                ui.console.print(f"[{FAINT}]  ✦ That took {agent.last_steps} steps. [/][{MUTED}]/learn[/]"
                                 f"[{FAINT}] saves how she did it as a skill, so next time is quicker.[/]\n")
        except KeyboardInterrupt:
            ui._stop_live()
            ui.console.print(f"[{RED}]  ⎿  Interrupted · What should she do instead?[/]\n")
        save_session(session_path, agent, cwd)
        if agent.size_chars() > 600_000:
            ui.info("  Context is getting big, compacting…")
            agent.compact()
    mins = int((time.time() - started) // 60)
    ui.console.print(f"[{FAINT}]  Session {mins}m · {agent.tokens_in:,} tokens in · {agent.tokens_out:,} out · "
                     f"ara -c to continue[/]")
    ui.console.print(f"[{GOLD}]  Bye da ✨[/]\n" if agent.persona == "aradhya" else f"[{RED}]  Leo out.[/]\n")
    return 0


def choose_session(ui, sessions):
    ui.console.print("[bold]Earlier sessions in this folder[/bold]")
    for i, (f, d) in enumerate(sessions[:15], 1):
        when = datetime.fromtimestamp(d.get("updated", 0)).strftime("%d %b %H:%M")
        n = sum(1 for m in d.get("history", []) if m["role"] == "user")
        ui.console.print(f"  {i:>2}. [{MUTED}]{when}[/]  {d.get('title') or '(empty)'}  [{MUTED}]{n} msgs[/]")
    try:
        ans = ui.console.input("Pick a number (Enter for the latest): ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(sessions[:15]):
            return sessions[int(ans) - 1]
    except (EOFError, KeyboardInterrupt):
        pass
    return None


def slash(text, ui, agent, toolbox, cwd):
    cmd, _, arg = text[1:].partition(" ")
    cmd, arg = cmd.lower(), arg.strip()
    c = ui.console
    if cmd in ("exit", "quit", "q"):
        return "exit"
    if cmd in ("help", "?"):
        c.print(HELP)
    elif cmd == "clear":
        agent.history.clear()
        toolbox.todos = []
        c.print(f"[{MUTED}]  Fresh start.[/]\n")
        return "clear"
    elif cmd == "compact":
        c.print(f"[{MUTED}]  Compacting…[/]")
        ok = agent.compact()
        c.print(f"[{MUTED}]  {'Done. Context summarized.' if ok else 'Nothing to compact.'}[/]\n")
    elif cmd == "init":
        return ("run", INIT_PROMPT)
    elif cmd == "mode":
        if arg in MODES:
            toolbox.mode = arg
        elif not arg:
            toolbox.mode = MODES[(MODES.index(toolbox.mode) + 1) % len(MODES)]
        else:
            c.print(f"[{RED}]  Modes: {', '.join(MODES)}[/]")
        c.print(f"[{MUTED}]  Mode: [/][bold]{toolbox.mode}[/]\n")
    elif cmd == "model":
        if arg:
            agent.provider.model = arg
            c.print(f"[{MUTED}]  Model: [/][bold]{agent.provider.model}[/] [{MUTED}]({agent.provider.name})[/]\n")
            return None
        from . import onboarding
        engine = engines.get(agent.provider.name)
        if engine is None:
            c.print(f"[{MUTED}]  Model: [/][bold]{agent.provider.model}[/] [{MUTED}]({agent.provider.name})[/]\n")
            return None
        base = getattr(agent.provider, "base", None)
        res = onboarding.pick_model(ui, engine, base, agent.provider.model)
        if not res:
            c.print(f"[{MUTED}]  Still on [/][bold]{agent.provider.model}[/]\n")
        elif res[0] == "model":
            agent.provider.model = res[1]
            c.print()
        else:
            new_engine, model, url = res[1]
            try:
                agent.provider = with_backups(provider_for(new_engine, model, url))
                c.print(f"[{MUTED}]  Now thinking with [/][bold]{new_engine.name} · {model}[/]\n")
            except ProviderError as e:
                ui.error(str(e))
    elif cmd in ("backup", "backups"):
        from . import onboarding
        onboarding.backup_cmd(ui, arg, current=(agent.provider.name, agent.provider.model))
    elif cmd in ("login", "key"):
        from . import onboarding
        parts = arg.split()
        before = {k: engines.load_config().get(k) for k in ("engine", "model", "base_url")}
        if cmd == "login":
            onboarding.do_login(ui, parts[0] if parts else None)
        else:
            onboarding.key_cmd(ui, *(parts + [None, None])[:2])
        refresh_brain(ui, agent, before)
    elif cmd in ("leo", "aradhya"):
        agent.persona = ui.persona = cmd
        c.print(f"[{RED}]  🔴 Leo online.[/]\n" if cmd == "leo" else f"[{GOLD}]  💫 Hey kanna, I'm back ✨[/]\n")
    elif cmd == "resume":
        s = list_sessions(cwd)
        if not s:
            c.print(f"[{MUTED}]  No earlier sessions here.[/]\n")
        else:
            pick = choose_session(ui, s)
            if pick:
                agent.history = pick[1].get("history", [])
                c.print(f"[{MUTED}]  Resumed.[/]\n")
                return ("resume", pick[0])
    elif cmd == "skills":
        show_skills(ui, cwd)
    elif cmd == "learn":
        return ("run", skills.learn_prompt(arg))
    elif cmd == "memory":
        show_memory(ui)
    elif cmd == "soul":
        p = soul.soul_path(agent.persona)
        if arg == "edit":
            open_in_editor(ui, p)
        else:
            text = p.read_text("utf-8", "replace") if p.exists() else ""
            body = [l for l in text.split("-->")[-1].strip().splitlines()][:8]
            c.print(f"[{GOLD}]  ✦ Her soul[/] [{MUTED}]· {p}[/]")
            for l in body:
                c.print(f"[{MUTED}]    {l}[/]")
            c.print(f"[{FAINT}]    /soul edit opens it. She reads it every time, so changes count straight away.[/]\n")
    elif cmd == "todos":
        if toolbox.todos:
            ui.show_todos(toolbox.todos)
        else:
            c.print(f"[{MUTED}]  No todos.[/]")
        c.print()
    elif cmd == "status":
        c.print(f"  Folder   {toolbox.cwd}\n  Model    {agent.provider.model} ({agent.provider.name})\n"
                f"  Mode     {toolbox.mode}\n  Persona  {agent.persona}\n"
                f"  Tokens   {agent.tokens_in:,} in · {agent.tokens_out:,} out\n"
                f"  Context  ~{agent.size_chars() // 4:,} tokens in this conversation\n")
    else:
        sk = skills.find(cwd, cmd)
        if sk:
            return ("run", skills.use_prompt(sk.name, arg))
        c.print(f"[{RED}]  Unknown command /{cmd}. Try /help or /skills.[/]\n")
    return None


def refresh_brain(ui, agent, before):
    """After a sign-in or a new key: switch if you chose a new brain just now, otherwise rebuild the one she's
    using so a fresh key or sign-in takes effect."""
    cfg = engines.load_config()
    chosen = {k: cfg.get(k) for k in ("engine", "model", "base_url")} != before and engines.get(cfg.get("engine"))
    if chosen:
        engine, model, url = chosen, cfg.get("model") or chosen.default_model, cfg.get("base_url") or chosen.base
    else:
        engine = engines.get(agent.provider.name)
        if engine is None:
            return
        model, url = agent.provider.model, getattr(agent.provider, "base", None) or engine.base
    same = engine.id == agent.provider.name and model == agent.provider.model
    try:
        agent.provider = with_backups(provider_for(engine, model, url))
    except ProviderError:
        return
    if not same:
        ui.console.print(f"[{MUTED}]  Now thinking with [/][bold]{engine.name} · {model}[/]\n")


def show_skills(ui, cwd):
    c = ui.console
    found = skills.all_skills(cwd)
    if not found:
        c.print(f"[{MUTED}]  No skills yet. After a hard task, /learn saves how she did it.[/]\n")
        return
    c.print(f"[{GOLD}]  ✦ Her skills[/] [{MUTED}]· type /<name> to use one, /learn to add one[/]")
    for scope, title in (("project", "This project"), ("yours", "Yours, everywhere")):
        group = [s for s in found if s.scope == scope]
        if not group:
            continue
        c.print(f"[{MUTED}]  {title}[/]")
        from rich.table import Table
        from rich.text import Text
        grid = Table.grid(padding=(0, 2))
        grid.add_column(width=2)
        grid.add_column(no_wrap=True)
        grid.add_column(ratio=1)
        for s in group:
            grid.add_row("", Text("/" + s.name, style="bold"), Text(s.description, style=MUTED))
        c.print(grid)
    c.print(f"[{FAINT}]  Saved in {skills.user_dir()} and <project>/.aradhya/skills[/]\n")


def show_memory(ui):
    c = ui.console
    c.print(f"[{GOLD}]  ✦ What she remembers[/]")
    for target, title in (("user", f"About {ui.name}"), ("memory", "Her notes")):
        items = soul.entries(target)
        c.print(f"[{MUTED}]  {title} · {soul.size(items)}/{soul.LIMITS[target]} characters[/]")
        if not items:
            c.print(f"[{FAINT}]    nothing yet[/]")
        for e in items:
            c.print(f"    • {e}")
    c.print(f"[{FAINT}]  Edit or clear them in {soul.memory_path('user').parent} (entries are split by §)[/]\n")


def open_in_editor(ui, path):
    import shutil
    import subprocess
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not editor:
        editor = "notepad" if os.name == "nt" else next((e for e in ("nano", "vim", "vi") if shutil.which(e)), None)
    if not editor:
        ui.console.print(f"[{MUTED}]  Open {path} in any editor.[/]\n")
        return
    try:
        subprocess.call(editor.split() + [str(path)])
        ui.console.print(f"[{MUTED}]  Saved. She'll use it from her next reply.[/]\n")
    except OSError:
        ui.console.print(f"[{MUTED}]  Couldn't start {editor}. Open {path} in any editor.[/]\n")


if __name__ == "__main__":
    sys.exit(main())
