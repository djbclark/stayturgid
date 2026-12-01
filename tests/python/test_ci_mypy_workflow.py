"""The mypy CI workflow checks the same paths as pre-commit and `just lint`."""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def _workflow() -> dict:
    return yaml.safe_load((REPO / ".github/workflows/mypy.yml").read_text())


def _workflow_paths() -> list[str]:
    runs = [step.get("run", "") for step in _workflow()["jobs"]["mypy"]["steps"]]
    (command,) = [run.split() for run in runs if "mypy" in run]
    assert command[:2] == ["uvx", "mypy@latest"]
    return command[2:]


def test_paths_match_pre_commit_hook() -> None:
    config = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text())
    (hook,) = [h for repo in config["repos"] for h in repo["hooks"] if h["id"] == "mypy"]
    assert _workflow_paths() == hook["args"]


def test_paths_match_just_lint() -> None:
    text = (REPO / "just/tests.just").read_text()
    (args,) = re.findall(r"^\s*mypy (.+?) \|\| rc=1$", text, re.MULTILINE)
    assert _workflow_paths() == args.split()


def test_workflow_token_is_read_only() -> None:
    workflow = _workflow()
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in workflow["jobs"]["mypy"]
