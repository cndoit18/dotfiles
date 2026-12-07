#!/usr/bin/env python3
"""Capture known agent prompts through an existing phistory checkout."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


DEFAULT_AGENTS = ("claude-code", "codex", "dsh", "kimi-code")
RESULT_PATTERN = re.compile(
    r"^(?P<agent>\S+)\s+(?P<version>\S+)\s+\[(?P<variant>[^\]]+)\]:\s+"
    r"(?P<status>captured|skipped|failed)\s*$"
)


def parse_csv(value: str) -> tuple[str, ...]:
    items = tuple(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))
    if not items:
        raise argparse.ArgumentTypeError("expected at least one comma-separated identifier")
    return items


def resolve_path(project: Path, value: Path | None, default: str) -> Path:
    path = value or Path(default)
    path = path.expanduser()
    if not path.is_absolute():
        path = project / path
    return path.resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run 'uv run phistory capture --latest' and emit JSON snapshot paths. "
            "A real run may install dependencies and agent CLIs; use --dry-run to inspect the command."
        )
    )
    parser.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get("PHISTORY_PROJECT", Path.cwd())),
        help="phistory checkout (default: PHISTORY_PROJECT or the current directory)",
    )
    parser.add_argument(
        "--agents",
        type=parse_csv,
        default=os.environ.get("PHISTORY_AGENTS", ",".join(DEFAULT_AGENTS)),
        help="comma-separated agent ids (default: claude-code,codex,dsh,kimi-code)",
    )
    parser.add_argument(
        "--variants",
        type=parse_csv,
        default=("default",),
        help="comma-separated variant ids (default: default)",
    )
    parser.add_argument("--root", type=Path, help="capture directory, relative to the checkout (default: captures)")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="install/cache directory, relative to the checkout (default: .phistory-cache)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the command without executing uv")
    return parser


def output_path(project: Path, value: str) -> str:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project / path
    return str(path.resolve())


def parse_capture_output(stdout: str, project: Path) -> list[dict[str, object]]:
    snapshots: list[dict[str, object]] = []
    for line in stdout.splitlines():
        match = RESULT_PATTERN.match(line)
        if match:
            snapshots.append(
                {
                    "agent": match.group("agent"),
                    "version": match.group("version"),
                    "variant": match.group("variant"),
                    "capture_status": match.group("status"),
                    "prompt": None,
                    "trace": None,
                }
            )
            continue
        if not snapshots:
            continue
        if line.startswith("  prompt:"):
            snapshots[-1]["prompt"] = output_path(project, line.split(":", 1)[1].strip())
        elif line.startswith("  trace:"):
            snapshots[-1]["trace"] = output_path(project, line.split(":", 1)[1].strip())
    return snapshots


def validate_snapshots(
    snapshots: list[dict[str, object]], agents: tuple[str, ...], variants: tuple[str, ...]
) -> list[str]:
    errors: list[str] = []
    for agent in agents:
        for variant in variants:
            if not any(snapshot["agent"] == agent and snapshot["variant"] == variant for snapshot in snapshots):
                errors.append(f"phistory returned no result for: {agent} [{variant}]")
    for snapshot in snapshots:
        if snapshot["capture_status"] == "failed":
            errors.append(f"{snapshot['agent']} {snapshot['version']} [{snapshot['variant']}]: capture failed")
            continue
        prompt = snapshot.get("prompt")
        if snapshot["capture_status"] in {"captured", "skipped"}:
            if not prompt:
                errors.append(f"{snapshot['agent']} {snapshot['version']}: missing prompt path")
            elif not Path(str(prompt)).is_file():
                errors.append(f"{snapshot['agent']} {snapshot['version']}: prompt does not exist: {prompt}")
    return errors


def emit(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    project = args.project.expanduser().resolve()
    if not (project / "pyproject.toml").is_file() or not (project / "phistory" / "cli.py").is_file():
        parser.error("--project must point to a phistory checkout containing pyproject.toml and phistory/cli.py")

    root = resolve_path(project, args.root, "captures")
    cache_dir = resolve_path(project, args.cache_dir, ".phistory-cache")
    command = [
        "uv",
        "run",
        "phistory",
        "--root",
        str(root),
        "--cache-dir",
        str(cache_dir),
        "capture",
        "--latest",
        "--agents",
        ",".join(args.agents),
        "--variants",
        ",".join(args.variants),
    ]
    payload: dict[str, object] = {
        "status": "dry-run" if args.dry_run else "failed",
        "command": command,
        "project": str(project),
        "agents": list(args.agents),
        "variants": list(args.variants),
        "snapshots": [],
        "exit_code": 0,
    }
    if args.dry_run:
        emit(payload)
        return 0
    if shutil.which("uv") is None:
        parser.error("uv is required but was not found on PATH")

    try:
        completed = subprocess.run(command, cwd=project, capture_output=True, text=True, check=False)
    except OSError as exc:
        parser.error(f"failed to execute uv: {exc}")

    snapshots = parse_capture_output(completed.stdout, project)
    errors = validate_snapshots(snapshots, args.agents, args.variants)
    payload["snapshots"] = snapshots
    payload["exit_code"] = completed.returncode
    payload["status"] = "success" if completed.returncode == 0 and not errors else "failed"
    emit(payload)

    if completed.stderr:
        print(completed.stderr.rstrip(), file=sys.stderr)
    if completed.returncode != 0 or errors:
        if completed.stdout:
            print(completed.stdout.rstrip(), file=sys.stderr)
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return completed.returncode if completed.returncode > 0 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
