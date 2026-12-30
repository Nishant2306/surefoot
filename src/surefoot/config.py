"""Builds an engine from settings, for the command line and for the deployed services."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from .adapters import gemini, ollama
from .adapters.fake_model import FakeModel, invoice_export_script
from .adapters.memory import SystemClock
from .demo import Demo, DemoLimits
from .engine import Engine
from .ports import ModelClient
from .snapshot import load_snapshot
from .state import Limits

FIXTURE = "invoice-export"

# Per provider: limits for the run, and how long to wait for one model call.
MODEL_SETTINGS = {
    "fake": (Limits(lease_seconds=2, run_deadline_seconds=30, redispatch_after_seconds=2), 10),
    "gemini": (Limits(max_stage_attempts=5, backoff_base_seconds=2), 40),
    "ollama": (Limits(lease_seconds=30, run_deadline_seconds=2400), 300),
}


class ConfigError(Exception):
    """A setting is missing or wrong. The message is safe to print."""


def setting(name: str, env_file: Path = Path(".env")) -> str:
    """Read a setting from the environment, or from a local .env file."""
    if value := os.environ.get(name):
        return value
    if env_file.is_file():
        for line in env_file.read_text("utf-8-sig").splitlines():
            key, found, value = line.partition("=")
            if found and key.strip() == name:
                return value.strip().strip("\"'")
    return ""


def required(name: str) -> str:
    value = setting(name)
    if not value:
        raise ConfigError(f"Set {name} in the environment or in .env")
    return value


def make_model(
    spec: str, client: httpx.AsyncClient, *, name_only: bool = False
) -> tuple[ModelClient, Limits, float]:
    """Build a model from `provider` or `provider:model`, with limits that suit it.

    With `name_only`, no key is read. The result can be recorded on a run but not called.
    """
    provider, _, model = spec.partition(":")
    if provider not in MODEL_SETTINGS:
        raise ConfigError(f"Unknown model {spec!r}. Use fake, gemini or ollama[:model]")
    limits, timeout = MODEL_SETTINGS[provider]
    chosen: ModelClient
    if provider == "gemini":
        key = "" if name_only else required("GEMINI_API_KEY")
        chosen = gemini.GeminiModel(client, key, model or gemini.DEFAULT_MODEL)
    elif provider == "ollama":
        chosen = ollama.OllamaModel(client, model or ollama.DEFAULT_MODEL)
    else:
        # For the scripted model, the second part is how many seconds each call takes.
        script = invoice_export_script(load_snapshot(FIXTURE))
        chosen = FakeModel(script, latency=float(model or 0.4))
    return chosen, limits, timeout


def parse_tokens(text: str) -> dict[str, str]:
    """Parse `owner:sha256,owner:sha256` into a map from token hash to owner."""
    tokens = {}
    for entry in filter(None, (part.strip() for part in text.split(","))):
        owner, _, digest = entry.partition(":")
        if not owner or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ConfigError("SUREFOOT_API_TOKENS must look like owner:sha256,owner:sha256")
        tokens[digest] = owner
    return tokens


def _end_process() -> None:
    """Die as a crash would: no cleanup, no reply, and nothing told to anyone."""
    logging.shutdown()  # Only so that the reason is in the logs.
    os._exit(1)


def cloud_demo(engine: Engine) -> Demo:
    from .adapters.firestore import FirestoreDemo, FirestoreStore

    assert isinstance(engine.store, FirestoreStore)
    limits = setting("SUREFOOT_DEMO")
    return Demo(
        engine,
        FirestoreDemo(engine.store.client),
        FIXTURE,
        DemoLimits.model_validate_json(limits) if limits else DemoLimits(),
    )


@asynccontextmanager
async def cloud_engine(*, runs_stages: bool) -> AsyncIterator[Engine]:
    """An engine backed by Firestore and Cloud Tasks. Only a worker runs stages."""
    # Imported here so that local runs do not need the cloud libraries.
    from google.cloud import firestore

    from .adapters.cloud_tasks import ENDPOINT, CloudTasksQueue, default_credentials
    from .adapters.firestore import FirestoreArtifacts, FirestoreStore

    endpoint = setting("SUREFOOT_TASKS_ENDPOINT") or ENDPOINT

    async def no_token() -> str:
        return "local"

    async with httpx.AsyncClient(timeout=None) as client:  # The engine enforces timeouts.
        model, limits, model_timeout = make_model(
            required("SUREFOOT_MODEL"), client, name_only=not runs_stages
        )
        if overrides := setting("SUREFOOT_LIMITS"):
            limits = Limits.model_validate_json(overrides)
        database = firestore.AsyncClient(project=required("GOOGLE_CLOUD_PROJECT"))
        try:
            yield Engine(
                store=FirestoreStore(database),
                queue=CloudTasksQueue(
                    client,
                    # Real credentials must never be sent to a stand-in queue.
                    default_credentials() if endpoint == ENDPOINT else no_token,
                    queue=required("SUREFOOT_QUEUE"),
                    worker_url=required("SUREFOOT_WORKER_URL"),
                    service_account=required("SUREFOOT_TASK_ACCOUNT"),
                    endpoint=endpoint,
                ),
                artifacts=FirestoreArtifacts(database),
                model=model,
                clock=SystemClock(),
                limits=limits,
                model_timeout_seconds=model_timeout,
                die=_end_process,
            )
        finally:
            database.close()
