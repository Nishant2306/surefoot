// What a run looked like at a given moment, in data and in words. No page code in here.

export const NAMES = {
  plan: "Planner",
  requirements: "Requirements analyst",
  repository: "Code analyst",
  draft: "Writer",
  review: "Reviewer",
  revise: "Writer, second pass",
  final_review: "Reviewer, second pass",
};
export const JOBS = {
  plan: "Splits up the work",
  requirements: "Finds what is being asked",
  repository: "Finds the code it affects",
  draft: "Combines it into one brief",
  review: "Checks the brief for gaps",
};
const PROBLEMS = {
  model_transient: "the model was unavailable",
  model_permanent: "the model refused the request",
  invalid_output: "the answer did not pass the checks",
  budget_exhausted: "the run used up its model calls",
  worker_lost: "too many workers were lost",
  internal: "something went wrong inside the worker",
};

export const seconds = (s) => `${s.toFixed(1)} s`;

/** The run as it stood `now` seconds after it was created. */
export function at(run, now) {
  const start = Date.parse(run.created_at);
  const since = (time) => (time ? (Date.parse(time) - start) / 1000 : null);
  const past = (time) => (since(time) !== null && since(time) <= now ? since(time) : null);
  const stages = run.stages
    .map((stage) => ({
      id: stage.id,
      attempts: stage.attempts
        .filter((a) => since(a.started_at) <= now)
        .map((a, i) => {
          const end = past(a.ended_at);
          const killed = run.kill?.stage === stage.id && run.kill.attempt === i + 1;
          return {
            start: since(a.started_at),
            end,
            outcome: end === null ? null : a.outcome,
            error: end === null ? null : a.error,
            died: killed ? past(run.kill.landed_at) : null,
          };
        }),
    }))
    // The second pass only exists if the reviewer asked for one.
    .filter((stage) => stage.attempts.length || !["revise", "final_review"].includes(stage.id));
  return { stages, finished: past(run.finished_at), now };
}

export const last = (stage) => stage.attempts.at(-1);
export const savedAt = (stage) => (last(stage)?.outcome === "succeeded" ? last(stage).end : null);

export function stateOf(stage) {
  const attempt = last(stage);
  // Only a lost worker proves that another one took over. A failed call can be retried by the same one.
  const replaced = stage.attempts.at(-2)?.outcome === "lease_expired";
  if (!attempt) return "Waiting";
  if (attempt.outcome === "succeeded") {
    return replaced ? "Done by a new worker" : stage.attempts.length > 1 ? "Done after a retry" : "Done";
  }
  if (attempt.died !== null && attempt.end === null) return "Worker is dead";
  if (attempt.end !== null) return "Trying again";
  return replaced ? "New worker is on it" : stage.attempts.length > 1 ? "Trying again" : "Working";
}

export function events(run, moment) {
  const found = [[0, "The run starts."]];
  for (const stage of moment.stages) {
    const name = NAMES[stage.id];
    stage.attempts.forEach((a, i) => {
      const replaced = stage.attempts[i - 1]?.outcome === "lease_expired";
      found.push([a.start, replaced ? `A new worker starts over as ${name.toLowerCase()}.` : i ? `${name} tries again.` : `${name} starts.`]);
      if (a.died !== null) {
        found.push([a.died, `The ${name.toLowerCase()}’s worker is killed. Its answer is lost.`, "bad"]);
      }
      if (a.outcome === "succeeded") found.push([a.end, `${name} is done. The result is saved.`]);
      if (a.outcome === "lease_expired") {
        found.push([a.end, `The worker has not renewed its ${run.lease_seconds}-second claim. The work goes back in the queue.`]);
      }
      if (a.outcome === "error") {
        found.push([a.end, `${name} fails: ${PROBLEMS[a.error] ?? "unknown problem"}.`, "bad"]);
      }
    });
  }
  if (moment.finished !== null) found.push([moment.finished, headline(run)]);
  return found.sort((a, b) => a[0] - b[0]);
}

export function headline(run) {
  const retries = run.stages.filter((s) => s.attempts.length > 1);
  const total = seconds((Date.parse(run.finished_at) - Date.parse(run.created_at)) / 1000);
  if (["succeeded", "needs_review"].includes(run.status)) {
    const draft = run.status === "needs_review" ? " The reviewer still had objections, so the brief is a draft." : "";
    if (run.kill?.landed_at) {
      return `Finished in ${total} despite losing a worker. ` +
        (retries.length === 1 ? "Only its part ran again." : "Other parts were retried too.") + draft;
    }
    return `Finished in ${total}.${draft}`;
  }
  if (run.status === "timed_out") return "Stopped. The run passed its time limit.";
  return `Stopped after ${total}: ${PROBLEMS[run.error] ?? "it was cancelled"}.`;
}
