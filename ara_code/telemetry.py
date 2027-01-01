"""Anonymous usage stats, sent to PostHog.

What is sent, and nothing else (the allowlist below is enforced on the final event):
  event        "ara_installed" (once, on first run) or "ara_command"
  command      a fixed name such as "doctor" or "session", never what you typed
  version      the Aradhya Code version
  os           "Linux", "Darwin", "Windows" ...
  success      true / false
  error_type   the exception class name, e.g. "ProviderError" (never its message)
  distinct_id  a random ID made on first run, not tied to you or your machine

Never sent: prompts, code, file contents, file paths, usernames, keys, model replies.
`ara deid` sends nothing at all. Off with `ara telemetry off` or DO_NOT_TRACK=1.

Sending happens in a detached child process, so the CLI never waits for the network,
and any failure (offline, PostHog down, SDK missing) is silently ignored.
"""
import json
import os
import platform
import re
import subprocess
import sys
import uuid

from . import __version__

# The public project key (phc_). It can only send events, never read them.
POSTHOG_KEY = "phc_CJnYizK8vC7Tmrdj2ZCyr7n6RUDUfgVs39Ny8QUvknpJ"
POSTHOG_HOST = "https://us.i.posthog.com"

# Commands whose names may be sent. Anything else is reported as "session" / "print".
KNOWN_COMMANDS = {"setup", "model", "login", "logout", "auth", "doctor", "backup"}
NEVER_TRACKED = {"deid", "telemetry"}  # these send nothing at all

ALLOWED_PROPS = {"command", "version", "os", "success", "error_type",
                 "$geoip_disable"}  # an instruction to PostHog (no GeoIP lookup), not data

NOTICE = ("Aradhya Code sends anonymous usage stats (command name, version, OS, success or error type) "
          "to help improve it.\nNever your prompts, code, files, paths or keys. "
          "Turn off: ara telemetry off  (or set DO_NOT_TRACK=1)\n")

_ERR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _home():
    from . import engines
    return engines.HOME


def _state_path():
    return _home() / "telemetry.json"


def load_state():
    try:
        data = json.loads(_state_path().read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state):
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state), "utf-8")
    except Exception:
        pass


def env_opted_out():
    dnt = os.environ.get("DO_NOT_TRACK", "").strip().lower()
    ara = os.environ.get("ARA_TELEMETRY", "").strip().lower()
    return dnt not in ("", "0", "false", "no") or ara in ("0", "off", "false", "no")


def enabled(state=None):
    if env_opted_out():
        return False
    state = load_state() if state is None else state
    return state.get("enabled", True) is not False


def command_name(argv):
    """A fixed, safe label for what was run. Never includes the user's words."""
    if not argv:
        return "session"
    first = argv[0]
    if first in KNOWN_COMMANDS or first in NEVER_TRACKED:
        return first
    if "--version" in argv:
        return "version"
    if "-h" in argv or "--help" in argv:
        return "help"
    if "-p" in argv or "--print" in argv:
        return "print"
    return "session"


def error_name(exc):
    if exc is None:
        return None
    name = type(exc).__name__
    return name if _ERR_NAME.match(name) else "Error"


def build_properties(command, success, error_type=None):
    return {
        "command": command,
        "version": __version__,
        "os": platform.system() or "unknown",
        "success": bool(success),
        "error_type": error_type,
        "$geoip_disable": True,
    }


def strip_event(msg):
    """PostHog before_send hook: keep only the allowed properties on the final event."""
    props = msg.get("properties") or {}
    msg["properties"] = {k: v for k, v in props.items() if k in ALLOWED_PROPS}
    return msg


class Run:
    """One CLI run. start() before the command, finish() after it."""

    def __init__(self, argv):
        self.command = command_name(argv)
        self.active = False
        self.events = []
        self.anon_id = None
        if self.command in NEVER_TRACKED:
            return
        if env_opted_out():
            return
        state = load_state()
        if not enabled(state):
            return
        self.active = True
        if not state.get("anon_id"):
            state["anon_id"] = uuid.uuid4().hex
            state["enabled"] = True
            save_state(state)
            self.events.append("ara_installed")
        if not state.get("notice_shown"):
            try:
                sys.stderr.write(NOTICE)
                sys.stderr.flush()
            except Exception:
                pass
            state["notice_shown"] = True
            save_state(state)
        self.anon_id = state["anon_id"]

    def finish(self, exit_code=0, exc=None):
        if not self.active:
            return
        self.active = False
        try:
            success = exc is None and exit_code in (0, None)
            err = error_name(exc) if exc is not None else (None if success else f"exit_{exit_code}")
            batch = [(e, build_properties(self.command, success, err)) for e in self.events + ["ara_command"]]
            send_in_background(self.anon_id, batch)
        except Exception:
            pass


def send_in_background(anon_id, batch):
    """Start a detached process that sends the events. Returns at once; never raises."""
    try:
        payload = json.dumps({"id": anon_id, "events": batch})
        kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      close_fds=True)
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        env = dict(os.environ, ARA_TELEMETRY_PAYLOAD=payload)
        subprocess.Popen([sys.executable, "-m", "ara_code.telemetry"], env=env, **kwargs)
    except Exception:
        pass


def _send(payload, host=None):
    """Runs in the child process. Short timeout, no retries, errors ignored."""
    try:
        from posthog import Posthog
    except Exception:
        return
    try:
        data = json.loads(payload)
        client = Posthog(POSTHOG_KEY, host=host or os.environ.get("ARA_TELEMETRY_HOST") or POSTHOG_HOST,
                         sync_mode=True, timeout=3, max_retries=0, disable_geoip=True,
                         enable_exception_autocapture=False, before_send=strip_event)
        for event, props in data["events"]:
            client.capture(event, distinct_id=data["id"], properties=props,
                           options={"process_person_profile": False})  # no person profile
    except Exception:
        pass


def command(ui_print, args):
    """`ara telemetry [on|off|status]`. Sends nothing."""
    sub = (args[0] if args else "status").lower()
    state = load_state()
    if sub in ("off", "disable", "no"):
        state["enabled"] = False
        state["notice_shown"] = True
        save_state(state)
        ui_print("Telemetry is off. Nothing will be sent.")
        return 0
    if sub in ("on", "enable", "yes"):
        state["enabled"] = True
        state["notice_shown"] = True
        save_state(state)
        ui_print("Telemetry is on: anonymous command name, version, OS, success or error type."
                 + ("\nNote: DO_NOT_TRACK is set, so nothing is sent anyway." if env_opted_out() else ""))
        return 0
    if sub == "status":
        if env_opted_out():
            ui_print("Telemetry is off (DO_NOT_TRACK or ARA_TELEMETRY is set).")
        else:
            ui_print("Telemetry is " + ("on" if enabled(state) else "off") + ".  Change: ara telemetry on|off")
        return 0
    ui_print("Usage: ara telemetry [on|off|status]")
    return 1


if __name__ == "__main__":
    _send(os.environ.get("ARA_TELEMETRY_PAYLOAD", "{}"))
