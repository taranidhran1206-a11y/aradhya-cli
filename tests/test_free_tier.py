"""Free keys: empty answers move on to the next model and say why; no-credit accounts are named as such."""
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
from ara_code.onboarding import clean_name  # noqa: E402
from ara_code.providers import GeminiProvider  # noqa: E402


def sdk_chunk(text=None, thought=None, finish=None):
    parts = []
    if thought:
        parts.append(NS(thought=True, text=thought, function_call=None, thought_signature=None))
    if text:
        parts.append(NS(thought=False, text=text, function_call=None, thought_signature=None))
    return NS(usage_metadata=None, prompt_feedback=None,
              candidates=[NS(finish_reason=finish, content=NS(parts=parts))])


class FakeModels:
    def __init__(self, answers):
        self.answers, self.asked, self.configs = answers, [], []

    def generate_content_stream(self, model, contents, config):
        self.asked.append(model)
        self.configs.append(config)
        a = self.answers.get(model, [])
        if isinstance(a, Exception):
            raise a
        return iter(a)


def gemini_with(answers):
    g = GeminiProvider(model="gemini-4-hydrogen", api_key="k")
    g._client = NS(models=FakeModels(answers))
    return g


@unittest.skipUnless(__import__("importlib").util.find_spec("google.genai"), "needs google-genai")
class EmptyAnswers(unittest.TestCase):
    def test_an_empty_model_hands_over_and_says_why(self):
        g = gemini_with({"gemini-4-hydrogen": [sdk_chunk(thought="hmm", finish="STOP")],
                         "gemini-flash-latest": [sdk_chunk(text="Hi Tarani!", finish="STOP")]})
        events = list(g.stream([{"role": "user", "text": "hi"}], "sys", [], effort="low"))
        texts = [v for k, v in events if k == "text"]
        notes = [v for k, v in events if k == "notice"]
        self.assertEqual(texts, ["Hi Tarani!"])
        self.assertIn("gemini-4-hydrogen: thought about it but never answered", notes[0])
        self.assertEqual(g.model, "gemini-flash-latest")

    def test_all_empty_explains_each_model(self):
        g = gemini_with({m: [sdk_chunk(finish="MAX_TOKENS")] for m in ["gemini-4-hydrogen"] + providers.GEMINI_FALLBACKS})
        with self.assertRaises(Exception) as ctx:  # other tests reload the module, so match by name
            list(g.stream([{"role": "user", "text": "hi"}], "sys", []))
        self.assertEqual(type(ctx.exception).__name__, "ProviderError")
        msg = str(ctx.exception)
        self.assertTrue(msg.startswith("Gemini's models finished without an answer"), msg)
        self.assertIn("ran out of room while thinking (MAX_TOKENS)", msg)

    def test_quick_checks_ask_for_little_thinking(self):
        g = gemini_with({"gemini-4-hydrogen": [sdk_chunk(text="Hey!")]})
        list(g.stream([{"role": "user", "text": "hi"}], "sys", [], effort="low"))
        cfg = g._client.models.configs[0]
        level = getattr(getattr(cfg, "thinking_config", None), "thinking_level", None)
        if level is not None:  # older google-genai has no thinking levels; then it's left out
            self.assertIn("LOW", str(level).upper())


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def sse(*chunks):
    return FakeResp("".join("data: " + json.dumps(c) + "\n\n" for c in chunks).encode())


class RestPath(unittest.TestCase):
    def test_rest_empty_then_answer(self):
        g = GeminiProvider(model="gemini-4-hydrogen", api_key="k")
        g._client = None
        calls = []

        def fake_urlopen(req, timeout=120):
            calls.append((req.full_url, json.loads(req.data)))
            if "gemini-4-hydrogen" in req.full_url:
                return sse({"candidates": [{"content": {"parts": [{"text": "...", "thought": True}]},
                                            "finishReason": "STOP"}]})
            return sse({"candidates": [{"content": {"parts": [{"text": "Vanakkam!"}]}, "finishReason": "STOP"}]})

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            events = list(g.stream([{"role": "user", "text": "hi"}], "sys", [], effort="low"))
        self.assertEqual([v for k, v in events if k == "text"], ["Vanakkam!"])
        self.assertEqual(calls[0][1]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})

    def test_rest_model_that_refuses_thinking_is_asked_again_without_it(self):
        g = GeminiProvider(model="gemini-2.5-flash", api_key="k")
        g._client = None
        bodies = []

        def fake_urlopen(req, timeout=120):
            body = json.loads(req.data)
            bodies.append(body)
            if "thinkingConfig" in body["generationConfig"]:
                raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(
                    b'{"error":{"message":"Thinking level is not supported for this model."}}'))
            return sse({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

        with mock.patch("urllib.request.urlopen", fake_urlopen), mock.patch("time.sleep"):
            events = list(g.stream([{"role": "user", "text": "hi"}], "sys", [], effort="low"))
        self.assertEqual([v for k, v in events if k == "text"], ["ok"])
        self.assertNotIn("thinkingConfig", bodies[-1]["generationConfig"])


class Wording(unittest.TestCase):
    def err(self, code, body):
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps(body).encode()))

    def test_no_credits_is_named(self):
        e = self.err(429, {"error": {"message": "You have no credits remaining. Add credits to continue.",
                                     "type": "insufficient_quota"}})
        self.assertTrue(engines.friendly_error(e).startswith("This account has no credits"))
        self.assertTrue(engines.friendly_error(self.err(402, {"error": {"message": "Insufficient credits"}}))
                        .startswith("This account has no credits"))
        self.assertTrue(engines.friendly_error(self.err(429, {"error": {"message": "Rate limit reached"}}))
                        .startswith("Out of quota or rate limited"))

    def test_free_brains(self):
        self.assertEqual(engines.get("openrouter").default_model, "openrouter/free")
        nv = engines.get("nvidia")
        self.assertEqual(nv.base, "https://integrate.api.nvidia.com/v1")
        self.assertEqual(nv.env, ("NVIDIA_API_KEY",))

    def test_names_lose_stray_symbols(self):
        self.assertEqual(clean_name("Tarani\\"), "Tarani")
        self.assertEqual(clean_name("  Mary-Jane O'Neil "), "Mary-Jane O'Neil")
        self.assertEqual(clean_name("\\"), "")


if __name__ == "__main__":
    unittest.main()
