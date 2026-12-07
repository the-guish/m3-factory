// The screen of a full_cycle_code_review's task triage: My Queue opens it, at
// #/x/multi-review/triage?task=<id>, in the place of neorc's UI. It shows the pull request, how
// the reviews ended, and one card per finding that is left. A card's line shows the verifier's
// verdict, and opens to the finding's place, its description, the verifier's reason and a note,
// as the screen ack's merged findings open; its three decisions stay under the line. The person decides Fix, Ignore or Defer on each card, then
// presses Rework or Ready, which completes the task with
// {"decision": [...], "notes": [...], "verdict": "rework" | "ready"}.
import type { ConsoleError, ConsoleHost } from "m3-console";

// The verifier's verdict on a finding, and why. A low finding has none.
interface Check {
  verdict: string;
  reason: string;
}

interface Card {
  key: string;
  found: string;
  severity: string;
  title: string;
  description: string;
  where: string;
  check: Check | null;
  // The review that the finding comes from, on a card of an earlier review of the round, keyed
  // E1, E2, ...: its verifier refuted it, and no later review sent it to the fix.
  tier?: string;
}

interface Brief {
  pull_request: string;
  state: string;
  summary: string;
  findings: Card[];
}

// As multi_review_full_cycle.DECISIONS names them.
const DECISIONS: [string, string][] = [
  ["fix", "Fix"],
  ["ignore", "Ignore"],
  ["defer", "Defer"],
];

// As multi_review_full_cycle.CHECKS names them, and a finding the verifier did not check.
const CHECKS: Record<string, string> = {
  confirmed: "Confirmed",
  refuted: "Refuted",
  unsure: "Unsure",
  none: "Not verified",
};

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<HTMLElementTagNameMap[K]> = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

/** One finding's card: its line, with the verifier's verdict, which opens to its place,
 * description, the verifier's reason and a note, and the three decisions under it, always
 * shown. */
interface Drawn {
  node: HTMLElement;
  decision: () => string;
  note: () => string;
  focus: () => void;
}

function card(c: Card, onChange: () => void): Drawn {
  let chosen = "";
  const buttons = DECISIONS.map(([value, label]) => {
    const button = el("button", { className: "mr-choice", type: "button" }, label);
    button.dataset.decision = value;
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", `${label} ${c.key}`);
    button.addEventListener("click", () => {
      chosen = value;
      buttons.forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      node.dataset.decision = value;
      onChange();
    });
    return button;
  });
  const choices = el("div", { className: "mr-choices" }, ...buttons);
  choices.setAttribute("role", "group");
  choices.setAttribute("aria-label", `Decision on ${c.key}`);
  const notes = el("textarea", { name: "notes", placeholder: "Optional: what the agent, or the next reviewers, should know." });
  notes.setAttribute("aria-label", `Notes on ${c.key}`);
  const found = el("span", { className: "mr-found" }, c.found);
  found.title = `Found by ${c.found} reviewers`;
  const verdict = c.check?.verdict ?? "none";
  const checked = el("span", { className: `mr-check mr-check-${verdict}` }, CHECKS[verdict] ?? verdict);
  checked.title = c.check ? "The verifier's verdict" : "The verifier checks no low finding";
  checked.dataset.check = verdict;
  const details = el(
    "details",
    { className: "mr-group" },
    el(
      "summary",
      {},
      el("strong", {}, c.key),
      el("span", { className: `mr-sev mr-sev-${c.severity}` }, c.severity),
      el("span", { className: "mr-title" }, c.title),
      checked,
      found,
    ),
    ...(c.where ? [el("p", {}, el("code", {}, c.where))] : []),
    ...(c.tier ? [el("p", { className: "muted" }, `From an earlier ${c.tier} review of this round.`)] : []),
    el("p", { className: "mr-description" }, c.description),
    ...(c.check ? [el("p", { className: "mr-reason" }, el("strong", {}, `Verifier, ${c.check.verdict}: `), c.check.reason)] : []),
    notes,
  );
  const node = el("section", { className: "mr-card" }, details, choices);
  node.dataset.key = c.key;
  return {
    node,
    decision: () => chosen,
    note: () => notes.value.trim(),
    focus: () => buttons[0].focus(),
  };
}

export async function mount(root: HTMLElement, host: ConsoleHost): Promise<void> {
  const id = host.params.task;
  const status = el("p", { className: "mr-status", role: "status" });
  status.dataset.testid = "triage-status";
  const back = el("a", { className: "btn ghost", href: "#/my-queue" }, "Back to My Queue");
  if (!id) {
    root.append(el("p", { className: "muted" }, "No task: open one from My Queue."), back);
    return;
  }
  let task;
  try {
    task = await host.task(id);
  } catch (error) {
    root.append(el("p", { className: "st-warn" }, (error as ConsoleError).message), back);
    return;
  }
  const brief = task.inputs.brief as Brief;
  const left = el("span", { className: "muted" });
  const cards = brief.findings.map((c) => card(c, () => count()));
  const count = () => {
    const open = cards.filter((c) => !c.decision()).length;
    left.textContent = open ? `${open} of ${cards.length} left to decide` : "";
    if (!open && status.classList.contains("st-warn")) {
      status.replaceChildren();
      status.className = "mr-status";
    }
  };
  count();
  const pull = el("a", { href: brief.pull_request, target: "_blank", rel: "noopener noreferrer" }, brief.pull_request);
  const rework = el("button", { className: "btn ghost", type: "button" }, "Rework");
  const ready = el("button", { className: "btn", type: "button" }, "Ready");
  rework.title = "The agent fixes the findings marked Fix, and the reviews run again.";
  ready.title = "The run ends with its report. Nothing more changes.";
  const verdicts = [rework, ready];
  if (task.status !== "pending") {
    verdicts.forEach((b) => (b.disabled = true));
    status.replaceChildren(`This task is ${task.status}: nothing to decide.`);
  }

  const complete = async (verdict: string) => {
    const undecided = cards.find((c) => !c.decision());
    if (undecided) {
      status.replaceChildren(`Decide on ${undecided.node.dataset.key} first: Fix, Ignore or Defer.`);
      status.className = "mr-status st-warn";
      undecided.focus();
      return;
    }
    verdicts.forEach((b) => (b.disabled = true));
    try {
      await host.completeTask(id, {
        decision: cards.map((c) => c.decision()),
        notes: cards.map((c) => c.note()),
        verdict,
      });
      host.toast(verdict === "ready" ? "Marked ready: the run writes its report" : "Rework: the next round starts");
      location.hash = "#/my-queue";
    } catch (error) {
      status.replaceChildren((error as ConsoleError).message);
      status.className = "mr-status st-warn";
      verdicts.forEach((b) => (b.disabled = false));
    }
  };
  rework.addEventListener("click", () => complete("rework"));
  ready.addEventListener("click", () => complete("ready"));

  const state = el("span", { className: `mr-state mr-state-${brief.state}` }, brief.state);
  root.append(
    el("p", {}, pull, " ", state),
    el("p", {}, brief.summary),
    cards.length
      ? el("div", { className: "mr-findings" }, ...cards.map((c) => c.node))
      : el("p", { className: "muted" }, "No finding is left to decide."),
    el("div", { className: "mr-actions" }, rework, ready, back, left),
    status,
  );
}
