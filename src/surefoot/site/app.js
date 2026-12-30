// Draws one run, live or recorded. A picture of a run depends only on the run and a moment
// in time, so a replay is the same drawing with the clock wound back.

import { onGuideFinished, welcome } from "./guide.js";
import { JOBS, NAMES, at, events, headline, savedAt, seconds, stateOf } from "./run.js";

const NEEDS = {
  requirements: ["plan"],
  repository: ["plan"],
  draft: ["requirements", "repository"],
  review: ["draft"],
  revise: ["review"],
  final_review: ["revise"],
};
const ROW = 76;
const POLL_MS = 600;
const calm = matchMedia("(prefers-reduced-motion: reduce)");

const $ = (id) => document.getElementById(id);
const spanOf = (time) => Math.max(12, time) * 1.04; // Seconds the chart is wide.
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function draw(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text) node.textContent = text;
  return node;
}

// --- drawing ----------------------------------------------------------------------------

let rowKey = "";

function drawRows(run, moment, onKill) {
  const key = run.id + moment.stages.map((s) => s.id);
  if (key !== rowKey) {
    // Rebuilt only when the rows change, so a button never vanishes under someone's finger.
    rowKey = key;
    $("rows").replaceChildren(
      ...moment.stages.toReversed().map(({ id }) => {
        const kill = make("button", { className: "kill", type: "button", textContent: "Kill worker" });
        kill.setAttribute("aria-label", `Kill the ${NAMES[id].toLowerCase()}’s worker`);
        const row = make("div", { className: "row" }, make("b", { textContent: NAMES[id] }));
        row.dataset.stage = id;
        if (JOBS[id]) row.append(make("span", { className: "job-line", textContent: JOBS[id] }));
        row.append(kill, make("span", { className: "state" }));
        return row;
      }),
    );
  }
  for (const stage of moment.stages) {
    const row = document.querySelector(`[data-stage="${stage.id}"]`);
    const canKill = Boolean(onKill) && !run.kill && savedAt(stage) === null && moment.finished === null;
    const ordered = run.kill?.stage === stage.id && !run.kill.landed_at && moment.finished === null;
    const state = ordered ? "Will be killed" : stateOf(stage);
    row.querySelector(".state").textContent = state;
    row.dataset.mood = ordered || state === "Worker is dead" ? "bad" : stage.attempts.length && savedAt(stage) === null ? "busy" : "";
    row.querySelector(".kill").hidden = !canKill;
    row.querySelector(".kill").onclick = canKill ? () => onKill(stage.id) : null;
  }
}

function drawRopes(moment, whole = 0) {
  const svg = $("ropes");
  const width = svg.clientWidth;
  const height = moment.stages.length * ROW;
  svg.setAttribute("viewBox", `0 0 ${width} ${height + 26}`);
  svg.style.height = `${height + 26}px`;

  const span = spanOf(Math.max(whole, moment.finished ?? moment.now));
  const x = (t) => 8 + (t / span) * (width - 24);
  const bottom = Object.fromEntries(moment.stages.map((s, i) => [s.id, height - i * ROW - 8]));
  const top = (id) => bottom[id] - ROW + 16;
  const parts = [];
  const line = (kind, ...points) =>
    parts.push(draw("polyline", { class: `line ${kind}`, points: points.map((p) => p.join()).join(" ") }));

  for (const { id } of moment.stages) {
    parts.push(draw("line", { class: "ledge", x1: 0, x2: width, y1: bottom[id] + 4, y2: bottom[id] + 4 }));
  }
  const step = span > 60 ? 20 : span > 25 ? 10 : 5;
  for (let t = 0; t < span; t += step) {
    parts.push(draw("text", { class: "tick", x: x(t), y: height + 20 }, `${t} s`));
  }

  const bolts = [];
  for (const stage of moment.stages) {
    const { id } = stage;
    const low = bottom[id];
    const reach = low - top(id);
    for (const need of NEEDS[id] ?? []) {
      const from = moment.stages.find((s) => s.id === need);
      const first = stage.attempts[0];
      // The rope waits level with its last bolt until the next agent takes it.
      if (first && from) {
        line(`${need} held`, [x(savedAt(from)), top(need)], [x(first.start), top(need)], [x(first.start), low]);
      }
    }
    stage.attempts.forEach((a, i) => {
      const next = stage.attempts[i + 1];
      const stop = a.died ?? a.end ?? moment.now;
      if (a.outcome === "succeeded") {
        line(id, [x(a.start), low], [x(a.end), top(id)]);
        bolts.push([x(a.end), top(id)]);
        return;
      }
      // How far along unfinished work is cannot be known, so it only ever nears the top.
      const high = low - reach * 0.9 * (1 - Math.exp(-(stop - a.start) / 2.5));
      if (a.died === null && a.end === null) return line(id, [x(a.start), low], [x(stop), high]);

      const until = next?.start ?? moment.finished ?? moment.now;
      line(id, [x(a.start), low], [x(stop), high]);
      line("lost", [x(stop), high], [x(stop), low]);
      line("waiting", [x(stop) + 8, low], [Math.max(x(stop) + 8, x(until)), low]);
      const m = 6;
      parts.push(draw("path", { class: "mark", d: `M${x(stop) - m} ${high - m}l${2 * m} ${2 * m}m0 ${-2 * m}l${-2 * m} ${2 * m}` }));
      if (a.died !== null && width > 420) {
        const noticed = (a.end ?? moment.now) - a.died;
        const text = a.end === null ? `nobody knows yet, ${seconds(noticed)}` : `noticed after ${seconds(noticed)}`;
        const right = x(stop) + 14 + text.length * 7 > width;
        parts.push(draw("text", { class: "said", x: right ? x(stop) - 14 : x(stop) + 14, y: right ? high - 12 : high + 5, "text-anchor": right ? "end" : "start" }, text));
      }
    });
  }
  bolts.forEach(([cx, cy]) => parts.push(draw("circle", { class: "bolt", cx, cy, r: 6 })));
  svg.replaceChildren(...parts);
}

