"""Test: every workflow hands its jobs a read-only token.

CodeQL raised `actions/missing-workflow-permissions` on all seven jobs in
`lint.yml`, `web-syntax-check.yml` and `docs-cli-check.yml`. None of them
declared `permissions`, so each job got the repository's default
`GITHUB_TOKEN` scopes, which can include write access. All any of them does is
check the code out and run checks on it, so each workflow now asks for
`contents: read` at the top. A job that one day needs more can say so under its
own key; the default stays read-only.

The workflows are read as text, as in `test_web_gui_workflow.py`: this file runs
in the `no-chrome` job, which has no PyYAML.
"""
from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))

BLOCK = re.compile(r"^permissions:[ \t]*$", re.MULTILINE)
ENTRY = re.compile(r"^  (?P<scope>[A-Za-z0-9_-]+):[ \t]*(?P<level>[A-Za-z-]+)")


def test_the_workflows_are_found():
    names = {path.name for path in WORKFLOWS}
    assert {"lint.yml", "web-syntax-check.yml", "docs-cli-check.yml"} <= names


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_workflow_defaults_to_a_read_only_token(path):
    text = path.read_text(encoding="utf-8")
    head = BLOCK.search(text)
    assert head, f"{path.name} declares no top-level permissions block"

    scopes: dict[str, str] = {}
    for line in text[head.end():].lstrip("\n").splitlines():
        entry = ENTRY.match(line)
        if not entry:
            break
        scopes[entry.group("scope")] = entry.group("level")

    assert scopes.get("contents") == "read", (
        f"{path.name}: its jobs check the code out, so contents is read; got {scopes}"
    )
    writable = sorted(scope for scope, level in scopes.items() if level == "write")
    assert not writable, f"{path.name} grants write by default: {writable}"
