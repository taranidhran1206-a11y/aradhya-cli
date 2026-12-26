"""Backup brains: when her brain is out of quota, missing or down, the next connected one answers.
No network: brains are fakes. Run: python3 -m unittest tests.test_backups"""
import importlib
import io
import os
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

KEYS = ("ARA_PROVIDER", "ARA_MODEL", "ARA_BASE_URL", "ARA_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "NOUS_API_KEY", "GROQ_API_KEY",
        "DEEPSEEK_API_KEY", "XAI_API_KEY", "MISTRAL_API_KEY")


class FakeBrain:
    """Answers, or fails the way a real provider would (ProviderError before or after it starts talking)."""

    def __init__(self, name, model, fail=None, after_text=False):
        self.name, self.model, self.fail, self.after_text = name, model, fail, after_text
        self.calls = 0
        self.base = f"https://{name}.example/v1"

    def stream(self, history, system, tools, temperature=0.4):
        from ara_code.providers import ProviderError
        self.calls += 1
        if self.fail and self.after_text:
            yield ("text", "half an ans")
            raise ProviderError(self.fail)
        if self.fail:
            raise ProviderError(self.fail)
        yield ("text", f"hi from {self.name}")
        yield ("usage", (10, 3))


class _Brains(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.old_env = dict(os.environ)
        os.environ["ARA_HOME"] = self.tmp.name
        for k in KEYS:
            os.environ.pop(k, None)
        import ara_code.engines, ara_code.providers, ara_code.onboarding
        self.engines = importlib.reload(ara_code.engines)
        self.providers = importlib.reload(ara_code.providers)
        self.onboarding = importlib.reload(ara_code.onboarding)
        self.made = {}

        def fake_provider_for(engine, model, base_url=None, cred=None):
            b = self.made.get(engine.id) or FakeBrain(engine.id, model)
            b.model = model
            self.made[engine.id] = b
            return b

        self._pf = mock.patch.object(self.providers, "provider_for", side_effect=fake_provider_for)
        self._pf.start()

    def tearDown(self):
        self._pf.stop()
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def run_stream(self, prov):
        return list(prov.stream([{"role": "user", "text": "hey"}], "sys", []))


class BackupTests(_Brains):

    def test_backup_answers_and_she_sticks_with_it(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        os.environ["GROQ_API_KEY"] = "gsk"
        main = FakeBrain("gemini", "gemini-flash-latest", fail="Gemini didn't answer (busy or out of quota).")
        prov = self.providers.Failover(main)
        events = self.run_stream(prov)
        self.assertEqual(events[0][0], "notice")
        self.assertIn("so OpenAI · gpt-6.2-sol took over", events[0][1])
        self.assertIn(("text", "hi from openai"), events)
        self.assertEqual((prov.name, prov.model), ("openai", "gpt-6.2-sol"))
        # the next message goes straight to the backup, no notice
        events = self.run_stream(prov)
        self.assertEqual(events[0], ("text", "hi from openai"))
        self.assertEqual(main.calls, 1)

    def test_every_brain_failing_lists_them_and_how_to_fix(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        self.made["openai"] = FakeBrain("openai", "gpt-6.2-sol", fail="openai (gpt-6.2-sol): Out of quota or rate limited")
        prov = self.providers.Failover(FakeBrain("gemini", "g", fail="Gemini refused the request.\n403"))
        with self.assertRaises(self.providers.ProviderError) as cm:
            self.run_stream(prov)
        msg = str(cm.exception)
        self.assertIn("None of her brains answered", msg)
        self.assertIn("OpenAI · gpt-6.2-sol is out of quota", msg)
        self.assertIn("/login openrouter", msg)

    def test_no_backups_keeps_the_original_error(self):
        prov = self.providers.Failover(FakeBrain("gemini", "g", fail="Gemini didn't answer (busy or out of quota)."))
        with self.assertRaises(self.providers.ProviderError) as cm:
            self.run_stream(prov)
        self.assertEqual(str(cm.exception), "Gemini didn't answer (busy or out of quota).")

    def test_failing_mid_answer_does_not_switch(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        prov = self.providers.Failover(FakeBrain("gemini", "g", fail="stopped mid-answer", after_text=True))
        with self.assertRaises(self.providers.ProviderError):
            self.run_stream(prov)
        self.assertEqual(prov.name, "gemini")
        self.assertNotIn("openai", self.made)

    def test_backups_off(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        self.engines.save_config(backups=[])
        self.assertEqual(self.engines.backup_chain("gemini", "g"), [])

    def test_backup_list_order_and_unconnected_are_skipped(self):
        os.environ["GROQ_API_KEY"] = "gsk"
        self.engines.save_config(backups=[{"engine": "openai", "model": "gpt-5"},
                                          {"engine": "groq", "model": "llama-3.3-70b-versatile"}])
        chain = [(e.id, m) for e, m in self.engines.backup_chain("gemini", "g")]
        self.assertEqual(chain, [("groq", "llama-3.3-70b-versatile")])  # no OpenAI key yet

    def test_auto_skips_local_servers_and_itself(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        os.environ["ARA_API_KEY"] = "x"  # Hermes / Custom
        ids = [e.id for e, _ in self.engines.backup_chain("openai", "gpt-5-mini")]
        self.assertEqual(ids, [])

    def test_gemini_retries_less_when_a_backup_is_waiting(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        main = FakeBrain("gemini", "g")
        main.attempts = 3
        self.run_stream(self.providers.Failover(main))
        self.assertEqual(main.attempts, 1)

    def test_it_looks_like_the_brain_she_is_using(self):
        main = FakeBrain("openrouter", "openrouter/auto")
        prov = self.providers.Failover(main)
        prov.model = "anthropic/claude-sonnet-4.5"
        self.assertEqual(main.model, "anthropic/claude-sonnet-4.5")
        self.assertEqual(prov.base, "https://openrouter.example/v1")
        self.assertIs(self.providers.with_backups(prov), prov)

    def test_agent_shows_the_notice(self):
        from ara_code.agent import Agent
        from ara_code.tools import ToolBox
        os.environ["OPENAI_API_KEY"] = "sk-o"
        lines = []
        ui = types.SimpleNamespace(persona="aradhya", assistant_start=lambda: None, assistant_delta=lambda t: None,
                                   assistant_end=lambda t: lines.append(("say", t)),
                                   notice=lambda m: lines.append(("notice", m)), error=lambda m: lines.append(("error", m)))
        prov = self.providers.Failover(FakeBrain("gemini", "g", fail="Gemini didn't answer (busy or out of quota)."))
        with TemporaryDirectory() as d:
            Agent(prov, ToolBox(Path(d), ui), ui).run("hey")
        self.assertEqual(lines[0][0], "notice")
        self.assertEqual(lines[-1], ("say", "hi from openai"))


class RefreshTests(_Brains):
    def test_new_key_or_chosen_brain_takes_effect(self):
        import ara_code.cli as cli
        importlib.reload(cli)
        os.environ["OPENAI_API_KEY"] = "sk-o"
        printed = []
        ui = types.SimpleNamespace(console=types.SimpleNamespace(print=printed.append))
        agent = types.SimpleNamespace(provider=self.providers.Failover(FakeBrain("openai", "gpt-5")))
        with mock.patch.object(cli, "provider_for", self.providers.provider_for):
            before = {"engine": None, "model": None, "base_url": None}
            cli.refresh_brain(ui, agent, before)  # nothing chosen: same brain and model, rebuilt
            self.assertEqual((agent.provider.name, agent.provider.model), ("openai", "gpt-5"))
            self.assertEqual(printed, [])
            self.engines.save_config(engine="groq", model="llama-3.3-70b-versatile")
            os.environ["GROQ_API_KEY"] = "gsk"
            cli.refresh_brain(ui, agent, before)  # you picked Groq during /login
            self.assertEqual((agent.provider.name, agent.provider.model), ("groq", "llama-3.3-70b-versatile"))
            self.assertIn("Groq", printed[-1])


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.old_env = dict(os.environ)
        os.environ["ARA_HOME"] = self.tmp.name
        for k in KEYS:
            os.environ.pop(k, None)
        import ara_code.engines, ara_code.onboarding
        self.engines = importlib.reload(ara_code.engines)
        self.onboarding = importlib.reload(ara_code.onboarding)
        from rich.console import Console
        self.out, self.errors = io.StringIO(), []
        self.ui = types.SimpleNamespace(console=Console(file=self.out, width=120, color_system=None),
                                        error=self.errors.append)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def test_backup_command(self):
        os.environ["OPENAI_API_KEY"] = "sk-o"
        self.onboarding.backup_cmd(self.ui, "", current=("gemini", "g"))
        self.assertIn("1. OpenAI · gpt-6.2-sol", self.out.getvalue())
        self.onboarding.backup_cmd(self.ui, "add groq", current=("gemini", "g"))
        self.assertIn("isn't connected yet", self.out.getvalue())
        self.assertEqual(self.engines.load_config()["backups"], [{"engine": "groq", "model": "openai/gpt-oss-120b"}])
        self.onboarding.backup_cmd(self.ui, "off", current=("gemini", "g"))
        self.assertEqual(self.engines.load_config()["backups"], [])
        self.onboarding.backup_cmd(self.ui, "auto", current=("gemini", "g"))
        self.assertEqual(self.engines.backup_setting(), "auto")
        self.assertEqual(self.onboarding.backup_cmd(self.ui, "nonsense"), 1)

    def test_key_command_checks_before_saving(self):
        bad = urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO(b"{}"))
        with mock.patch.object(self.engines, "list_models", side_effect=bad):
            self.assertEqual(self.onboarding.key_cmd(self.ui, "openai", "sk-bad"), 1)
        self.assertNotIn("openai", self.engines.load_auth())
        os.environ["OPENAI_API_KEY"] = "sk-env"
        with mock.patch.object(self.engines, "list_models", return_value=["gpt-5-mini"]):
            self.assertEqual(self.onboarding.key_cmd(self.ui, "openai", "sk-new-9876"), 0)
        cred = self.engines.credential(self.engines.get("openai"))
        self.assertEqual((cred["key"], cred["from"]), ("sk-new-9876", "saved"))
        self.assertEqual(self.onboarding.key_cmd(self.ui, "google", "x"), 1)


if __name__ == "__main__":
    unittest.main()
