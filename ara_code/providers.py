"""Model providers for Aradhya Code.

History format (provider-neutral, JSON-safe so sessions can be saved):
  {"role": "user", "text": str}
  {"role": "assistant", "text": str, "tool_calls": [{"id", "name", "args", "sig"}]}
  {"role": "tool", "id": str, "name": str, "result": str}

Every provider's stream() yields events:
  ("text", str)            a piece of the reply
  ("tool_call", dict)      {"id", "name", "args", "sig"}
  ("usage", (in, out))     token counts for this request
  ("notice", str)          one line for the person (e.g. a backup brain took over)
"""
import base64
import json
import os
import re
import time
import urllib.request
import uuid

GEMINI_FALLBACKS = ["gemini-flash-latest", "gemini-3.8-flash", "gemini-3.5-flash", "gemini-flash-lite-latest"]


class ProviderError(Exception):
    pass



# Google sometimes keeps listing a model it no longer serves to new keys, and says which one to use instead.
_REPLACEMENT = re.compile(r"use (?:models/)?(gemini-[\w.-]+)", re.I)


def _model_gone(msg):
    """True when the error says this model doesn't exist (any more) for this key."""
    return "404" in msg or "NOT_FOUND" in msg or "no longer available" in msg.lower()


def _replacement(msg):
    m = _REPLACEMENT.search(msg)
    return m.group(1).rstrip(".,;:") if m else None


def _remember_gone(gone, working):
    """Keep `gone` out of the model list from now on, and if it's the saved model, save the one that answered."""
    try:
        from . import engines
        cfg = engines.load_config()
        dead = [m for m in cfg.get("gone_models", []) if m != working]
        if gone not in dead:
            dead.append(gone)
        changes = {"gone_models": dead[-50:]}
        if cfg.get("model") == gone:
            changes["model"] = working
        engines.save_config(**changes)
    except Exception:  # noqa: BLE001 - remembering is a nicety; answering matters more
        pass


def _handover_notice(requested, model, errors, gone):
    if gone:
        return (f"{requested} isn't available to your key any more, so I've switched to {model} and saved it. "
                f"(/model picks another.)")
    return f"{errors[0]}; {model} answered instead."


def _new_id():
    return "call_" + uuid.uuid4().hex[:10]


def _enum_name(x):
    """FinishReason.MAX_TOKENS / "MAX_TOKENS" / None -> "MAX_TOKENS" / ""."""
    if x is None:
        return ""
    return str(getattr(x, "name", None) or x).split(".")[-1].upper()


def _empty_why(finish, blocked, thought):
    """Why a model finished without a single word of answer, in plain words."""
    finish, blocked = _enum_name(finish), _enum_name(blocked)
    if blocked and blocked not in ("BLOCKED_REASON_UNSPECIFIED",):
        return f"Google blocked the question ({blocked})"
    if finish == "MAX_TOKENS":
        return "ran out of room while thinking (MAX_TOKENS)"
    if finish in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"):
        return f"Google's filter stopped the answer ({finish})"
    if thought:
        return "thought about it but never answered" + (f" (finish: {finish})" if finish else "")
    if finish and finish != "STOP":
        return f"sent back no text (finish: {finish})"
    return "sent back no text at all"


def _gemini_thinking(effort):
    """How hard Gemini thinks: "low" for quick checks; None leaves it to the model."""
    return {"thinkingLevel": effort} if effort else None


# ─────────────────────────── Gemini ───────────────────────────

