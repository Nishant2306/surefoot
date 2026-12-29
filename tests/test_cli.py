from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from surefoot import cli
from surefoot.adapters.gemini import GeminiModel
from surefoot.adapters.ollama import OllamaModel


@pytest.mark.parametrize(
    "options", [[], ["--kill", "requirements"], ["--workflow", "solo"]], ids=" ".join
)
def test_demo_prints_a_timeline_and_a_brief(
    options: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["surefoot", "demo", *options])
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "run succeeded" in out
    assert "# Let users export filtered invoices to CSV" in out
    assert ("lease_expired" in out) == ("--kill" in options)
    assert ("requirements" in out) == ("solo" not in options)


def test_settings_prefer_the_environment_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text('# note\nOTHER=x\nSF_KEY = "from-file"\n', "utf-8")
    assert cli.setting("SF_KEY", env) == "from-file"
    assert cli.setting("SF_MISSING", env) == ""
    assert cli.setting("SF_KEY", tmp_path / "missing") == ""
    monkeypatch.setenv("SF_KEY", "from-environment")
    assert cli.setting("SF_KEY", env) == "from-environment"


def test_model_names_select_an_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.AsyncClient()
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert isinstance(cli.make_model("gemini", client), GeminiModel)
    model = cli.make_model("ollama:gemma3:1b", client)
    assert isinstance(model, OllamaModel)
    assert model.name == "ollama:gemma3:1b"
    with pytest.raises(SystemExit, match="Unknown model"):
        cli.make_model("nope", client)


def test_missing_key_is_explained(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        cli.make_model("gemini", httpx.AsyncClient())
