from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from surefoot import cli, config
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


def test_token_command_prints_an_entry_the_api_accepts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["surefoot", "token", "alice"])
    assert cli.main() == 0
    token, entry = (line.split(": ")[1] for line in capsys.readouterr().out.splitlines())
    assert config.parse_tokens(entry) == {hashlib.sha256(token.encode()).hexdigest(): "alice"}


@pytest.mark.parametrize("text", ["alice", "alice:short", ":" + "0" * 64])
def test_malformed_token_settings_are_refused(text: str) -> None:
    with pytest.raises(config.ConfigError):
        config.parse_tokens(text)


def test_settings_prefer_the_environment_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text('# note\nOTHER=x\nSF_KEY = "from-file"\n', "utf-8")
    assert config.setting("SF_KEY", env) == "from-file"
    assert config.setting("SF_MISSING", env) == ""
    assert config.setting("SF_KEY", tmp_path / "missing") == ""
    monkeypatch.setenv("SF_KEY", "from-environment")
    assert config.setting("SF_KEY", env) == "from-environment"


def test_model_names_select_an_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.AsyncClient()
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert isinstance(config.make_model("gemini", client)[0], GeminiModel)
    model = config.make_model("ollama:gemma3:1b", client)[0]
    assert isinstance(model, OllamaModel)
    assert model.name == "ollama:gemma3:1b"
    with pytest.raises(config.ConfigError, match="Unknown model"):
        config.make_model("nope", client)


def test_missing_key_is_explained(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(config.ConfigError, match="GEMINI_API_KEY"):
        config.make_model("gemini", httpx.AsyncClient())
    # The public API records the model's name, and must work without ever having the key.
    model, _, _ = config.make_model("gemini", httpx.AsyncClient(), name_only=True)
    assert model.name == "gemini:gemini-3.5-flash-lite"
    monkeypatch.setattr("sys.argv", ["surefoot", "demo", "--model", "gemini"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