class GeminiProvider:
    name = "gemini"

    def __init__(self, model=None, api_key=None, cred=None, name="gemini"):
        self.name = name
        if cred is None:
            key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            cred = {"key": key} if key else None
        if not cred:
            raise ProviderError("No Gemini key or Google sign-in yet. Run: ara setup")
        self.cred = cred
        self.attempts = 3  # rounds of retrying busy models; 1 when a backup brain can take over instead
        self.api_key = cred.get("key")
        self.model = model or os.environ.get("ARA_MODEL") or GEMINI_FALLBACKS[0]
        self._client = None
        if self.api_key:  # a Google sign-in always goes over plain HTTPS
            try:
                from google import genai
                from google.genai import types
                self._client = genai.Client(api_key=self.api_key,
                                            http_options=types.HttpOptions(api_version="v1beta"))
            except ImportError:  # e.g. Termux, where google-genai's pydantic won't build: talk to the API directly
                self._client = None

    def _headers(self):
        from .engines import gemini_headers
        try:
            return gemini_headers(self.cred)
        except Exception as e:  # e.g. the Google sign-in expired
            raise ProviderError(str(e))

    def _contents(self, history):
        from google.genai import types
        out, pending = [], []

        def flush():
            if pending:
                out.append(types.Content(role="user", parts=list(pending)))
                pending.clear()

        for m in history:
            if m["role"] == "tool":
                pending.append(types.Part(function_response=types.FunctionResponse(
                    id=m.get("gid"), name=m["name"], response={"output": m["result"]})))
                continue
            flush()
            if m["role"] == "user":
                out.append(types.Content(role="user", parts=[types.Part.from_text(text=m["text"])]))
            else:
                parts = []
                if m.get("text"):
                    parts.append(types.Part.from_text(text=m["text"]))
                for tc in m.get("tool_calls", []):
                    p = types.Part(function_call=types.FunctionCall(id=tc.get("gid"), name=tc["name"], args=tc["args"]))
                    if tc.get("sig"):
                        p.thought_signature = base64.b64decode(tc["sig"])
                    parts.append(p)
                if parts:
                    out.append(types.Content(role="model", parts=parts))
        flush()
        return out

    def stream(self, history, system, tools, temperature=0.4, effort=None):
        if self._client is None:
            yield from self._stream_rest(history, system, tools, temperature, effort)
            return
        from google.genai import types
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["parameters"]) for t in tools]

        def make_config(think):
            cfg = dict(system_instruction=system,
                       tools=[types.Tool(function_declarations=decls)] if decls else None,
                       automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                       temperature=temperature)
            if think:
                try:
                    cfg["thinking_config"] = types.ThinkingConfig(thinking_level=think["thinkingLevel"])
                except Exception:  # an older google-genai without thinking levels: let the model decide
                    pass
            return types.GenerateContentConfig(**cfg)

        contents = self._contents(history)
        requested = self.model
        order = [self.model] + [m for m in GEMINI_FALLBACKS if m != self.model]
        errors, empty = [], []
        gone = set()  # models this key can't use at all
        no_think = set()  # models that refused the thinking setting
        for attempt in range(self.attempts):
            busy = []
            for model in order:
                started, finish, blocked, thought = False, None, None, False
                said = called = False
                think = None if model in no_think else _gemini_thinking(effort)
                try:
                    for chunk in self._client.models.generate_content_stream(
                            model=model, contents=contents, config=make_config(think)):
                        if chunk.usage_metadata and chunk.usage_metadata.prompt_token_count:
                            u = chunk.usage_metadata
                            yield ("usage", (u.prompt_token_count or 0, u.candidates_token_count or 0))
                        pf = getattr(chunk, "prompt_feedback", None)
                        if pf is not None and getattr(pf, "block_reason", None):
                            blocked = pf.block_reason
                        if not chunk.candidates:
                            continue
                        cand = chunk.candidates[0]
                        if getattr(cand, "finish_reason", None):
                            finish = cand.finish_reason
                        content = cand.content
                        for part in (content.parts if content and content.parts else []):
                            if part.thought:
                                thought = True
                                continue
                            if part.function_call:
                                started = called = True
                                fc = part.function_call
                                sig = base64.b64encode(part.thought_signature).decode() if part.thought_signature else None
                                yield ("tool_call", {"id": fc.id or _new_id(), "gid": fc.id, "name": fc.name,
                                                     "args": dict(fc.args or {}), "sig": sig})
                            elif part.text:
                                started = True
                                said = said or bool(part.text.strip())
                                yield ("text", part.text)
                    if not started or (not said and not called):  # no words: say why, let the next model answer
                        errors.append(f"{model}: {_empty_why(finish, blocked, thought)}")
                        empty.append(model)
                        continue
                    if model != requested and errors:
                        if requested in gone:
                            _remember_gone(requested, model)
                        yield ("notice", _handover_notice(requested, model, errors, requested in gone))
                    self.model = model  # stick with the one that works
                    return
                except Exception as e:  # noqa: BLE001 - try the next model
                    if started:
                        raise ProviderError(f"{model} stopped mid-answer: {e}")
                    msg = str(e)
                    if think and "thinking" in msg.lower() and ("INVALID_ARGUMENT" in msg or "400" in msg):
                        no_think.add(model)  # this model won't take the thinking setting: once more without it
                        busy.append(model)
                        continue
                    errors.append(f"{model}: {msg[:200]}")
                    if _model_gone(msg):
                        gone.add(model)
                        alt = _replacement(msg)
                        if alt and alt not in order:
                            order.insert(order.index(model) + 1, alt)  # Google's own suggestion goes next
                        continue
                    if "API key" in msg or "PERMISSION_DENIED" in msg:
                        raise ProviderError("Gemini refused the request.\n" + errors[-1])
                    if "INVALID_ARGUMENT" in msg and "model" not in msg.lower():
                        raise ProviderError("Gemini refused the request.\n" + errors[-1])
                    if any(code in msg for code in ("429", "503", "500", "UNAVAILABLE", "RESOURCE_EXHAUSTED",
                                                     "DEADLINE", "timed out", "Connection")):
                        busy.append(model)  # worth another try after a pause
            if not busy:
                break
            order = busy
            if any(m not in no_think for m in busy):
                time.sleep(4 * (attempt + 1))
        raise ProviderError(_gemini_gave_up(errors, empty))


    # ── same thing over plain HTTPS (no SDK) ──
    @staticmethod
    def _rest_contents(history):
        out, pending = [], []
        for m in history:
            if m["role"] == "tool":
                fr = {"name": m["name"], "response": {"output": m["result"]}}
                if m.get("gid"):
                    fr["id"] = m["gid"]
                pending.append({"functionResponse": fr})
                continue
            if pending:
                out.append({"role": "user", "parts": pending})
                pending = []
            if m["role"] == "user":
                out.append({"role": "user", "parts": [{"text": m["text"]}]})
            else:
                parts = [{"text": m["text"]}] if m.get("text") else []
                for tc in m.get("tool_calls", []):
                    fc = {"name": tc["name"], "args": tc["args"]}
                    if tc.get("gid"):
                        fc["id"] = tc["gid"]
                    part = {"functionCall": fc}
                    if tc.get("sig"):
                        part["thoughtSignature"] = tc["sig"]
                    parts.append(part)
                if parts:
                    out.append({"role": "model", "parts": parts})
        if pending:
            out.append({"role": "user", "parts": pending})
        return out

    def _stream_rest(self, history, system, tools, temperature, effort=None):
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": self._rest_contents(history),
                "generationConfig": {"temperature": temperature}}
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["parameters"]}
                for t in tools]}]
        requested = self.model
        order = [self.model] + [m for m in GEMINI_FALLBACKS if m != self.model]
        errors, empty = [], []
        gone = set()
        no_think = set()
        for attempt in range(self.attempts):
            busy = []
            for model in order:
                think = None if model in no_think else _gemini_thinking(effort)
                gen = dict(body["generationConfig"])
                if think:
                    gen["thinkingConfig"] = think
                data = json.dumps(dict(body, generationConfig=gen)).encode()
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
                req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **self._headers()})
                started, finish, blocked, thought = False, None, None, False
                said = called = False
                try:
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        for raw in resp:
                            line = raw.decode("utf-8", "replace").strip()
                            if not line.startswith("data:"):
                                continue
                            chunk = json.loads(line[5:])
                            u = chunk.get("usageMetadata") or {}
                            if u.get("promptTokenCount"):
                                yield ("usage", (u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)))
                            blocked = (chunk.get("promptFeedback") or {}).get("blockReason") or blocked
                            for cand in chunk.get("candidates", [])[:1]:
                                finish = cand.get("finishReason") or finish
                                for part in (cand.get("content") or {}).get("parts", []):
                                    if part.get("thought"):
                                        thought = True
                                        continue
                                    if "functionCall" in part:
                                        started = called = True
                                        fc = part["functionCall"]
                                        yield ("tool_call", {"id": fc.get("id") or _new_id(), "gid": fc.get("id"),
                                                             "name": fc["name"], "args": fc.get("args") or {},
                                                             "sig": part.get("thoughtSignature")})
                                    elif part.get("text"):
                                        started = True
                                        said = said or bool(part["text"].strip())
                                        yield ("text", part["text"])
                    if not started or (not said and not called):  # no words: say why, let the next model answer
                        errors.append(f"{model}: {_empty_why(finish, blocked, thought)}")
                        empty.append(model)
                        continue
                    if model != requested and errors:
                        if requested in gone:
                            _remember_gone(requested, model)
                        yield ("notice", _handover_notice(requested, model, errors, requested in gone))
                    self.model = model
                    return
                except urllib.error.HTTPError as e:
                    text = e.read().decode('utf-8', 'replace')
                    if think and e.code == 400 and "thinking" in text.lower():
                        no_think.add(model)  # this model won't take the thinking setting: once more without it
                        busy.append(model)
                        continue
                    msg = f"{e.code} {text[:200]}"
                    errors.append(f"{model}: {msg}")
                    if e.code == 404 or "no longer available" in text.lower():
                        gone.add(model)
                        alt = _replacement(text)
                        if alt and alt not in order:
                            order.insert(order.index(model) + 1, alt)  # Google's own suggestion goes next
                        continue  # no such model on this key: the next one
                    if e.code in (400, 401, 403):
                        hint = ("\nYour Google account may not be allowed to use this sign-in yet, or the sign-in expired. "
                                "Run: ara login google") if "oauth" in self.cred and e.code in (401, 403) else ""
                        raise ProviderError("Gemini refused the request.\n" + errors[-1] + hint)
                    if e.code in (429, 500, 503, 504):
                        busy.append(model)
                except Exception as e:  # noqa: BLE001
                    if started:
                        raise ProviderError(f"{model} stopped mid-answer: {e}")
                    errors.append(f"{model}: {e}")
                    busy.append(model)
            if not busy:
                break
            order = busy
            if any(m not in no_think for m in busy):
                time.sleep(4 * (attempt + 1))
        raise ProviderError(_gemini_gave_up(errors, empty))


