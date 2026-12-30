"""Deployment files name things that live in the code. Terraform cannot notice a mismatch."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

import surefoot.web
from surefoot.adapters import firestore
from surefoot.state import Limits
from surefoot.transitions import new_run

ROOT = Path(__file__).parent.parent
MAIN = ROOT / "deploy" / "main.tf"

pytestmark = pytest.mark.skipif(not MAIN.exists(), reason="not running from the repository")


def test_large_unsearched_fields_are_the_ones_the_store_writes() -> None:
    block = re.search(r'"unsearched" \{\s+for_each\s+= \{(.+?)\}', MAIN.read_text("utf-8"))
    assert block
    exempt = dict(re.findall(r'(\w+) = "(\w+)"', block[1]))
    run = new_run(
        run_id="r",
        owner="a",
        snapshot_id="s",
        issue="i",
        model="m",
        limits=Limits(),
        now=datetime.now(UTC),
    )
    fields = firestore._fields(run)
    assert set(exempt) == {firestore.RUNS, firestore.ARTIFACTS}
    assert exempt[firestore.RUNS] == max(fields, key=lambda name: len(str(fields[name])))


def test_every_deployed_setting_and_entry_point_exists_in_the_code() -> None:
    terraform = MAIN.read_text("utf-8")
    config = (ROOT / "src/surefoot/config.py").read_text("utf-8") + (
        ROOT / "src/surefoot/web.py"
    ).read_text("utf-8")
    for name in set(re.findall(r"SUREFOOT_[A-Z_]+|GEMINI_API_KEY|GOOGLE_CLOUD_PROJECT", terraform)):
        assert f'"{name}"' in config, name
    entry_points = re.findall(r"surefoot\.web:(\w+)", terraform)
    assert sorted(entry_points) == ["api", "worker"]
    assert all(callable(getattr(surefoot.web, name)) for name in entry_points)
