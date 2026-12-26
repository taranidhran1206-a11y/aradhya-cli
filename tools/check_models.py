"""Test Gemini models on your own key, exactly the way Aradhya Code talks to them.

Run it with Aradhya Code's own Python, so it uses the same code and the same saved key:
    ~/.aradhya/venv/bin/python check_models.py                  a few common models
    ~/.aradhya/venv/bin/python check_models.py gemini-4-argon   just these
    ~/.aradhya/venv/bin/python check_models.py --all            every model your key lists

For each model it tries three things, with the backup models switched off so you see that model's own result:
    plain   the simplest possible request ("say hi"), straight to Google
    hello   what setup and /model send to check a model (quick thinking, no tools)
    turn    what a real message sends (her system prompt and all her tools)
It never prints your key.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from unittest import mock

from ara_code import __version__, engines, providers
from ara_code.agent import build_system
from ara_code.tools import TOOLS

COMMON = ["gemini-flash-latest", "gemini-helium", "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-flash-lite-latest",
          "gemini-4-carbon"]
API = "https://generativelanguage.googleapis.com/v1beta/models/"


def short(text, n=70):
    return " ".join(str(text).split())[:n]


def google_error(e):
    try:
        body = e.read().decode("utf-8", "replace")
        err = json.loads(body).get("error", {})
        return f"{e.code} {err.get('status', '')}: {short(err.get('message', body), 150)}"
    except Exception:  # noqa: BLE001
        return f"{e.code}"


def plain(model, headers):
    body = {"contents": [{"role": "user", "parts": [{"text": "Say hi in five words."}]}]}
    req = urllib.request.Request(API + model + ":generateContent", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return f"FAIL {time.time() - t0:5.1f}s  {google_error(e)}"
    except Exception as e:  # noqa: BLE001
        return f"FAIL {time.time() - t0:5.1f}s  {short(e, 150)}"
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    words = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    usage = data.get("usageMetadata") or {}
    extra = f"finish {cand.get('finishReason', '?')}, thinking {usage.get('thoughtsTokenCount', 0)} tokens"
    if not words.strip():
        return f"EMPTY {time.time() - t0:5.1f}s  ({extra}; parts: {short(json.dumps(parts), 120)})"
    return f"OK   {time.time() - t0:5.1f}s  \"{short(words, 50)}\"  ({extra})"


def through_her(model, cred, history, system, tools, temperature, effort):
    prov = providers.GeminiProvider(model=model, cred=cred)
    prov.attempts = 1
    text, notes, t0 = [], [], time.time()
    # this model only (no backups, no suggested replacement), and never touch the saved settings
    with mock.patch.object(providers, "GEMINI_FALLBACKS", []), \
            mock.patch.object(engines, "save_config", lambda **k: engines.load_config()), \
            mock.patch.object(providers, "_replacement", lambda msg: None, create=True):
        try:
            for kind, val in prov.stream(history, system, tools, temperature=temperature, effort=effort):
                if kind == "text":
                    text.append(val)
                elif kind == "tool_call":
                    text.append(f"[asked to use {val['name']}]")
                elif kind == "notice":
                    notes.append(val)
        except Exception as e:  # noqa: BLE001
            lines = [ln for ln in str(e).splitlines() if ln.strip()]
            mine = [ln for ln in lines if ln.strip().startswith(model + ":")]  # this model's own answer from Google
            return f"FAIL {time.time() - t0:5.1f}s  {short((mine or lines or [repr(e)])[-1], 200)}"
    words = "".join(text)
    if not words.strip():
        return f"EMPTY {time.time() - t0:5.1f}s  {short(' '.join(notes), 150)}"
    return f"OK   {time.time() - t0:5.1f}s  \"{short(words, 50)}\""


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    engine = engines.get(engines.load_config().get("engine") or "gemini")
    if engine is None or engine.kind != "gemini":
        engine = engines.get("gemini")
    cred = engines.credential(engine)
    if not cred:
        sys.exit("No Gemini key or Google sign-in saved. Run: ara login gemini")
    headers = engines.gemini_headers(cred)
    saved = engines.load_config().get("model")
    if "--all" in sys.argv:
        models = engines.list_models(engine, cred=cred)
    else:
        models = list(dict.fromkeys(args or ([saved] if saved else []) + COMMON))
    sdk = "google-genai" if providers.GeminiProvider(cred=cred)._client is not None else "plain HTTPS (no google-genai)"
    print(f"Aradhya Code {__version__} · {engine.name} ({'Google sign-in' if 'oauth' in cred else 'API key'}) · "
          f"talks over {sdk} · saved model: {saved or '-'}\n")
    system = build_system(os.getcwd(), "aradhya", "Jordan", False)
    for m in models:
        print(m)
        print("  plain  ", plain(m, headers), flush=True)
        print("  hello  ", through_her(m, cred, [{"role": "user", "text": "Say hi to me in under eight words."}],
                                      "You are Aradhya, a warm coding assistant. The user is Jordan.", [], 0.7, "low"),
              flush=True)
        print("  turn   ", through_her(m, cred, [{"role": "user", "text": "What is 2+2? Answer in one line."}],
                                      system, TOOLS, 0.4, None), flush=True)
        print()
    print("Send this whole output to whoever is fixing her: it shows which part fails for which model.")


if __name__ == "__main__":
    main()
