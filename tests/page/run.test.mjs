// The page's reading of a run. Run with: node --test tests/page/
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { JOBS, NAMES, at, events, headline, narrate, pace, stateOf } from "../../src/surefoot/site/run.js";

const recording = JSON.parse(readFileSync(new URL("../../src/surefoot/site/recording.json", import.meta.url)));
const { run } = recording;
const since = (time) => (Date.parse(time) - Date.parse(run.created_at)) / 1000;
const end = since(run.finished_at);
const died = since(run.kill.landed_at);
const killed = run.stages.find((s) => s.id === run.kill.stage);
const words = (now) => events(run, at(run, now)).map((e) => e[1]).join("\n");
const seen = (now) => at(run, now).stages.find((s) => s.id === killed.id);

test("the recording is a real run that lost a worker and succeeded", () => {
  assert.equal(run.status, "succeeded");
  assert.match(run.model, /^gemini:/);
  assert.equal(killed.attempts.length, 2);
  assert.ok(recording.brief.requirements.length > 0);
});

test("nothing is shown before it happened", () => {
  for (let now = 0; now <= end; now += 0.05) {
    const moment = at(run, now);
    for (const stage of moment.stages) {
      for (const a of stage.attempts) {
        for (const time of [a.start, a.end, a.died]) assert.ok(time === null || time <= now);
        assert.equal(a.outcome === null, a.end === null);
      }
    }
    assert.ok(events(run, moment).every(([time]) => time <= now));
  }
});

test("a dead worker is dead first and noticed later", () => {
  assert.equal(stateOf(seen(died - 0.01)), "Working");
  assert.equal(stateOf(seen(died + 0.01)), "Worker is dead");
  assert.ok(!words(died + 0.01).includes("has not renewed"));
  assert.ok(words(end).includes("has not renewed"));
  assert.equal(stateOf(seen(end)), "Done by a new worker");
});

test("a retry after a model failure does not claim a new worker", () => {
  const stages = run.stages.map((s) =>
    s.id !== killed.id
      ? s
      : { ...s, attempts: s.attempts.map((a, i) => (i ? a : { ...a, outcome: "error", error: "model_transient" })) },
  );
  const failed = { ...run, kill: null, stages };
  const moment = at(failed, Infinity);
  assert.equal(stateOf(moment.stages.find((s) => s.id === killed.id)), "Done after a retry");
  const text = events(failed, moment).map((e) => e[1]).join("\n");
  assert.ok(text.includes("tries again.") && !text.includes("new worker"));
});

test("events are in order and end with the outcome", () => {
  const list = events(run, at(run, Infinity));
  assert.deepEqual(list.map((e) => e[0]), list.map((e) => e[0]).toSorted((a, b) => a - b));
  assert.equal(list.at(-1)[1], headline(run));
  assert.match(headline(run), /despite losing a worker\. Only its part ran again\./);
});

test("a second pass is hidden until the reviewer asks for one", () => {
  const ids = at(run, end).stages.map((s) => s.id);
  assert.deepEqual(ids, ["plan", "requirements", "repository", "draft", "review"]);
});

test("every ending has its own words", () => {
  const ended = (changes) => headline({ ...run, kill: null, ...changes });
  assert.match(ended({}), /^Finished in [\d.]+ s\.$/);
  assert.match(ended({ status: "needs_review" }), /draft/);
  assert.match(ended({ status: "failed", error: "model_transient" }), /model was unavailable/);
  assert.match(ended({ status: "timed_out" }), /time limit/);
  assert.match(ended({ status: "canceled", error: null }), /cancelled/);
  assert.ok(run.stages.every((s) => NAMES[s.id]));
});

test("every agent in a normal run has a line saying what it does", () => {
  assert.deepEqual(Object.keys(JOBS), at(run, end).stages.map((s) => s.id));
});

test("the script only uses things the page has", () => {
  const site = (name) => readFileSync(new URL(`../../src/surefoot/site/${name}`, import.meta.url), "utf8");
  const html = site("index.html");
  const ids = [...html.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
  assert.equal(new Set(ids).size, ids.length, "an id is used twice");
  const used = [
    ...[...site("app.js").matchAll(/\$\("([^"]+)"\)/g)].map((m) => m[1]),
  ];
  assert.ok(used.length > 20);
  assert.deepEqual(used.filter((id) => !ids.includes(id)), []);
});

test("the story of a killed run is told in order", () => {
  const story = pace(run).map((beat) => beat.words);
  const told = ["planner splits", "Two analysts", "nobody has noticed", "new worker starts over", "done again", "writer merges", "reviewer looks"];
  const places = told.map((words) => story.findIndex((sentence) => sentence.includes(words)));
  assert.ok(places.every((place, i) => place > (places[i - 1] ?? -1)), JSON.stringify(story));
  assert.equal(narrate(run, at(run, Infinity)), headline(run));
});

test("a replay covers the whole run and leaves time to read every sentence", () => {
  const beats = pace(run);
  assert.equal(beats[0].from, 0);
  assert.equal(beats.at(-1).to, end);
  beats.slice(1).forEach((beat, i) => assert.equal(beat.from, beats[i].to));
  assert.ok(beats.every((beat) => beat.wall >= 2 && beat.to > beat.from));
  assert.ok(beats.reduce((total, beat) => total + beat.wall, 0) < 30);
});

test("a sentence never needs more room than the page keeps for it", () => {
  // The page keeps one line of about 72 letters. A longer one would push the chart down.
  for (const stage of run.stages.filter((s) => s.attempts.length)) {
    const kill = { stage: stage.id, attempt: 1, landed_at: stage.attempts[0].ended_at };
    for (const { words: sentence } of pace({ ...run, kill })) assert.ok(sentence.length <= 72, sentence);
  }
  assert.ok(headline(run).length <= 72);
});
