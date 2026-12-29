from __future__ import annotations

import pytest

from surefoot import cli


@pytest.mark.parametrize("kill", [None, "requirements"])
def test_demo_prints_a_timeline_and_a_brief(
    kill: str | None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = ["surefoot", "demo", *(["--kill", kill] if kill else [])]
    monkeypatch.setattr("sys.argv", arguments)
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "run succeeded" in out
    assert "# Let users export filtered invoices to CSV" in out
    assert ("lease_expired" in out) == (kill is not None)
