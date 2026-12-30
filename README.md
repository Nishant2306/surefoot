# Surefoot

A crash-tolerant harness for running multi-agent workflows in the cloud.

Agents fail in ordinary ways: a worker dies halfway through, a queue delivers the same
task twice, a provider returns a 429. Surefoot keeps the run going. It checkpoints each
agent's work, retries only what was lost, and publishes exactly one result.

The sample workflow turns a software issue into an engineering brief. A planner assigns
two specialists that work in parallel, a writer merges their findings, and a reviewer
checks them. Every factual claim cites real lines in the repository snapshot.

**[Try the live demo](https://surefoot-api-7h7tvcgcnq-uc.a.run.app):** start a run on Google Cloud, kill one of its
workers, and watch another one take over.

> **Status:** the API, workers and demo page run on Google Cloud. An [evaluation](evals/README.md) on 25 test requests is built and not run yet. See the [plan](cloud_multi_agent_harness_plan.md).

## Try it

Needs Python 3.11 or later. The default model is scripted, so there is no API key and no cost.

```
pip install -e ".[cloud,dev]"
surefoot demo
surefoot demo --kill requirements
```

The second demo loses the worker during the requirements stage. The other specialist's
finished work is reused, and only the lost stage runs again:

```
stage         try    start     end  outcome
plan          1      0.00s   0.39s  succeeded
requirements  1      0.39s   2.40s  lease_expired
repository    1      0.39s   0.78s  succeeded
requirements  2      2.40s   2.79s  succeeded
draft         1      2.90s   3.30s  succeeded
review        1      3.41s   3.82s  succeeded
```

### With a real model

```
surefoot demo --model gemini
surefoot demo --model ollama:gemma3:4b
```

Gemini needs a key from [Google AI Studio](https://aistudio.google.com). Copy
`.env.example` to `.env` and paste it there. The free tier works, but Google may use
free-tier prompts to improve its products. Ollama runs on your own machine: start it and
pull the model first.

### With a single agent

```
surefoot demo --workflow solo
```

`team` (the default) uses a planner and two parallel specialists. In `solo`, one agent
reads every source and writes the brief alone. Both face the same review and run on the
same engine, so comparing them shows what delegation adds.

### As a web API

```
surefoot serve
```

This runs the demo page, the API and a worker in one process, and prints an access token. Open
<http://127.0.0.1:8000> for the page, or `/docs` for the API.

| Request | What it does |
| --- | --- |
| `POST /runs` | Start a run. Needs an `Idempotency-Key` header, so a retry never starts a second run. |
| `GET /runs/{id}` | Status, every stage and attempt, and token usage |
| `POST /runs/{id}/cancel` | Stop a run. A run that already finished keeps its outcome. |
| `GET /runs/{id}/artifact` | The finished brief, as Markdown |

In the cloud, the API and the worker are separate services. The worker is private, and only
the worker gets the model key.

### On Google Cloud

[`deploy/`](deploy/README.md) has the Terraform files and a step-by-step guide.

### The public demo

Visitors start a run on a sample issue, watch it, and kill the worker behind any agent. The
worker's process really exits, after its work is done and before the result is recorded. One
atomic write decides whether the kill or the result wins.

"How it works" opens a short guide for anyone new to it. A finished run can be replayed or
scrubbed through moment by moment, and has its own link to share. Runs are kept, so the link
keeps working when live runs are off.

Each visitor gets 5 runs a day and everyone shares 40, with at most 2 new runs a minute. The page then offers a recorded run.
Visitors cannot send their own text. The owner can switch live runs off at any time:

```
curl -X PUT URL/demo -H "Authorization: Bearer TOKEN" -H "Content-Type: application/json" -d '{"open": false}'
```

## How it stays upright

| Problem | What Surefoot does |
| --- | --- |
| A worker dies | A worker keeps renewing a short lease. When it stops, a check that was queued in advance gives the stage to a new worker. |
| Two workers update a run at once | A write only succeeds if the run has not changed since it was read. The loser reads again and retries. |
| A dead worker comes back late | A result needs the current lease token, so the late one is rejected. |
| A task is delivered twice | Only one delivery can claim a stage. The other exits without doing work. |
| The provider is overloaded | Retries back off, and wait longer if the provider asks. Bad keys and used-up daily quotas fail at once. |
| The queue is down | The task to send is saved with the state change and sent again later. |
| A model call is lost in a crash | Calls are counted before they are made, so the budget still holds. |
| Text in a source file gives orders | Source text is marked untrusted, and code checks every citation. |

The rules live in [`transitions.py`](src/surefoot/transitions.py) as pure functions with no
I/O. [`engine.py`](src/surefoot/engine.py) connects them to a queue, a store and a model
through the interfaces in [`ports.py`](src/surefoot/ports.py). In memory for local runs, and
Firestore and Cloud Tasks in the cloud.

## Tests

```
pytest --cov
ruff check .
mypy
```

The tests kill a worker at every stage and at four different moments. They also use
[Hypothesis](https://hypothesis.readthedocs.io) to search random orderings of crashes,
duplicates, delays and cancellations for one that breaks a guarantee.

The in-memory and Firestore stores must pass the same tests. Another test starts the API, two
workers and Firestore as separate processes, kills a worker during a model call, and checks
that only its stage runs again. These need the Firestore emulator:

```
docker run -d --rm --name surefoot-firestore -p 127.0.0.1:8787:8787 gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators gcloud emulators firestore start --host-port=0.0.0.0:8787
```

Set `FIRESTORE_EMULATOR_HOST=127.0.0.1:8787` before running `pytest`. Without it, they are skipped.

## License

[MIT](LICENSE)
