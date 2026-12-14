# id: tests.test_providers
# what: provider calls stop cleanly on a vanished lane log or a big prompt, and each engine's argv carries its role flags
# cmd: python3 -m unittest tests/test_providers.py
# reads: ade/providers.py
# writes: nothing
import os
import tempfile
import unittest
from unittest import mock

from ade import providers


class ProviderCalls(unittest.TestCase):
    def test_lane_log_and_big_prompt(self):
        from pathlib import Path
        from types import SimpleNamespace
        # guards the contract: a lane log that vanishes mid-call is a provider.failed stop naming the cure, with the call recorded as failed
        import sys
        from ade.refuse import Refusal
        with tempfile.TemporaryDirectory() as d:
            kill = "import os,sys;os.remove(sys.argv[1])"
            ctx = SimpleNamespace(state=Path(d), root=Path(d), cfg={"roles": {"b": {"provider": "e", "models": {"e": "m"}}},
                                                      "permissions": {"lane_mode": "x"},
                                                      "providers": {"e": {"cmd": [sys.executable, "-c", kill, str(Path(d) / "lanes" / "c1.log")]}}})
            if os.name != "nt":  # Windows cannot delete the log while the call holds it open
                with mock.patch.object(providers.telemetry, "record") as rec, mock.patch.object(providers, "effort_args", return_value=[]), \
                        mock.patch.object(providers, "compaction_args", return_value=[]), mock.patch.dict(os.environ, {"ADE_PROVIDER": ""}):
                    with self.assertRaises(Refusal) as cm:
                        providers.call(ctx, "b", "p", d, {"id": "c1"})
                self.assertEqual(cm.exception.code, "provider.failed")
                self.assertIn("ade loop c1", cm.exception.cure)
                self.assertIn("c1.log", cm.exception.cause)
                self.assertIn("failed", rec.call_args[0][-1])
            # guards the contract: a prompt over BIG_PROMPT goes on stdin, not argv, and an OSError from Popen is a clean provider.failed stop
            ctx.cfg["roles"]["b"] = {"provider": "codex", "models": {"codex": "m"}}
            ctx.cfg["providers"] = {"codex": {"cmd": [sys.executable, "-c", "pass"]}}
            big = "x" * (providers.BIG_PROMPT + 1)
            with mock.patch.object(providers.telemetry, "record"), mock.patch.object(providers, "effort_args", return_value=[]), \
                    mock.patch.object(providers, "compaction_args", return_value=[]), mock.patch.dict(os.environ, {"ADE_PROVIDER": ""}), \
                    mock.patch.object(providers, "argv_for", return_value=[sys.executable, "-c", "pass", big]), \
                    mock.patch.object(providers.subprocess, "Popen", side_effect=OSError(7, "Argument list too long")) as popen:
                with self.assertRaises(Refusal) as cm:
                    providers.call(ctx, "b", big, d, {"id": "c1"})
            self.assertNotIn(big, popen.call_args[0][0])
            self.assertEqual(cm.exception.code, "provider.failed")
            self.assertIn("Argument list too long", cm.exception.cause)

    def test_template_opencode_is_guarded_and_stall_bounded(self):
        # guards the contract that opencode lanes carry a positive stall bound below the timeout
        import tomllib
        from ade.config import TEMPLATE
        spec = tomllib.loads(TEMPLATE.read_text())["providers"]["opencode"]
        self.assertTrue(0 < spec["stall"] < spec["timeout"])
        # guards the read-only reviewer: a role's args reach that engine's argv, and only the reviewer's
        from types import SimpleNamespace
        ctx = SimpleNamespace(cfg=tomllib.loads(TEMPLATE.read_text()))
        argv = lambda role: providers.argv_for(ctx, role, "opencode", "go", ".", None)
        self.assertEqual(argv("reviewer")[-2:], ["--agent", "plan"])
        self.assertNotIn("--agent", argv("builder"))
        # guards the Pi contract: {prompt_file} (inside an argument) is the prompt written to .ade/lanes/<card>.<role>.prompt.md
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            ctx.state = Path(d)
            pi = providers.argv_for(ctx, "builder", "pi", "multi\nline", ".", {"id": "c9"})
            pf = Path(d) / "lanes" / "c9.builder.prompt.md"
            self.assertIn(f"@{pf}", pi)
            self.assertEqual(pf.read_text(), "multi\nline")
            self.assertNotIn("multi\nline", pi)

    def test_effort_flags_per_engine_and_unset(self):
        # guards the contract: a role's effort becomes each engine's own flag, and no effort passes no flag
        from types import SimpleNamespace
        ctx = SimpleNamespace(cfg={"roles": {"r": {"effort": {"claude": "high", "codex": "low", "opencode": "max"}}, "u": {}}})
        self.assertEqual(providers.effort_args(ctx, "u", "codex"), [])
        ctx.cfg["providers"] = {"codex": {"default_effort": "medium"}}  # unset codex effort takes the default; a role's wins
        self.assertEqual(providers.effort_args(ctx, "u", "codex"), ["-c", "model_reasoning_effort=medium"])
        self.assertEqual(providers.effort_args(ctx, "r", "codex"), ["-c", "model_reasoning_effort=low"])
        # guards the profile contract: [profiles] select picks by the first glob that matches a card path, a card's own
        # profile overrides the globs, the profile merges over the role per engine, and a role without it is itself
        ctx.cfg["roles"]["r"].update(models={"claude": "opus", "codex": "m"},
                                     profiles={"docs": {"effort": {"claude": "low"}, "models": {"claude": "haiku"}}})
        ctx.cfg["profiles"] = {"select": {"docs/*": "docs", "*": "other"}}
        docs, own = {"paths": ["src/a.py", "docs/x.md"]}, {"paths": ["docs/x.md"], "profile": "mine"}
        self.assertEqual([providers.profile(ctx, c) for c in (docs, own, {"paths": ["a"]})], ["docs", "mine", "other"])
        self.assertEqual(providers.effort_args(ctx, "r", "claude", docs), ["--effort", "low"])
        self.assertEqual(providers.role_cfg(ctx, "r", docs)["models"], {"claude": "haiku", "codex": "m"})
        # a profile's provider sets the role's engine for its card; an explicit name wins over it
        ctx.cfg["roles"]["r"].update(provider="claude")
        ctx.cfg["roles"]["r"]["profiles"]["docs"]["provider"] = "codex"
        with mock.patch.dict(os.environ, {"ADE_PROVIDER": ""}):
            self.assertEqual([providers.engine(ctx, "r", card=docs), providers.engine(ctx, "r", "x", docs),
                              providers.engine(ctx, "r")], ["codex", "x", "claude"])
        # guards the lane contract: claude lanes disallow the Agent tool unless the seat opts in, and a system_prompt file
        # is appended (never replacing), the role's own key over its profile's, a missing file refusing
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            ctx.root, ctx.cfg["permissions"] = Path(d), {"lane_mode": "x"}
            ctx.cfg["providers"] = {"claude": {"cmd": ["claude", "{prompt}", "--model", "{model}"]}}
            ctx.cfg["roles"]["r"]["profiles"]["docs"]["system_prompt"] = "p.md"
            argv = lambda: providers.argv_for(ctx, "r", "claude", "go", d, docs)
            (Path(d) / "p.md").write_text("hi")
            self.assertEqual(argv()[-4:], ["--append-system-prompt-file", str(Path(d) / "p.md"), "--disallowedTools", "Agent"])
            ctx.cfg["roles"]["r"].update(system_prompt="q.md", subagents=True)
            (Path(d) / "q.md").write_text("hi")
            self.assertEqual(argv()[-2:], ["--append-system-prompt-file", str(Path(d) / "q.md")])
            (Path(d) / "q.md").unlink()
            with self.assertRaises(Exception):
                argv()
            del ctx.cfg["roles"]["r"]["system_prompt"], ctx.cfg["roles"]["r"]["subagents"]
            del ctx.cfg["roles"]["r"]["profiles"]["docs"]["system_prompt"]
        # guards the per-flight override: --model/--effort reach the role's config for this run only, then vanish
        import json
        from argparse import Namespace
        from ade import config
        from ade.verbs import loop
        cfg = {"roles": {"r": {"provider": "codex", "models": {"codex": "m"}}}}
        with mock.patch.dict(os.environ):  # a conduct run's own ADE_FLIGHT must not leak in
            os.environ.pop("ADE_FLIGHT", None)
            with loop.flight(Namespace(model=["r=claude:haiku"], effort=["r=max"])):
                config._flight(cfg, json.loads(os.environ["ADE_FLIGHT"]))
            self.assertEqual(cfg["roles"]["r"]["provider"], "claude")
            self.assertEqual(cfg["roles"]["r"]["models"]["claude"], "haiku")
            self.assertEqual(providers.effort_args(SimpleNamespace(cfg=cfg), "r", "claude"), ["--effort", "max"])
            self.assertNotIn("ADE_FLIGHT", os.environ)


if __name__ == "__main__":
    unittest.main()
