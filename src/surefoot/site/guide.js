// The guide: a few steps, each lighting up the part of the page it explains.

const $ = (id) => document.getElementById(id);
const SEEN = "surefoot-guide-seen";
const GAP = 16;

const box = $("guide");
const card = $("card");
const steps = [...card.querySelectorAll("section")];
let step = 0;
let finish = () => {};

// Without room beside things, the card sits at the bottom and its subject at the top.
const narrow = () => document.documentElement.clientWidth < 1180;

const legend = $("legend").cloneNode(true);
legend.removeAttribute("id");
$("guide-legend").append(legend);

const clamp = (value, low, high) => Math.max(low, Math.min(value, Math.max(low, high)));

function place() {
  const { target, side } = steps[step].dataset;
  const lit = target && document.querySelector(target).getBoundingClientRect();
  const { width, height } = card.getBoundingClientRect();
  const [w, h] = [document.documentElement.clientWidth, innerHeight];
  $("spot").className = lit ? "" : "none";
  let left = (w - width) / 2;
  let top = (h - height) / 2;
  if (lit) {
    const pad = 8;
    Object.assign($("spot").style, {
      left: `${lit.left - pad}px`, top: `${lit.top - pad}px`,
      width: `${lit.width + 2 * pad}px`, height: `${lit.height + 2 * pad}px`,
    });
    if (narrow()) top = h;
    else if (side === "below") [left, top] = [lit.left, lit.bottom + pad + GAP];
    else {
      left = side === "right" ? lit.right + pad + GAP : lit.left - pad - GAP - width;
      top = lit.top - pad;
    }
  }
  card.style.left = `${clamp(left, GAP, w - width - GAP)}px`;
  card.style.top = `${clamp(top, GAP, h - height - GAP)}px`;
}

function go(to) {
  step = to;
  steps.forEach((section, i) => (section.hidden = i !== step));
  const { title, target, side } = steps[step].dataset;
  card.classList.toggle("slim", side === "left" && !narrow());
  const last = step === steps.length - 1;
  $("guide-title").textContent = title;
  $("guide-step").textContent = `${step + 1} of ${steps.length}`;
  $("guide-back").hidden = step === 0;
  $("guide-next").textContent = !last ? "Next" : $("start").disabled ? "Done" : "Start a live run";
  if (target) aim(document.querySelector(target));
  place();
  card.scrollTop = 0;
  $("guide-title").focus({ preventScroll: true });
}

function aim(target) {
  target.scrollIntoView({ block: narrow() ? "start" : "center", behavior: "instant" });
  if (narrow()) scrollBy({ top: -GAP, behavior: "instant" });
}

export function openGuide() {
  if (!box.open) box.showModal();
  go(0);
}

/** Open the guide by itself, but only on someone's first visit. */
export function welcome() {
  try {
    if (localStorage.getItem(SEEN)) return;
  } catch {
    return; // Without storage it would open on every visit.
  }
  openGuide();
}

export function onGuideFinished(act) {
  finish = act;
}

$("guide-open").onclick = openGuide;
$("guide-close").onclick = () => box.close();
$("guide-back").onclick = () => go(step - 1);
$("guide-next").onclick = () => {
  if (step < steps.length - 1) return go(step + 1);
  const start = !$("start").disabled;
  box.close();
  if (start) finish();
};
box.addEventListener("click", (event) => {
  if (event.target === box) box.close(); // A click beside the card.
});
box.addEventListener("close", () => {
  try {
    localStorage.setItem(SEEN, "yes");
  } catch {
    // Nothing to do: the guide just stays available from the button.
  }
});
new ResizeObserver(() => {
  if (!box.open) return;
  const { target } = steps[step].dataset;
  if (target) aim(document.querySelector(target)); // Something above it changed height.
  place();
}).observe(document.querySelector("main"));
for (const change of ["resize", "scroll"]) addEventListener(change, () => box.open && place(), { passive: true });
