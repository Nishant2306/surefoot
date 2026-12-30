// Draws one run, live or recorded. A picture of a run depends only on the run and a moment
// in time, so a replay is the same drawing with the clock wound back.

import { JOBS, NAMES, at, events, narrate, pace, savedAt, seconds, stateOf } from "./run.js";

const NEEDS = {
  requirements: ["plan"],
  repository: ["plan"],
  draft: ["requirements", "repository"],
  review: ["draft"],
  revise: ["review"],
  final_review: ["revise"],
};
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
        const kill = make("button", { className: "kill", type: "button", textContent: "Kill" });
        kill.setAttribute("aria-label", `Kill the ${NAMES[id].toLowerCase()}’s worker`);
        const row = make("div", { className: "row" }, make("b", { textContent: NAMES[id] }));
        row.dataset.stage = id;
        row.append(kill, make("span", { className: "state" }));
        return row;
      }),
    );
  }
  for (const stage of moment.stages) {
    const row = document.querySelector(`[data-stage="${stage.id}"]`);
    const canKill = Boolean(onKill) && !run.kill && savedAt(stage) === null && moment.finished === null;
    const ordered = run.kill?.stage === stage.id && !run.kill.landed_at && moment.finished === null;
    // The circles already show what is done, so a quiet row says what its agent is for.
    const state = ordered ? "Will crash" : stateOf(stage);
    const quiet = state === "Waiting" || state === "Done";
    row.querySelector(".state").textContent = quiet ? (JOBS[stage.id] ?? state) : state;
    const mood = ordered || state === "Worker is dead" ? " bad" : stage.attempts.length && savedAt(stage) === null ? " busy" : "";
    row.className = `row${mood}`;
    row.querySelector(".kill").hidden = !canKill;
    row.querySelector(".kill").onclick = canKill ? () => onKill(stage.id) : null;
  }
}

function drawRopes(moment, whole = 0) {
  const svg = $("ropes");
  const width = svg.clientWidth;
  const ROW = document.querySelector(".row").offsetHeight;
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
        line("held", [x(savedAt(from)), top(need)], [x(first.start), top(need)], [x(first.start), low]);
      }
    }
    stage.attempts.forEach((a, i) => {
      const next = stage.attempts[i + 1];
      const stop = a.died ?? a.end ?? moment.now;
      if (a.outcome === "succeeded") {
        line("", [x(a.start), low], [x(a.end), top(id)]);
        bolts.push([x(a.end), top(id)]);
        return;
      }
      // How far along unfinished work is cannot be known, so it only ever nears the top.
      const high = low - reach * 0.9 * (1 - Math.exp(-(stop - a.start) / 2.5));
      if (a.died === null && a.end === null) return line("", [x(a.start), low], [x(stop), high]);

      const until = next?.start ?? moment.finished ?? moment.now;
      line("", [x(a.start), low], [x(stop), high]);
      line("lost", [x(stop), high], [x(stop), low]);
      line("waiting", [x(stop) + 8, low], [Math.max(x(stop) + 8, x(until)), low]);
      const m = 6;
      parts.push(draw("path", { class: "mark", d: `M${x(stop) - m} ${high - m}l${2 * m} ${2 * m}m0 ${-2 * m}l${-2 * m} ${2 * m}` }));
      if (a.died !== null && width > 420) {
        const noticed = (a.end ?? moment.now) - a.died;
        const long = a.end === null ? `killed ${seconds(noticed)} ago` : `killed, noticed ${seconds(noticed)} later`;
        // The next try climbs through this spot, so keep it short when that starts soon.
        const text = next && x(next.start) - x(stop) < long.length * 7 ? "killed" : long;
        const right = x(stop) + 14 + text.length * 7 > width;
        parts.push(draw("text", { class: "said bad", x: right ? x(stop) - 14 : x(stop) + 14, y: right ? high - 12 : high + 5, "text-anchor": right ? "end" : "start" }, text));
      }
    });
  }
  bolts.forEach(([cx, cy]) => parts.push(draw("circle", { class: "bolt", cx, cy, r: 6 })));
  if (bolts.length && width > 420) {
    parts.push(draw("text", { class: "said", x: bolts[0][0] + 12, y: bolts[0][1] + 18 }, "saved"));
  }
  svg.replaceChildren(...parts);
}

