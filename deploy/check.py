"""Check a live deployment from the outside, ending with one real run.

    python deploy/check.py API_URL WORKER_URL

Reads the access token from SUREFOOT_TOKEN, in the environment or in .env.
"""

from __future__ import annotations

import sys
import time
import uuid

import httpx

from surefoot.config import required

RUN = {"snapshot_id": "invoice-export"}
PATIENCE_SECONDS = 240


def check(what: str, passed: bool, detail: object = "") -> None:
    print(f"{'ok  ' if passed else 'FAIL'} {what} {detail}".rstrip(), flush=True)
    if not passed:
        sys.exit(1)


def main(api_url: str, worker_url: str) -> None:
    token = {"Authorization": f"Bearer {required('SUREFOOT_TOKEN')}"}
    key = {"Idempotency-Key": f"check-{uuid.uuid4()}"}
    with httpx.Client(base_url=api_url, timeout=60) as api:
        started = time.monotonic()
        check("API answers", api.get("/health").status_code == 200)
        print(f"     first answer took {time.monotonic() - started:.1f}s")

        for name, headers in {
            "no token": {},
            "a wrong token": {"Authorization": "Bearer x"},
        }.items():
            status = api.post("/runs", json=RUN, headers={**key, **headers}).status_code
            check(f"API refuses {name}", status == 401, status)

        for path in ("/health", "/tasks", "/sweep"):
            status = httpx.post(worker_url + path, json={}, timeout=30).status_code
            check(f"worker refuses the internet on {path}", status in (401, 403, 404), status)

        first = api.post("/runs", json=RUN, headers={**token, **key})
        check("run accepted", first.status_code == 202, first.status_code)
        repeat = api.post("/runs", json=RUN, headers={**token, **key})
        same = repeat.status_code == 200 and repeat.json()["id"] == first.json()["id"]
        check("repeated request returns the same run", same)
        address = f"/runs/{first.json()['id']}"
        check("run is hidden without the token", api.get(address).status_code == 401)

        run = first.json()
        submitted = time.monotonic()
        while run["finished_at"] is None and time.monotonic() - submitted < PATIENCE_SECONDS:
            time.sleep(1)
            run = api.get(address, headers=token).json()
        for stage in run["stages"]:
            outcomes = [f"{a['outcome']} {a.get('error') or ''}".strip() for a in stage["attempts"]]
            print(f"     {stage['id']}: {stage['status']} {outcomes}")
        seconds = time.monotonic() - submitted
        check(
            "run finished",
            run["status"] in ("succeeded", "needs_review"),
            f"{run['status']} in {seconds:.0f}s, {run['model_calls']} model calls, {run['usage']}",
        )
        brief = api.get(address + "/artifact", headers=token)
        check("brief can be downloaded", brief.is_success and brief.text.startswith("# "))
        print("     " + brief.text.splitlines()[0])


if __name__ == "__main__":
    main(*(url.rstrip("/") for url in sys.argv[1:3]))
