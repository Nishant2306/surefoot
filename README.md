# Surefoot

A crash-tolerant harness for running multi-agent workflows in the cloud.

Agents fail in ordinary ways: a worker dies halfway through, a queue delivers the same
task twice, a provider returns a 429. Surefoot keeps the run going. It checkpoints each
agent's work, retries only what was lost, and publishes exactly one result.

The sample workflow turns a software issue into an engineering brief. A planner assigns
two specialists that work in parallel, a writer merges their findings, and a reviewer
checks them. Every factual claim cites real lines in the repository snapshot.

> **Status:** the engine runs locally with a scripted model. Real models, the cloud
> deployment and a public demo are next. See the [plan](cloud_multi_agent_harness_plan.md).

## Try it

Needs Python 3.11 or later. It uses a scripted model, so there is no API key and no cost.

```
pip install -e ".[dev]"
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

## How it stays upright

| Problem | What Surefoot does |
| --- | --- |
| A worker dies | Each claim is a lease that expires. Recovery gives the stage to a new worker. |
| A dead worker comes back late | A result needs the current lease token, so the late one is rejected. |
| A task is delivered twice | Only one delivery can claim a stage. The other exits without doing work. |
| The queue is down | The task to send is saved with the state change and sent again later. |
| A model call is lost in a crash | Calls are counted before they are made, so the budget still holds. |
| Text in a source file gives orders | Source text is marked untrusted, and code checks every citation. |

The rules live in [`transitions.py`](src/surefoot/transitions.py) as pure functions with no
I/O. [`engine.py`](src/surefoot/engine.py) connects them to a queue, a store and a model
through the interfaces in [`ports.py`](src/surefoot/ports.py).

## Tests

```
pytest --cov
ruff check .
mypy
```

The tests kill a worker at every stage and at four different moments. They also use
[Hypothesis](https://hypothesis.readthedocs.io) to search random orderings of crashes,
duplicates, delays and cancellations for one that breaks a guarantee.

## License

[MIT](LICENSE)