let logged = "";

function show(run, now, { status, onKill, span } = {}) {
  const moment = at(run, now);
  drawRows(run, moment, onKill);
  drawRopes(moment, span);
  if ($("status").textContent !== status) $("status").textContent = status;
  document.querySelector(".wall").classList.toggle("live", Boolean(onKill));
  const list = events(run, moment);
  const text = JSON.stringify(list);
  if (text !== logged) {
    logged = text;
    $("log").replaceChildren(
      ...list.map(([t, words, kind = ""]) =>
        make("li", { className: kind }, make("time", { textContent: seconds(t) }), make("span", { textContent: words })),
      ),
    );
  }
}

/** Let someone drag back through a finished run. */
function offerScrub(run, status) {
  const end = (Date.parse(run.finished_at) - Date.parse(run.created_at)) / 1000;
  const slider = $("scrub");
  slider.max = Math.ceil(end * 10) / 10;
  slider.value = slider.max;
  slider.setAttribute("aria-valuetext", seconds(end));
  // Puts the handle right under the moment it stands for. It is 16 pixels wide.
  slider.style.width = `calc(16px + (100% - 24px) * ${end / spanOf(end)})`;
  $("scrub-box").hidden = false;
  slider.oninput = () => {
    const now = Number(slider.value);
    slider.setAttribute("aria-valuetext", seconds(now));
    shown = () => show(run, now >= end ? Infinity : now, { status: now >= end ? status : "Looking back at this run.", span: end });
    shown();
  };
}

function showBrief(brief) {
  if (!brief) {
    $("brief").replaceChildren(make("p", { className: "note", textContent: "It appears here when the run finishes." }));
    return;
  }
  const claims = (title, items) => [
    make("h3", { textContent: title }),
    make("ul", {}, ...items.map((claim) =>
      make("li", {},
        make("span", { textContent: (claim.kind === "proposal" ? "Proposal: " : "") + claim.text }),
        ...claim.citations.map((c) =>
          make("details", {},
            make("summary", { textContent: `${c.path}, ${c.start === c.end ? `line ${c.start}` : `lines ${c.start} to ${c.end}`}` }),
            make("pre", { textContent: c.lines.join("\n") }))),
      ))),
  ];
  $("brief").replaceChildren(
    ...(brief.draft ? [make("p", { className: "draft", textContent: "Draft. The review found problems that one revision did not fix." })] : []),
    make("p", {}, make("strong", { textContent: `${brief.title}. ` }), brief.summary),
    ...claims("What it must do", brief.requirements),
    ...claims("What it touches", brief.affected_components),
    ...claims("What to test", brief.test_plan),
    ...(brief.open_questions.length
      ? [make("h3", { textContent: "Questions for the team" }), make("ul", {}, ...brief.open_questions.map((q) => make("li", { textContent: q })))]
      : []),
  );
}

// --- playing and following ----------------------------------------------------------------

let recording = null;
let shown = () => {};
let turn = 0; // Goes up whenever something new takes over the wall, so the old loop stops.

const recordedOn = () =>
  new Date(recording.recorded_at).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" });

async function play(speed) {
  if (!recording) return;
  const mine = ++turn;
  const { run, brief } = recording;
  const end = (Date.parse(run.finished_at) - Date.parse(run.created_at)) / 1000;
  const began = performance.now();
  $("scrub-box").hidden = true;
  showBrief(speed === 1 && !calm.matches ? null : brief);
  while (mine === turn) {
    const now = calm.matches ? end : Math.min(end, ((performance.now() - began) / 1000) * speed);
    const done = now >= end;
    shown = () => show(run, now, { status: `Recorded on ${recordedOn()}. ${done ? headline(run) : "Playing."}` });
    shown();
    if (done) break;
    await new Promise(requestAnimationFrame);
  }
  if (mine !== turn) return;
  showBrief(brief);
  offerScrub(run, `Recorded on ${recordedOn()}. ${headline(run)}`);
}