let logged = "";

function show(run, now, { status, onKill, span } = {}) {
  const moment = at(run, now);
  drawRows(run, moment, onKill);
  drawRopes(moment, span);
  if ($("status").textContent !== status) $("status").textContent = status;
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

function showBrief(brief, otherwise = "It appears here when the run finishes.") {
  if (!brief) {
    $("brief").replaceChildren(make("p", { className: "note", textContent: otherwise }));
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
    make("details", {},
      make("summary", { textContent: "Read the rest of the brief" }),
      ...claims("What it touches", brief.affected_components),
      ...claims("What to test", brief.test_plan),
      ...(brief.open_questions.length
        ? [make("h3", { textContent: "Questions for the team" }), make("ul", {}, ...brief.open_questions.map((q) => make("li", { textContent: q })))]
        : []),
    ),
  );
}

// --- playing and following ----------------------------------------------------------------

let shown = () => {};
let turn = 0; // Goes up whenever something new takes over the chart, so the old loop stops.

/** Show a finished run with a player under it. */
function present(run, source, { autoplay = false, share = false } = {}) {
  const mine = ++turn;
  const beats = pace(run);
  const end = beats.at(-1).to;
  const [slider, button] = [$("scrub"), $("play")];
  let playing = false;
  let time = end; // Kept here, because the slider rounds what it is given.

  const draw = () => {
    const now = time >= end ? Infinity : time;
    shown = () => show(run, now, { status: narrate(run, at(run, now)), span: end });
    shown();
    slider.value = time;
    slider.setAttribute("aria-valuetext", seconds(time));
    // Changed only when it differs: a click is lost if the text is replaced under the pointer.
    const label = playing ? "Pause" : time >= end ? "Replay" : "Play";
    if (button.textContent !== label) button.textContent = label;
  };
  const play = async () => {
    if (time >= end) time = 0;
    let before = performance.now();
    playing = true;
    draw();
    while (playing) {
      const now = await new Promise(requestAnimationFrame);
      if (!playing || mine !== turn) return;
      const { from, to, wall } = beats.findLast((beat) => beat.from <= time) ?? beats[0];
      time = Math.min(end, time + Math.min(0.5, Math.max(0, now - before) / 1000) * ((to - from) / wall));
      before = now;
      playing = time < end;
      draw();
    }
  };
  const stop = () => {
    playing = false;
    draw();
  };

  $("source").textContent = source;
  $("share").hidden = !share;
  $("share").textContent = "Copy link to this run";
  slider.max = end;
  // Puts the handle right under the moment it stands for. It is 16 pixels wide.
  slider.style.width = `calc(16px + (100% - 24px) * ${end / spanOf(end)})`;
  slider.oninput = () => {
    time = Number(slider.value);
    stop();
  };
  button.onclick = () => (playing ? stop() : play());
  slider.hidden = button.hidden = false;
  draw();
  if (!autoplay || calm.matches) return;
  // Wait until the chart can be seen, so nobody scrolls down to a story that is over.
  const seen = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    seen.disconnect();
    if (mine === turn && !playing && time >= end) play();
  }, { threshold: 0.35 });
  seen.observe(document.querySelector(".route"));
}

let behind = 0; // How far this computer's clock is ahead of the server's, in milliseconds.

async function ask(path, options) {
  const reply = await fetch(path, options);
  behind = Date.now() - Date.parse(reply.headers.get("date")) || 0;
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) throw Object.assign(new Error(body.detail ?? "The server did not answer properly."), { status: reply.status });
  return body;
}

async function startLive() {
  $("start").disabled = true;
  $("allowance").textContent = "Starting.";
  let run;
  try {
    run = await ask("demo/runs", { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() } });
  } catch (problem) {
    await showAllowance();
    $("allowance").textContent = problem.status ? problem.message : "The server could not be reached. Try again.";
    return;
  }
  // The address now leads to this run, so it survives a reload and can be shared.
  history.replaceState(null, "", `?run=${run.id}`);
  $("allowance").textContent = "";
  $("run").scrollIntoView({ block: "nearest", behavior: calm.matches ? "auto" : "smooth" });
  await follow(run, Date.now() - Date.parse(run.created_at));
}

