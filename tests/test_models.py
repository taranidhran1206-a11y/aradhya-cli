"""Models a key can't use: Google's suggested replacement is tried, the one that answers is saved, the dead one is
hidden from /model. Read-only commands with harmless redirections don't ask."""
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

    def test_googles_suggestion_is_tried_next_and_saved(self):
        cfg = Config(engine="gemini", model="gemini-4-argon")
        g, asked, events = self.run_with(cfg)
        self.assertEqual(asked, ["gemini-4-argon", "gemini-4-carbon"])
        self.assertEqual(g.model, "gemini-4-carbon")
        self.assertEqual(cfg.data["model"], "gemini-4-carbon")
        self.assertEqual(cfg.data["gone_models"], ["gemini-4-argon"])
        note = [v for k, v in events if k == "notice"][0]
        self.assertIn("isn't available to your key any more", note)
        self.assertIn("gemini-4-carbon", note)

    def test_a_different_saved_model_is_left_alone(self):
        cfg = Config(engine="gemini", model="gemini-flash-latest")
        self.run_with(cfg)
        self.assertEqual(cfg.data["model"], "gemini-flash-latest")
        self.assertEqual(cfg.data["gone_models"], ["gemini-4-argon"])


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
        cfg = Config(engine="gemini", model="gemini-4-argon")
        with mock.patch.object(engines, "load_config", cfg.load), mock.patch.object(engines, "save_config", cfg.save):
            list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        self.assertEqual(asked, ["gemini-4-argon", "gemini-4-carbon"])
        self.assertEqual(cfg.data["model"], "gemini-4-carbon")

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
    def test_gone_models_are_hidden(self):
        listed = {"models": [{"name": "models/" + n, "supportedGenerationMethods": ["generateContent"]}
                             for n in ("gemini-4-argon", "gemini-4-carbon", "gemini-flash-latest")]}
        cfg = Config(engine="gemini", gone_models=["gemini-4-argon"])
        with mock.patch.object(engines, "_http", lambda *a, **k: listed), \
                mock.patch.object(engines, "load_config", cfg.load):
            names = engines.list_models(engines.get("gemini"), cred={"key": "k"})
        self.assertNotIn("gemini-4-argon", names)
        self.assertEqual(names[0], "gemini-flash-latest")
        self.assertIn("gemini-4-carbon", names)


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
