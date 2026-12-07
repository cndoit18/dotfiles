import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(
    os.environ.get(
        "PROMPT_OPTIMIZER_CAPTURE_SCRIPT",
        Path(__file__).resolve().parents[1] / "scripts" / "capture_agent_prompts.py",
    )
)

FAKE_UV_SOURCE = "\n".join(
    [
        "#!/usr/bin/env python3",
        "import json",
        "import os",
        "from pathlib import Path",
        "import sys",
        "",
        "log = os.environ.get('FAKE_UV_LOG')",
        "if log:",
        "    Path(log).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')",
        "mode = os.environ.get('FAKE_UV_MODE', 'success')",
        "if mode in {'failure', 'failed-status'}:",
        "    print('claude-code 2.0.0 [default]: failed')",
        "    if mode == 'failure':",
        "        print('simulated capture failure', file=sys.stderr)",
        "        raise SystemExit(1)",
        "    raise SystemExit(0)",
        "root = Path(sys.argv[sys.argv.index('--root') + 1])",
        "agents = sys.argv[sys.argv.index('--agents') + 1].split(',')",
        "variants = sys.argv[sys.argv.index('--variants') + 1].split(',')",
        "if mode == 'partial-variant':",
        "    variants = variants[:1]",
        "for index, agent in enumerate(agents, start=1):",
        "    version = f'{index}.0.0'",
        "    for variant in variants:",
        "        prompt = root / agent / version / 'variants' / variant / 'prompt.md'",
        "        prompt.parent.mkdir(parents=True, exist_ok=True)",
        "        prompt.write_text(f'# {agent}\\n', encoding='utf-8')",
        "        print(f'{agent} {version} [{variant}]: captured')",
        "        print(f'  prompt: {prompt}')",
        "",
    ]
)


class CaptureAgentPromptsTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.workspace = Path(self.temporary_directory.name)
        self.project = self.workspace / "phistory"
        (self.project / "phistory").mkdir(parents=True)
        (self.project / "pyproject.toml").write_text("[project]\nname = 'phistory'\n", encoding="utf-8")
        (self.project / "phistory" / "cli.py").write_text("", encoding="utf-8")
        self.fake_bin = self.workspace / "bin"
        self.fake_bin.mkdir()
        self.fake_uv = self.fake_bin / "uv"
        self.fake_uv.write_text(FAKE_UV_SOURCE, encoding="utf-8")
        self.fake_uv.chmod(0o755)
        self.fake_log = self.workspace / "uv-args.json"

    def run_script(self, *arguments, mode="success", agents_environment=None):
        environment = os.environ.copy()
        environment["PATH"] = str(self.fake_bin) + os.pathsep + environment.get("PATH", "")
        environment["FAKE_UV_LOG"] = str(self.fake_log)
        environment["FAKE_UV_MODE"] = mode
        if agents_environment is not None:
            environment["PHISTORY_AGENTS"] = agents_environment
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--project", str(self.project), *arguments],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

    def test_capture_invokes_phistory_cli_and_returns_prompt_paths(self):
        completed = self.run_script("--agents", "claude-code,codex,dsh,kimi-code")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["agents"], ["claude-code", "codex", "dsh", "kimi-code"])
        self.assertEqual(len(payload["snapshots"]), 4)
        self.assertTrue(all(Path(item["prompt"]).is_file() for item in payload["snapshots"]))
        self.assertEqual(
            json.loads(self.fake_log.read_text(encoding="utf-8")),
            [
                "run",
                "phistory",
                "--root",
                str((self.project / "captures").resolve()),
                "--cache-dir",
                str((self.project / ".phistory-cache").resolve()),
                "capture",
                "--latest",
                "--agents",
                "claude-code,codex,dsh,kimi-code",
                "--variants",
                "default",
            ],
        )

    def test_dry_run_prints_command_without_executing_uv(self):
        completed = self.run_script("--agents", "claude-code,codex,dsh", "--dry-run")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "dry-run")
        self.assertEqual(payload["command"][:3], ["uv", "run", "phistory"])
        self.assertEqual(payload["snapshots"], [])
        self.assertFalse(self.fake_log.exists())

    def test_cli_failure_is_nonzero_and_preserves_diagnostics(self):
        completed = self.run_script("--agents", "claude-code", mode="failure")

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(json.loads(completed.stdout)["status"], "failed")
        self.assertIn("simulated capture failure", completed.stderr)

    def test_missing_requested_variant_is_failure(self):
        completed = self.run_script("--agents", "dsh", "--variants", "default,extra", mode="partial-variant")

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(json.loads(completed.stdout)["status"], "failed")
        self.assertIn("dsh [extra]", completed.stderr)

    def test_failed_snapshot_is_failure_even_when_cli_exits_zero(self):
        completed = self.run_script("--agents", "claude-code", mode="failed-status")

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(json.loads(completed.stdout)["status"], "failed")
        self.assertIn("claude-code 2.0.0 [default]: capture failed", completed.stderr)

    def test_empty_agents_environment_has_clean_argparse_error(self):
        completed = self.run_script("--dry-run", agents_environment="")

        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        self.assertIn("expected at least one comma-separated identifier", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)


if __name__ == "__main__":
    unittest.main()