/** Show a run while it happens. `skew` is how far this clock is ahead of the server's. */
async function follow(run, skew) {
  const mine = ++turn;
  $("start").disabled = true;
  showBrief(null);
  $("scrub").hidden = $("play").hidden = $("share").hidden = true;
  $("source").textContent = "Live";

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
    } catch (problem) {
      run = { ...before };
      note = problem.status === 409 ? `Too late, the ${NAMES[stage].toLowerCase()} had just finished. Try another one.` : problem.message;
    }
  };
  let note = "Your run is live. Kill any worker you like.";

  const status = (now) => {
    if (run.finished_at || run.kill?.landed_at) return narrate(run, at(run, now));
    if (run.kill) return `The ${NAMES[run.kill.stage].toLowerCase()}’s worker will crash before saving its answer.`;
    return note;
  };

  (async () => {
    while (mine === turn && !run.finished_at) {
      shown = () => {
        const now = (Date.now() - Date.parse(run.created_at) - skew) / 1000;
        show(run, now, { status: status(now), onKill: kill });
      };
      shown();
      await (calm.matches ? wait(POLL_MS) : new Promise(requestAnimationFrame));
    }
    if (mine === turn) present(run, "Your run", { share: true });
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
  if (run.finished_at) {
    showBrief(run.has_brief ? await ask(`demo/runs/${run.id}/brief`).catch(() => null) : null, "This run ended without a brief.");
  }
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
    else words = left > 2 ? "" : left === 1 ? "You have one live run left today." : `You have ${left} live runs left today.`;
  } catch {
    words = "Live runs cannot be reached right now.";
  }
  $("start").disabled = !can;
  $("allowance").textContent = words;
}

async function showJob() {
  const { issue, files } = await ask("demo/issue");
  // The request is simple Markdown: a heading, a paragraph and a list, wrapped for width.
  const [, text, list] = issue.trim().split(/\n\n+/);
  const points = list.split(/^- /m).slice(1).map((point) => point.replace(/\s+/g, " ").trim());
  $("job").replaceChildren(
    make("p", { textContent: text.replace(/\s+/g, " ") }),
    make("ul", {}, ...points.map((point) => make("li", { textContent: point }))),
    make("p", { className: "note", textContent: `They could also read ${files.length} files from the project.` }),
  );
}

$("start").onclick = startLive;
$("share").onclick = async () => {
  try {
    await navigator.clipboard.writeText(location.href);
    $("share").textContent = "Link copied";
  } catch {
    $("share").textContent = "Copy the address of this page";
  }
};
$("guide-open").onclick = () => {
  $("guide").showModal();
  $("guide-title").focus();
};
$("guide-close").onclick = () => $("guide").close();
$("guide").onclick = (event) => event.target === $("guide") && $("guide").close(); // Beside the sheet.
addEventListener("resize", () => shown());

const dayOf = (time) => new Date(time).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" });

/** Show the run the address asks for. False if there is none. */
async function openShared() {
  const id = new URLSearchParams(location.search).get("run");
  if (!id) return false;
  const mine = turn;
  try {
    const run = await ask(`demo/runs/${encodeURIComponent(id)}`);
    if (mine !== turn) return true; // A new run was started in the meantime.
    if (!run.finished_at) {
      follow(run, behind);
      return true;
    }
    present(run, `Run from ${dayOf(run.created_at)}`, { autoplay: true, share: true });
    const brief = run.has_brief ? await ask(`demo/runs/${run.id}/brief`).catch(() => null) : null;
    if (turn === mine + 1) showBrief(brief, "This run ended without a brief.");
    return true;
  } catch {
    history.replaceState(null, "", location.pathname);
    $("allowance").textContent = "That run could not be found, so here is a recorded one.";
    return false;
  }
}

async function openRecording() {
  const recording = await ask("recording.json").catch(() => null);
  if (turn) return;
  if (recording) {
    showBrief(recording.brief);
    present(recording.run, `Recorded ${dayOf(recording.recorded_at)}`, { autoplay: true });
  } else {
    $("status").textContent = "Start a live run to see it climb.";
    showBrief(null);
  }
}

showJob().catch(() => $("job").replaceChildren(make("p", { className: "note", textContent: "The request could not be loaded." })));
await showAllowance();
if (!(await openShared())) await openRecording();
