"""Models Google refuses: its suggested replacement is tried next, for that session only. Slow and blank models.
Read-only commands with harmless redirections don't ask."""
import io
import json
import os
import sys
import unittest
import urllib.error
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ara_code import engines, providers  # noqa: E402
from ara_code.providers import GeminiProvider  # noqa: E402
from ara_code.tools import is_safe_command  # noqa: E402

GONE_MSG = ('{"error": {"code": 404, "message": "This model models/gemini-4-argon is no longer available to new users. '
            'Please update your code to use models/gemini-4-carbon for the latest features and improvements.", '
            '"status": "NOT_FOUND"}}')


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def sse(text):
    return FakeResp(("data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}) + "\n\n").encode())


class Config:
    """A config.json kept in memory."""

    def __init__(self, **start):
        self.data = dict(start)

    def load(self):
        return dict(self.data)

    def save(self, **changes):
        for k, v in changes.items():
            if v is None:
                self.data.pop(k, None)
            else:
                self.data[k] = v
        return self.data


class RetiredModelRest(unittest.TestCase):
    def run_with(self, cfg):
        g = GeminiProvider(model="gemini-4-argon", api_key="k")
        g._client = None
        asked = []

        def fake_urlopen(req, timeout=120):
            model = req.full_url.split("/models/")[1].split(":")[0]
            asked.append(model)
            if model == "gemini-4-argon":
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(GONE_MSG.encode()))
            return sse("Hi!")

        with mock.patch("urllib.request.urlopen", fake_urlopen), \
                mock.patch.object(engines, "load_config", cfg.load), mock.patch.object(engines, "save_config", cfg.save):
            events = list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        return g, asked, events

    def test_googles_suggestion_is_tried_next_for_this_session_only(self):
        cfg = Config(engine="gemini", model="gemini-4-argon")
        g, asked, events = self.run_with(cfg)
        self.assertEqual(asked, ["gemini-4-argon", "gemini-4-carbon"])
        self.assertEqual(g.model, "gemini-4-carbon")  # this session
        self.assertEqual(cfg.data, {"engine": "gemini", "model": "gemini-4-argon"})  # her saved choice is kept
        note = [v for k, v in events if k == "notice"][0]
        self.assertIn("Google refused gemini-4-argon just now", note)
        self.assertIn("gemini-4-carbon answered instead", note)


@unittest.skipUnless(__import__("importlib").util.find_spec("google.genai"), "needs google-genai")
class RetiredModelSdk(unittest.TestCase):
    def test_sdk_path_switches_too(self):
        part = NS(thought=False, text="Hey!", function_call=None, thought_signature=None)
        ok = NS(usage_metadata=None, prompt_feedback=None, candidates=[NS(finish_reason="STOP", content=NS(parts=[part]))])
        asked = []

        def gen(model, contents, config):
            asked.append(model)
            if model == "gemini-4-argon":
                raise RuntimeError("404 NOT_FOUND. " + GONE_MSG)
            return iter([ok])

        g = GeminiProvider(model="gemini-4-argon", api_key="k")
        g._client = NS(models=NS(generate_content_stream=gen))
        list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        self.assertEqual(asked, ["gemini-4-argon", "gemini-4-carbon"])
        self.assertEqual(g.model, "gemini-4-carbon")

    def test_a_refused_key_is_still_an_error(self):
        g = GeminiProvider(model="gemini-flash-latest", api_key="k")

        def gen(model, contents, config):
            raise RuntimeError("400 INVALID_ARGUMENT. API key not valid. Please pass a valid API key.")

        g._client = NS(models=NS(generate_content_stream=gen))
        with self.assertRaises(Exception) as ctx:
            list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        self.assertEqual(type(ctx.exception).__name__, "ProviderError")
        self.assertIn("refused", str(ctx.exception))


class ModelList(unittest.TestCase):
    def test_retired_and_paid_gemini_models(self):
        listed = {"models": [{"name": "models/" + n, "supportedGenerationMethods": ["generateContent"]}
                             for n in ("gemini-4-argon", "gemini-4-carbon", "gemini-helium", "gemini-flash-latest",
                                       "gemini-3.6-flash", "gemini-3.8-flash", "gemini-decision-2")]}
        with mock.patch.object(engines, "_http", lambda *a, **k: listed):
            names = engines.list_models(engines.get("gemini"), cred={"key": "k"})
        self.assertEqual(names[:3], ["gemini-flash-latest", "gemini-helium", "gemini-3.8-flash"])
        self.assertNotIn("gemini-4-argon", names)  # retired: new projects can't call it
        self.assertNotIn("gemini-decision-2", names)  # a scoring model, not a chat one
        self.assertTrue(engines.heavy_model("gemini-4-carbon") and engines.heavy_model("gemini-4-neon"))
        self.assertFalse(engines.heavy_model("gemini-helium"))

    def test_newest_of_each_family_comes_first(self):
        r = lambda eid, names: engines.rank(engines.get(eid), names)  # noqa: E731
        self.assertEqual(r("openai", ["gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"])[:2],
                         ["gpt-6.2-sol", "gpt-6.3-astra"])
        self.assertEqual(r("xai", ["grok-4.20-beta", "grok-4.6", "grok-4.7"])[0], "grok-4.7")
        self.assertEqual(r("anthropic", ["claude-sonnet-5", "claude-sonnet-5-5", "claude-sonnet-4-5-20250929"])[0],
                         "claude-sonnet-5-5")
        self.assertEqual(r("deepseek", ["deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"]),
                         ["deepseek-v4-pro", "deepseek-flash"])
        self.assertEqual(r("nvidia", ["nvidia/nemotron-3-super-120b-a12b", "nvidia/nemotron-3-ultra-550b-a55b"]),
                         ["nvidia/nemotron-3-ultra-550b-a55b"])
        self.assertEqual(r("mistral", ["devstral-2512", "mistral-large-latest", "mistral-medium-latest"]),
                         ["mistral-medium-latest", "mistral-large-latest"])

    def test_defaults_are_current(self):
        want = {"gemini": "gemini-flash-latest", "openai": "gpt-6.2-sol", "anthropic": "claude-sonnet-5-5",
                "deepseek": "deepseek-v4-pro", "mistral": "mistral-medium-latest", "xai": "grok-4.7",
                "nvidia": "nvidia/nemotron-3-ultra-550b-a55b", "groq": "openai/gpt-oss-120b", "ollama": "qwen3.5:9b"}
        for eid, model in want.items():
            self.assertEqual(engines.get(eid).default_model, model, eid)
            e = engines.get(eid)  # a brain's own default must never be one it hides
            self.assertFalse(any(__import__("re").search(p, model, __import__("re").I) for p in e.skip), eid)


class ReadOnlyCommands(unittest.TestCase):
    def test_harmless_redirections_dont_ask(self):
        for c in ("which python python3 node 2>&1", "which node 2>/dev/null || echo none", "node --version",
                  "python3 -V", "command -v git", "type python3", "npm -v", "cat a.txt 2>&1 | grep x"):
            self.assertTrue(is_safe_command(c), c)

    def test_writing_or_running_still_asks(self):
        for c in ("ls > out.txt", "echo hi>x", "ls 2>&1>out", "./build.sh --version", "command make",
                  "rm -rf build 2>/dev/null", "python3 script.py", "npm install"):
            self.assertFalse(is_safe_command(c), c)


if __name__ == "__main__":
    unittest.main()


class InSessionModelPick(unittest.TestCase):
    def test_model_is_checked_before_it_is_saved(self):
        from ara_code import onboarding
        calls, saved = [], {}
        picks = iter([0])  # "Another model"

        def step_model(w):
            calls.append("model")
            w.model = "gemini-4-argon"

        def step_check(w):
            calls.append("check")
            w.model = "gemini-4-carbon"  # what answered the hello
            return None

        ui = NS(console=mock.MagicMock(), name="Jordan")
        cfg = Config(engine="gemini", model="gemini-flash-latest")
        with mock.patch.object(onboarding, "pick", lambda *a, **k: next(picks)), \
                mock.patch.object(onboarding.Wizard, "step_model", step_model), \
                mock.patch.object(onboarding.Wizard, "step_check", step_check), \
                mock.patch.object(engines, "load_config", cfg.load), mock.patch.object(engines, "save_config", cfg.save), \
                mock.patch.object(engines, "resolve", lambda: (engines.get("gemini"), "gemini-flash-latest", None)), \
                mock.patch.object(engines, "credential", lambda e: {"key": "k"}):
            res = onboarding.pick_model(ui, engines.get("gemini"), None, "gemini-flash-latest")
        self.assertEqual(calls, ["model", "check"])
        self.assertEqual(res, ("model", "gemini-4-carbon"))
        self.assertEqual(cfg.data["model"], "gemini-4-carbon")


class SlowAndBlankModels(unittest.TestCase):
    def test_a_slow_model_is_not_cut_off_before_it_speaks(self):
        from ara_code import onboarding
        clock = iter([0, 70, 70, 71, 71, 72, 72, 73])

        class Slow:
            model = "gemini-4-carbon"

            def stream(self, *a, **k):
                yield ("usage", (10, 0))  # first thing after a long think: the token count, then the words
                yield ("text", "Hi Jordan!")

        w = onboarding.Wizard.__new__(onboarding.Wizard)
        w.c, w.engine, w.model, w.base_url, w.cred, w.name = mock.MagicMock(), engines.get("gemini"), \
            "gemini-4-carbon", None, {"key": "k"}, "Jordan"
        w.done_line = mock.MagicMock()
        w.warn = mock.MagicMock()
        with mock.patch("ara_code.providers.provider_for", lambda *a, **k: Slow()), \
                mock.patch.object(onboarding.time, "time", lambda: next(clock, 80)):
            self.assertIsNone(w.step_check())
        w.warn.assert_not_called()

    def test_blank_answers_hand_over_to_the_next_model(self):
        g = GeminiProvider(model="gemini-4-carbon", api_key="k")
        g._client = None
        asked = []

        def fake_urlopen(req, timeout=120):
            model = req.full_url.split("/models/")[1].split(":")[0]
            asked.append(model)
            return sse("  \n" if model == "gemini-4-carbon" else "Hello!")

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            events = list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        self.assertEqual(asked[:2], ["gemini-4-carbon", providers.GEMINI_FALLBACKS[0]])
        self.assertIn("Hello!", [v for k, v in events if k == "text"])
        self.assertEqual(g.model, providers.GEMINI_FALLBACKS[0])

    def test_heavy_models_are_marked(self):
        for m in ("gemini-4-carbon", "gemini-4-argon", "gemini-2.5-pro", "gemini-pro-latest"):
            self.assertTrue(engines.heavy_model(m), m)
        for m in ("gemini-flash-latest", "gemini-3.8-flash", "gemini-flash-lite-latest", "gpt-5-mini"):
            self.assertFalse(engines.heavy_model(m), m)
