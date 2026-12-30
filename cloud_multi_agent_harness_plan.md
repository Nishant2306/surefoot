# Surefoot: Cloud Multi-Agent Harness

## Decisions (updated 2026-12-29)

| Decision | Choice | Why |
| --- | --- | --- |
| Name | Surefoot, repo `surefoot` | It says what the project proves: a run keeps its footing when a worker dies. |
| Cloud | Google Cloud | Cloud Tasks can push work to containers that scale to zero, and expected demo traffic fits the free tier. |
| Models | Scripted model for tests, Ollama for local development, a hosted model for the public demo | The public link cannot depend on a laptop. Start with Gemini 3.5 Flash-Lite, which has a free tier. Google may use free-tier prompts to improve its products, so send only synthetic data. Claude Haiku 5.5 ($0.10 in, $0.50 out per million tokens) is the low-cost paid fallback. [Gemini pricing](https://aistudio.google.com/docs/pricing) · [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Public demo | Visitors start a real run on a sample issue and can kill a worker to watch recovery | A private CLI gives a resume link nothing to show. |

**Public demo rules.** Visitors choose from sample issues and cannot submit their own text. Enforce a per-visitor limit, a global daily run cap and an off switch in application code, because cloud budget alerts notify and do not stop spending. When the cap is reached, show recorded runs.

**Changes to the original design.**

- One run is one Firestore document holding its stages and its outbox, so every transition is a single atomic write.
- Cloud Scheduler runs at most once a minute, so relying on it alone makes recovery slow. When a stage is claimed, also queue a delayed recovery task for the moment its lease expires. Keep the scheduled sweep as a backstop.
- Cloud Tasks can hold a used task name for up to 24 hours, so a retry always needs a new dispatch generation and an "already exists" reply counts as success. [Task creation](https://docs.cloud.google.com/tasks/docs/reference/rest/v2/projects.locations.queues.tasks/create)
- Published 2026 research finds that single agents often match multi-agent systems at equal thinking-token budgets. The benchmark must hold budgets equal and report the result either way. [arXiv 2604.02460](https://arxiv.org/abs/2604.02460)

**Learned from the first real runs (step 2).**

- Gemini's free tier often returned 503 errors, sometimes twice in a row. Gemini runs now allow five attempts per stage. Consider a second provider as a fallback before the public demo.
- A lease must outlast the longest model call, so a killed worker took 45 seconds to be noticed. Workers now renew a short lease while they work (step 3).
- Each run took four to nine model calls, counting retries and the lost call. The sample issue used about 5,300 input and 2,200 output tokens with the team, and 3,200 and 1,100 with one agent. These are single runs, not a benchmark.

**Changed in step 3.**

- Cloud Storage is gone. Briefs are a few kilobytes, and Firestore can create a document exactly once, so a second storage service added permissions and failure modes for nothing. Revisit if an output could approach Firestore's 1 MiB limit.
- Run updates use check-and-set instead of Firestore transactions. With two writers on the emulator, transactions took a median of 2 seconds because they lock what they read, and healthy workers lost their leases. Check-and-set took 20 ms. Real Firestore does not have this problem (see step 4), so this choice is about testing, not production speed.
- Cloud Tasks has no emulator, so the tests use a small stand-in.

**Learned from the first deployment (step 4).**

- A Gemini team run takes 9 to 10 seconds in the cloud, including two at once.
- The very first run took 69 seconds. Google was still rolling out the permission to call the worker and refused six deliveries. Cloud Tasks kept retrying and the run succeeded.
- Two writers updating one run on real Firestore, 12 writes measured from a laptop: median 141 ms with transactions, 195 ms with check-and-set. Both are far below the 15-second lease.
- Still to confirm in the cloud: recovery from a killed worker. Cloud Run has no command to kill one instance, so this came with the kill button in step 5.

**Changed in step 5.**

- Each worker now runs one stage at a time. Otherwise one kill could take out another visitor's stage in the same process.
- The kill lands at the hardest moment: the stage's work is done and stored, but not recorded. The same atomic write that would record the result decides which one wins.
- Demo runs use a 6-second lease, so visitors see recovery in seconds.
- This project's free tier allows 15 Gemini calls a minute and 500 a day. The demo starts at most 2 runs a minute and 40 a day. A run usually makes 5 or 6 calls and never more than 12, so a full day is usually 200 to 240 calls and at most 480. Google's day starts at midnight Pacific and the demo's at midnight UTC, so one Google day can hold runs from two demo days. In the worst case that passes the quota, and live runs fail until it resets.
- Killed three workers in the cloud, in three runs. All three runs succeeded in 18 to 24 seconds. Each death was noticed after 5 to 7 seconds, and the finished stages kept their results.
- In one of those runs, Gemini also answered "503 unavailable" once. The failed stage was retried and the run still succeeded.
- After a quiet spell, Cloud Run needs 4 to 8 seconds to start a second worker, so the two analysts may not start together. Keeping a second worker ready would avoid this but costs money every month.
- Visitors are told apart by the address Google adds. Invented `X-Forwarded-For` and `Forwarded` headers made no difference.
- The demo has one sample issue. More arrive with the evaluation set in step 6.

**Build steps.**

1. Crash-tolerant engine, sample workflow and tests, all local. *Done.*
2. Ollama and Gemini adapters, plus the single-agent baseline. *Done.*
3. HTTP API, and Firestore and Cloud Tasks adapters tested against the same rules as the in-memory ones. Add lease renewal, so a lost worker is noticed in seconds. *Done.*
4. Deployment to Google Cloud with Terraform. *Done.*
5. Public demo page with the kill-a-worker button. *Done.*
6. Evaluation on about 25 issues, results write-up and demo recording. *The [requests](evals/CASES.md) and the [method](evals/README.md) are ready. No results yet.*

## 1. What to build

Build a cloud service that accepts a job, delegates work to multiple agents, survives worker failures, and returns a traceable result. Call the first workflow **Issue to Engineering Brief**. Give it an issue and a fixed snapshot of relevant files. It produces a cited Markdown brief covering what the issue asks for, which components are affected, what to test, and which questions still need an engineer.

Example input: “Let users export filtered invoices to CSV.” The snapshot includes a synthetic issue, endpoint documentation, a repository tree, selected code excerpts, and existing tests. One specialist extracts requirements and edge cases while another maps the changes to files and tests. A reviewer checks that the brief covers the request and flags claims without evidence. Every factual repository claim points to a source ID and lines. Proposed changes are labeled as proposals.

This workload gives you two things to demonstrate independently. The **workflow** produces a useful brief with a measurable quality bar. The **harness** accepts asynchronous work, runs branches in parallel, checkpoints results, retries a failed branch, and publishes a single result. A demo can show all of that using the same repeatable input. [Anthropic workflow patterns](https://www.anthropic.com/research/building-effective-agents)

**First release.** One owner, one region, one workflow, two specialist branches, one model provider, and a read-only synthetic corpus. The owner uses a CLI or authenticated HTTP calls to submit a run, poll its timeline, cancel it, and retrieve the brief. Visitors use the public demo page under the rules above. Plan for four weeks to reach a deployed release and up to two additional weeks for evaluation, polish, or a GitHub read-only integration.

## 2. Recommended stack

| Layer | Choice | Reason |
| --- | --- | --- |
| API and runtime | Python, FastAPI, Pydantic, Docker | One codebase and container image, deployed as separate API and worker services. Validate each agent output against a role-specific schema. |
| Cloud compute | Google Cloud Run, request-based billing, zero minimum instances, one region | Managed HTTPS and separate API/worker scaling for sporadic demo traffic. [Cloud Run billing](https://docs.cloud.google.com/run/docs/configuring/billing-settings) |
| Dispatch | Cloud Tasks calling an IAM-protected Cloud Run worker | Authenticated HTTP dispatch with configurable delivery retries and concurrency. Use a Cloud Scheduler recovery invocation to sweep stranded work. [Cloud Tasks and Cloud Run](https://docs.cloud.google.com/run/docs/triggering/using-tasks) · [Cloud Scheduler and Cloud Run](https://docs.cloud.google.com/run/docs/triggering/using-scheduler) |
| Durable state | Firestore in Native mode | Store runs, stages, attempts, dispatch intents, and artifact pointers. Transactions cover state changes that must succeed together. [Firestore transactions](https://docs.cloud.google.com/firestore/native/docs/manage-data/transactions) |
| Inputs and results | Snapshots inside the image, briefs in Firestore | Briefs are small, write-once and specific to one attempt. Keep task messages small by passing IDs. |
| Models and tools | One structured-output model behind a small Python interface, plus a fake provider | Run the same workflow in local tests and the cloud. Expose fixture reads through application code with per-role source scope. [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) |
| Secrets and telemetry | Secret Manager, Cloud Logging, trace correlation | Give the worker access to the model key. Log run and stage metadata by default. Add OpenTelemetry spans after the first cloud run works. [Cloud Run secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets) · [OpenTelemetry GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai) |

### Deployment architecture

```mermaid
flowchart TB
    Client["Owner CLI"] -->|"Submit, poll, cancel, download"| API["Cloud Run API"]
    API -->|"Commit run and first dispatch intent"| State["Firestore run and stage state"]
    API -->|"Best-effort immediate dispatch"| Queue["Cloud Tasks"]
    Queue -->|"Authenticated stage request"| Worker["Private Cloud Run worker"]
    Recovery["Cloud Scheduler"] -->|"Authenticated recovery scan"| Worker
    Worker -->|"Claim, checkpoint, record next intents"| State
    Worker -->|"Dispatch ready stages"| Queue
    Worker -->|"Read snapshot and write outputs"| Objects["Firestore: write-once briefs"]
    API -->|"Read published brief"| Objects
    Worker -->|"Invoke model"| Model["Model provider"]
```

The API returns a run ID once Firestore has committed the request. Each ready stage becomes its own Cloud Tasks delivery, so the two specialist branches can run concurrently. The worker handler owns the transition rules. Firestore is the authoritative record for status and resumability. The worker uses Secret Manager and emits logs and spans with the run ID. The API verifies access before fetching a published object.

### Agent workflow

```mermaid
flowchart TB
    Intake["Issue and frozen repository snapshot"] --> Plan["Planner emits typed assignments"]
    Plan --> Requirements["Requirements specialist"]
    Plan --> Repository["Repository specialist"]
    Requirements --> Join["Validate and merge evidence"]
    Repository --> Join
    Join --> Draft["Synthesize brief"]
    Draft --> Review["Review claims and coverage"]
    Review -->|"First review requests revision"| Repair["Revise draft once"]
    Repair --> Review
    Review -->|"Approved and citations resolve"| Publish["Publish Markdown brief"]
    Review -->|"Issues remain after revision"| Hold["Mark needs review"]
```

The planner supplies questions and source spans inside a fixed graph. Application code validates assignments and schedules the two allowlisted roles. Specialists return findings, evidence IDs, and uncertainties. The join de-duplicates results in stable order. Code checks that each citation resolves to the frozen snapshot. The reviewer assesses whether the cited evidence supports the claim. A run that exhausts the single revision can expose a clearly labeled draft for inspection, with `needs_review` as its outcome.

## 3. Minimum runtime contract

| Operation | Expected behavior |
| --- | --- |
| `POST /runs` | Accept a fixture ID and issue text. Return `202` and a run ID. Same owner, idempotency key, and request hash return the existing run. Same key with a different hash returns `409`. |
| `GET /runs/{id}` | Return status, stage and attempt timestamps, sanitized error codes, and usage recorded so far. |
| `POST /runs/{id}/cancel` | Atomically cancel a nonterminal run. The existing outcome wins if the run already finished. |
| `GET /runs/{id}/artifact` | Return only the artifact linked by the authorized run record, with an explicit draft label for `needs_review`. |

A run moves from `queued` to `running` to `succeeded`, `needs_review`, `failed`, `canceled`, or `timed_out`. Store the owner, deadline, snapshot ID, workflow/prompt revisions, and model identifier with each run. A manual rerun gets its own run ID and a link to the original.

| Scenario | Harness behavior |
| --- | --- |
| Database commit succeeds while dispatch fails | Commit the run or stage transition and its dispatch intent together. Dispatch outside the transaction using a stable task name tied to the stage and dispatch generation. A scheduled scan retries pending dispatch and reclaims ready work that stalled. [Transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) · [Cloud Tasks quotas and deduplication](https://docs.cloud.google.com/tasks/docs/quotas) |
| Duplicate task or dead worker | Claim a ready stage transactionally with an attempt token and expiring lease. A duplicate or stale delivery can exit successfully. Recovery advances the generation and requeues expired work inside the retry budget. Committing a result requires the current attempt token and a valid lease. Sibling stages that already succeeded are reused. [Cloud Tasks delivery behavior](https://docs.cloud.google.com/tasks/docs/common-pitfalls) |
| Retryable model error | Retry transient errors such as a 429 or a timeout with backoff, jitter, and a fixed attempt limit. Let the harness own model retries and Cloud Tasks own transport retries. Count total model attempts across the run. Mark invalid credentials and policy violations as permanent stage errors. |
| Cancellation or simultaneous completion | Check run state before claiming work, before starting a provider call, and when committing results. Cancellation and final publication compete on the same run record. A call already dispatched or racing cancellation may still complete and incur a charge. Its result cannot publish after cancellation wins. |
| Artifact written but state commit interrupted | Write to an attempt-specific object key and publish its pointer only in the transaction that confirms the current attempt and run state. Apply a shared retention period to demo outputs and artifact metadata so abandoned objects expire and download availability is predictable. |
| Malicious instructions in a source file | Treat source text as untrusted data. The model can request typed reads from its assigned snapshot only. Application code authorizes every read and caps input size. [OWASP prompt injection prevention](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html) |

Set initial limits of two parallel branches per run, two simultaneous runs for the demo owner, a five-minute run deadline, a 30-second model-call deadline, and twelve model-call attempts per run. Treat these as starting values to tune from the pilot. Use IAM for both services and Cloud Tasks authentication. Grant only the worker access to the model secret. Keep source text, prompts, and credentials out of default logs. [Cloud Run service identities](https://docs.cloud.google.com/run/docs/configuring/services/service-identity) · [Cloud Tasks deadlines](https://docs.cloud.google.com/tasks/docs/reference/rest/v2/projects.locations.queues.tasks)

## 4. Build order

| Phase | Work | Exit check |
| --- | --- | --- |
| Week 1 · Freeze the demo and build locally | Create the synthetic repository snapshot and 5 seed issues. Define a brief template, expected facts, and source IDs. Build a simple single-agent baseline and the fixed multi-agent graph. Start with a fake model, then run one real issue through both paths. | Both paths produce a Markdown brief. The multi-agent run shows two independent specialists and a citation that resolves to an exact source span. |
| Week 2 · Deploy a vertical slice | Containerize the shared code. Provision one GCP project and region, Firestore, Cloud Tasks, and separate Cloud Run API/worker identities. Add submit, status, and artifact retrieval. | A CLI submits a run and disconnects. The cloud worker finishes it and the CLI later fetches the brief and timeline. |
| Week 3 · Make recovery demonstrable | Build transactional dispatch intents, attempt leases, expiration recovery, cancellation, deadlines, and admission limits. Add structured logs and pin versions for each run. | Force a specialist to terminate after the other specialist finishes. Only unfinished work is recovered and one final artifact is published. Duplicate delivery, cancellation, and stale attempt tests pass. |
| Week 4 · Evaluate and ship | Grow the fixture set to around 25 cases. Run the baseline comparison, capture timing and usage, document setup and teardown, and record the demo. | A reviewer can run the fixture, inspect the failure-recovery trace, and reproduce the comparison from the documented configuration. |
| Weeks 5–6 · Buffer and extension | Fix issues found in evaluation. Add a minimal run timeline UI or a read-only GitHub source adapter if the core release is stable. For GitHub, use an allowlisted repository and a commit-pinned snapshot. | The same run contract works with the selected extension. A GitHub adapter uses scoped installation credentials when authentication is needed. [GitHub App installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) |

## 5. Prove it works

- **Hard gates.** Test a repeat submit, mismatched idempotency key, duplicate task delivery, worker termination, 429 recovery, permanent provider error, invalid planner output, stale lease, cancelled run, unauthorized artifact access, and an instruction embedded in fixture text that asks for a disallowed action. Use the fake provider for timing and failure injection. Require zero duplicate final pointers and zero successful unauthorized reads in the test suite.
- **Output quality.** Use issues with missing evidence, conflicting evidence, ambiguous requirements, and obvious cases. Score requirement coverage, citation support, and whether the brief marks genuinely unknown items. Programmatically check citation IDs and line ranges. Use a small human rubric to judge whether the evidence supports each important claim.
- **Benchmark.** Use the same model, fixture snapshot, and overall token and cost limits for the single-agent and parallel workflows. For 25 cases, one run per workflow is 50 executions. Three repetitions give 150 total if the pilot budget permits. Measure pass rates, median and p95 elapsed time, queue delay, retry counts, and cost per successful brief. Include sample size and usage gaps. Add a serial-specialist comparison if you want to isolate the latency effect of parallel execution.
- **Demo.** Show submit → overlapping specialist spans → cited brief. Then replay the same fixture with a deliberate worker failure and show checkpoint reuse. Display the timeline and both workflows’ quality and cost results, even if the single-agent baseline wins. [Agent evaluation guidance](https://developers.openai.com/api/docs/guides/agent-evals)

## 6. Hosting and cost

**Start on GCP.** For an intermittent demo, Cloud Run with zero minimum instances and Firestore avoids a dedicated worker VM or database instance. At the published Iowa request-based rates, 100 runs with 180 aggregate billed Cloud Run instance-seconds per run, at 1 vCPU and 0.5 GiB, would be about **$0.45 for CPU and memory before free-tier credits**. That is 18,000 vCPU-seconds, a tenth of the 180,000 free each month. This is an illustrative compute calculation. Actual request counts, billed time, available credits, Firestore operations, queue and scheduler activity, image storage, logs, network transfer, and provider calls determine the bill. Measure the first ten live runs before committing to the larger evaluation. [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Firestore pricing](https://cloud.google.com/firestore/pricing) · [Cloud Tasks pricing](https://cloud.google.com/tasks/pricing)

For model spend, record input and output tokens and price each request against the selected provider rates. Reserve each parallel branch’s maximum estimated allowance before it starts. Reconcile reservations against reported usage and retain a conservative charge for ambiguous requests until resolved. Configure a low project budget alert and an app-level limit on model calls, tokens, and active runs. Cloud Billing alerts send notifications. [OpenAI API pricing](https://developers.openai.com/api/docs/pricing) · [Google Cloud budget alerts](https://docs.cloud.google.com/billing/docs/how-to/budgets)

| Option | When it makes sense |
| --- | --- |
| Jetstream2 | Consider it if your existing allocation covers this project and its demo access pattern. Jetstream2 requires a valid allocation, and ACCESS has separate eligibility rules for applicants and proposed work. Graduate-student-led Explore/Discover requests require advisor involvement. Check your ACCESS projects or ask IU before relying on it. An approved allocation can offset VM compute, with deployment, patching, uptime, and model spend still to account for. [Jetstream2 allocations](https://docs.jetstream-cloud.org/alloc/overview/) · [ACCESS eligibility](https://allocations.access-ci.org/allocations-policy) |
| AWS | A good fit if you already have AWS credits or want managed orchestration with Step Functions Standard and Lambda or ECS/Fargate. Model the cost of task startup, state transitions, and any always-on infrastructure you select. [Step Functions workflow types](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html) · [Fargate pricing](https://aws.amazon.com/fargate/pricing/) |
| Azure | A good fit with Azure credits or an Azure-first workflow. Container Apps Consumption can scale down when idle, and event-driven jobs can consume queue triggers. [Container Apps jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs) · [Container Apps billing](https://learn.microsoft.com/en-us/azure/container-apps/billing) |

### When the design should change

| You need | Revisit |
| --- | --- |
| Longer batch stages | Use Cloud Run Jobs and consider Cloud Workflows to supervise them. Cloud Tasks HTTP deliveries have a 30-minute maximum deadline. [Cloud Run jobs](https://docs.cloud.google.com/run/docs/create-jobs) · [Workflows Cloud Run integration](https://docs.cloud.google.com/workflows/docs/calling-run-functions) |
| Long-running approvals, richer recovery, or multiple workflow types | Evaluate Temporal for workflow history, replay, timers, and messages. Put model and tool calls in Activities. Assign the durable engine ownership of workflow progression if you adopt it. [Temporal durable execution](https://docs.temporal.io/durable-execution) · [Temporal Activities](https://docs.temporal.io/activities) |
| Richer behavior inside an agent | Use the OpenAI Agents SDK for model-driven delegation or tool loops, LangGraph for persistent internal graph state and interrupts, or Google ADK for a Gemini-oriented graph and evaluation workflow. Keep the boundary clear between agent state and outer run state. [Agents SDK orchestration](https://openai.github.io/openai-agents-python/multi_agent/) · [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) · [ADK evaluation](https://adk.dev/evaluate/) |

**Start with one fixture.** Define the invoice-export issue, give each source span a stable ID, and write down what a good brief should contain. That single case can drive the baseline, the first cloud run, and the failure-recovery demo.