async function ask(path, options) {
  const reply = await fetch(path, options);
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) throw Object.assign(new Error(body.detail ?? "The server did not answer properly."), { status: reply.status });
  return body;
}

async function startLive() {
  $("start").disabled = true;
  $("allowance").textContent = "Starting.";
  const mine = ++turn;
  let run;
  try {
    run = await ask("demo/runs", { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() } });
  } catch (problem) {
    await showAllowance();
    $("allowance").textContent = problem.status ? problem.message : "The server could not be reached. Try again.";
    return;
  }
  const skew = Date.now() - Date.parse(run.created_at);
  showBrief(null);
  $("scrub-box").hidden = true;
  $("allowance").textContent = "Your run is live.";
  document.querySelector(".wall").scrollIntoView({ block: "nearest", behavior: calm.matches ? "auto" : "smooth" });

  const kill = async (stage) => {
    // Shown at once, then confirmed or corrected by the server's answer.
    const before = run;
    run = { ...run, kill: { stage, attempt: 0, landed_at: null } };
    try {
      run = await ask(`demo/runs/${run.id}/kill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ stage }),
      });
      note = "";
    } catch (problem) {
      run = { ...before };
      note = problem.status === 409 ? `Too late, the ${NAMES[stage].toLowerCase()} had just finished. Pick another.` : problem.message;
    }
  };
  let note = "Pick a worker to kill.";

  const status = () => {
    if (run.finished_at) return headline(run);
    if (run.kill?.landed_at) {
      const stage = run.stages.find((s) => s.id === run.kill.stage);
      return stage.attempts.length > run.kill.attempt || stage.attempts[run.kill.attempt - 1]?.ended_at
        ? "Live. The dead worker was noticed, and its part is starting over."
        : "Live. The worker is dead, and nothing has noticed yet.";
    }
    if (run.kill) return `Live. The ${NAMES[run.kill.stage].toLowerCase()}’s worker will die just before it saves its answer.`;
    return `Live. ${note}`;
  };

  (async () => {
    while (mine === turn && !run.finished_at) {
      shown = () => show(run, (Date.now() - Date.parse(run.created_at) - skew) / 1000, { status: status(), onKill: kill });
      shown();
      await (calm.matches ? wait(POLL_MS) : new Promise(requestAnimationFrame));
    }
    if (mine !== turn) return;
    shown = () => show(run, Infinity, { status: status() });
    shown();
    offerScrub(run, status());
  })();

  let misses = 0;
  while (mine === turn && !run.finished_at) {
    await wait(POLL_MS);
    try {
      const fresh = await ask(`demo/runs/${run.id}`);
      if (run.kill && !fresh.kill) continue; // Older than the kill that was just sent.
      run = fresh;
      misses = 0;
    } catch {
      if (++misses === 10) {
        ++turn;
        $("status").textContent = "The connection was lost. The run carries on without this page.";
      }
    }
  }
  if (run.has_brief) showBrief(await ask(`demo/runs/${run.id}/brief`).catch(() => null));
  await showAllowance();
}

async function showAllowance() {
  let words;
  let can = false;
  try {
    const demo = await ask("demo");
    const left = demo.runs_left_for_you;
    can = demo.open && left > 0;
    if (!demo.open) words = "Live runs are switched off right now.";
    else if (!demo.runs_left_today) words = "Today’s live runs are used up. They reset at midnight UTC.";
    else if (!left) words = "You have used your live runs for today.";
    else words = `You have ${left} live ${left === 1 ? "run" : "runs"} left today.`;
  } catch {
    words = "Live runs cannot be reached right now.";
  }
  $("start").disabled = !can;
  $("allowance").textContent = words;
}

async function showJob() {
  const { title, issue, files } = await ask("demo/issue");
  $("job-title").textContent = title;
  // Drop the heading, and join lines that were only wrapped for width.
  $("job-text").textContent = issue.replace(/^#.*\n+/, "").trim().replace(/([^\n])\n(?![\n-])/g, "$1 ").replace(/^- /gm, "• ");
  $("job-files").textContent = files.map((f) => f.path).join(", ");
  $("job").hidden = false;
}

$("start").onclick = startLive;
onGuideFinished(startLive);
$("replay").onclick = () => play(1);
addEventListener("resize", () => shown());

showAllowance();
showJob().catch(() => {}); // The page works without it.
recording = await ask("recording.json").catch(() => null);
if (recording && !turn) {
  $("replay").hidden = false;
  play(4);
} else if (!recording) {
  $("status").textContent = "Start a live run to see it climb.";
  showBrief(null);
}
welcome();
