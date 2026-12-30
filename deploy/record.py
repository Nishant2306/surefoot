"""Record one real run in which a worker is killed, for the page to replay.

python deploy/record.py URL [STAGE]
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import httpx

SITE = Path(__file__).parent.parent / "src" / "surefoot" / "site"


def main(url: str, stage: str = "repository") -> None:
    with httpx.Client(base_url=url, timeout=60) as api:
        started = api.post("/demo/runs", headers={"Idempotency-Key": str(uuid.uuid4())})
        started.raise_for_status()
        run = started.json()
        api.post(f"/demo/runs/{run['id']}/kill", json={"stage": stage}).raise_for_status()
        while run["finished_at"] is None:
            time.sleep(1)
            run = api.get(f"/demo/runs/{run['id']}").json()
        for s in run["stages"]:
            print(f"{s['id']:13}", [a["outcome"] for a in s["attempts"]])
        print(run["status"], run["model"])
        if run["status"] != "succeeded" or not run["kill"]["landed_at"]:
            sys.exit("Not a good example, so nothing was saved. Try again.")
        brief = api.get(f"/demo/runs/{run['id']}/brief").json()
    recording = {"recorded_at": run["finished_at"], "run": run, "brief": brief}
    path = SITE / "recording.json"
    path.write_text(json.dumps(recording, indent=1), encoding="utf-8", newline="\n")
    print(f"saved {path.name}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
