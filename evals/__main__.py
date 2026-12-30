"""`python -m evals run`, then `grade`, `check` and `report`."""

from __future__ import annotations

import argparse
import asyncio
import io
import logging
import sys
from pathlib import Path

import httpx

from surefoot.config import MODEL_SETTINGS, ConfigError, make_model
from surefoot.demo import LEASE_SECONDS
from surefoot.ports import ModelClient
from surefoot.state import Limits

from .cases import FOLDER, load_cases
from .check import check
from .grade import grade_all
from .records import RESULTS
from .report import describe_cases, load_results, write_report
from .run import Meter, StopEarly, plan_jobs, run_all
from .scripted import ScriptedModel

GEMINI_PER_MINUTE = 15


def _model(spec: str, client: httpx.AsyncClient) -> tuple[ModelClient, Limits, float]:
    if spec == "fake":
        return ScriptedModel(), *MODEL_SETTINGS["fake"]
    model, limits, timeout = make_model(spec, client)
    # The public demo's lease, so a lost worker costs the same time here as there.
    lease = min(limits.lease_seconds, LEASE_SECONDS) if spec.startswith("gemini") else None
    return model, limits.model_copy(update={"lease_seconds": lease} if lease else {}), timeout


async def _with_model(args: argparse.Namespace, folder: Path) -> None:
    cases = load_cases()
    async with httpx.AsyncClient(timeout=None) as client:
        model, limits, timeout = _model(args.model, client)
        per_minute = GEMINI_PER_MINUTE if args.model.startswith("gemini") else 1_000_000
        meter = Meter(model, per_minute=per_minute, most=args.max_calls)
        try:
            if args.command == "run":
                chosen = list(cases)[: args.cases]
                jobs = plan_jobs(chosen, min(args.kills, len(chosen)))
                await run_all(jobs, cases, folder / "runs", meter, limits, timeout)
            else:
                await grade_all(folder / "runs", folder / "grades", cases, meter)
        finally:
            print(f"{meter.calls} model calls made.")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals")
    parser.add_argument("command", choices=["cases", "run", "grade", "check", "report"])
    parser.add_argument("--model", default="fake", help="fake (default), gemini or ollama[:model]")
    parser.add_argument("--results", default="", help="folder in evals/results, if not the model's")
    parser.add_argument("--cases", type=int, default=None, help="only the first N requests")
    parser.add_argument("--kills", type=int, default=10, help="runs with a worker killed")
    parser.add_argument("--max-calls", type=int, default=400, help="stop before passing this many")
    parser.add_argument("--briefs", type=int, default=8, help="how many briefs a person checks")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR, format="%(message)s")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    folder = RESULTS / (args.results or args.model.replace(":", "-"))
    try:
        if args.command == "cases":
            text = describe_cases(load_cases())
            (FOLDER.parent / "CASES.md").write_text(text, "utf-8", newline="\n")
        elif args.command == "check":
            check(folder / "runs", folder / "human", load_cases(), args.briefs)
        elif args.command == "report":
            text = write_report(load_results(folder, load_cases()))
            (folder / "REPORT.md").write_text(text, "utf-8", newline="\n")
            print(text)
        else:
            asyncio.run(_with_model(args, folder))
    except (ConfigError, StopEarly) as problem:
        print(f"Stopped: {problem}. Run the same command again to go on.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