def _gemini_gave_up(errors, empty):
    if empty and len(empty) * 2 >= len(errors):
        head = "Gemini's models finished without an answer. What each one said:"
    else:
        head = "Gemini didn't answer (busy or out of quota). Try again in a minute, or /model another."
    return head + "\n" + "\n".join(errors[-5:])


# ─────────────────── OpenAI-compatible (Hermes, OpenRouter, Ollama, LM Studio…) ───────────────────

class OpenAIProvider:
    name = "openai"

    def __init__(self, model=None, base_url=None, api_key=None, name="openai"):
        self.name = name
        self.base = (base_url or os.environ.get("ARA_BASE_URL") or "http://localhost:8642/v1").rstrip("/")
        self.key = api_key or os.environ.get("ARA_API_KEY") or os.environ.get("OPENAI_API_KEY") or "none"
        self.model = model or os.environ.get("ARA_MODEL") or "default"

    def _messages(self, history, system):
        msgs = [{"role": "system", "content": system}]
        for m in history:
            if m["role"] == "user":
                msgs.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                a = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    a["tool_calls"] = [{"id": tc["id"], "type": "function",
                                        "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])}}
                                       for tc in m["tool_calls"]]
                msgs.append(a)
            else:
                msgs.append({"role": "tool", "tool_call_id": m["id"], "content": m["result"]})
        return msgs

    def stream(self, history, system, tools, temperature=0.4, effort=None):
        body = {
            "model": self.model, "stream": True, "temperature": temperature,
            "messages": self._messages(history, system),
        }
        if "integrate.api.nvidia.com" in self.base:  # Nemotron thinks out loud unless told not to
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        if "anthropic.com" in self.base:  # Anthropic wants a reply length
            body["max_tokens"] = 16000
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self.key}
        if "openrouter.ai" in self.base:  # shows up as "Aradhya Code" in your OpenRouter activity
            headers.update({"HTTP-Referer": "https://taranidhran1206-a11y.github.io/aradhya-cli/",
                            "X-Title": "Aradhya Code"})
        req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(), headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=180)
        except Exception as e:
            from .engines import friendly_error
            raise ProviderError(f"{self.name} ({self.model}): {friendly_error(e)}")
        calls = {}
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("usage"):
                    u = obj["usage"]
                    yield ("usage", (u.get("prompt_tokens", 0), u.get("completion_tokens", 0)))
                for ch in obj.get("choices", []):
                    delta = ch.get("delta") or {}
                    if delta.get("content"):
                        yield ("text", delta["content"])
                    for tc in delta.get("tool_calls") or []:
                        c = calls.setdefault(tc.get("index", 0), {"id": None, "name": "", "args": ""})
                        if tc.get("id"):
                            c["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            c["name"] += fn["name"]
                        if fn.get("arguments"):
                            c["args"] += fn["arguments"]
        for _, c in sorted(calls.items()):
            try:
                args = json.loads(c["args"] or "{}")
            except ValueError:
                args = {"_raw": c["args"]}
            yield ("tool_call", {"id": c["id"] or _new_id(), "name": c["name"], "args": args, "sig": None})


# ─────────────────────────── backups ───────────────────────────

def _label(prov):
    from . import engines
    e = engines.get(prov.name)
    return f"{e.name if e else prov.name} · {prov.model}"


def _reason(err):
    """A few words on why a brain failed, for the one-line notice."""
    msg = str(err).splitlines()[0] if str(err) else ""
    low = msg.lower()
    if "quota" in low or "429" in low or "rate limit" in low or "busy" in low:
        return "is out of quota or busy"
    if "refused" in low or "401" in low or "403" in low:
        return "refused the key or sign-in"
    if "isn't connected" in low or low.startswith("no ") and "key" in low:
        return "isn't connected"
    if "wasn't found" in low or "404" in low or "not found" in low:
        return "doesn't have that model"
    if "couldn't reach" in low or "timed out" in low:
        return "couldn't be reached"
    return "didn't answer (" + msg[:80] + ")"


class Failover:
    """Her brain, plus backups. When it can't answer (out of quota, missing, down), the next connected brain
    answers instead, she says so in one line, and keeps using it for the rest of the session.
    Backups come from ~/.aradhya/config.json: "auto" (every brain you've connected, the default), a list, or []."""

    def __init__(self, primary):
        self.__dict__["current"] = primary

    @property
    def name(self):
        return self.current.name

    @property
    def model(self):
        return self.current.model

    @model.setter
    def model(self, value):
        self.current.model = value

    def __getattr__(self, attr):  # base, cred, … of the brain she's using now
        cur = self.__dict__.get("current")
        if cur is None:
            raise AttributeError(attr)
        return getattr(cur, attr)

    def __setattr__(self, attr, value):
        if attr in ("current", "model"):
            object.__setattr__(self, attr, value)
        else:
            setattr(self.current, attr, value)

    def stream(self, history, system, tools, temperature=0.4, effort=None):
        from . import engines
        backups = engines.backup_chain(self.current.name, self.current.model)
        if hasattr(self.current, "attempts"):
            self.current.attempts = 1 if backups else 3
        candidates = [lambda: self.current] + [lambda e=e, m=m: provider_for(e, m) for e, m in backups]
        tried = []
        for i, make in enumerate(candidates):
            try:
                prov = make()
            except ProviderError as e:
                tried.append(f"{e}".splitlines()[0])
                continue
            if i and hasattr(prov, "attempts"):
                prov.attempts = 1 if i < len(candidates) - 1 else 3
            started = False
            try:
                for ev in (prov.stream(history, system, tools, temperature, effort=effort) if effort
                           else prov.stream(history, system, tools, temperature)):
                    if not started:
                        started = True
                        if i:
                            self.current = prov
                            yield ("notice", f"{tried[0]}, so {_label(prov)} took over for this session.")
                    yield ev
                if i and not started:
                    self.current = prov
                return
            except ProviderError as e:
                if started or not backups:
                    raise
                tried.append(f"{_label(prov)} {_reason(e)}")
        raise ProviderError("None of her brains answered:\n" + "\n".join(tried) +
                            "\nSwitch: /model · Sign in on the website: /login openrouter · Paste a key: /key <brain> <key>")


def with_backups(provider):
    return provider if isinstance(provider, (Failover, ScriptedProvider)) else Failover(provider)


# ─────────────────────────── Scripted (tests) ───────────────────────────

class ScriptedProvider:
    """Replays canned turns. Each turn is a list of events; used by the test suite."""
    name = "scripted"
    model = os.environ.get("ARA_SCRIPT_MODEL", "scripted")  # what demos show as the model name

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def stream(self, history, system, tools, temperature=0.4, effort=None):
        self.seen.append(json.loads(json.dumps(history)))
        if not self.turns:
            yield ("text", "(no more scripted turns)")
            return
        for ev in self.turns.pop(0):
            if ev[0] == "sleep":
                time.sleep(ev[1])
                continue
            if ev[0] == "stream":  # type text out slowly
                for i in range(0, len(ev[1]), 6):
                    time.sleep(0.03)
                    yield ("text", ev[1][i:i + 6])
                continue
            yield tuple(ev)


def make_provider(kind=None, model=None, base_url=None):
    """Build the provider from flags, environment and ~/.aradhya/config.json. ProviderError("NOT_SET_UP")
    means nothing has been chosen yet (onboarding should run)."""
    from . import engines
    if (kind or os.environ.get("ARA_PROVIDER")) == "scripted":  # for demos and UI tests: ARA_SCRIPT=turns.json
        return ScriptedProvider(json.load(open(os.environ["ARA_SCRIPT"], encoding="utf-8")))
    try:
        engine, model, base_url = engines.resolve(kind, model, base_url)
    except ValueError as e:
        raise ProviderError(str(e))
    if engine is None:
        raise ProviderError("NOT_SET_UP")
    return with_backups(provider_for(engine, model, base_url))


def provider_for(engine, model, base_url=None, cred=None):
    from . import engines
    cred = cred if cred is not None else engines.credential(engine)
    if engine.kind == "gemini":
        if not cred:
            raise ProviderError(f"{engine.name} isn't connected yet. Run: ara login {engine.id}")
        return GeminiProvider(model=model, cred=cred, name=engine.id)
    if not cred:
        raise ProviderError(f"No {engine.name} key yet. Run: ara login {engine.id}")
    return OpenAIProvider(model=model, base_url=base_url or engine.base, api_key=cred.get("key") or "none",
                          name=engine.id)
