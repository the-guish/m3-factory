// The screen of the flow full_cycle_code_review: a task's description, the repository, the
// person's branch, and the agents: the implementer, and the reviewers and the consolidator of
// each review. A code agent implements the task on m3/<branch>, CI and two multi reviews run in
// nested loops with their fixes, and a person triages what is left on the screen triage, from
// My Queue.
import type { ConsoleError, ConsoleHost } from "m3-console";
import { claude, el, implementerTable, reviewPanel } from "./agents.ts";

const FLOW = "full_cycle_code_review";
// As multi_review_functions.MOST: the most reviewers of one review.
const MOST = 10;
// As multi_review_full_cycle.py checks them: owner/name, and a branch of words that git takes.
const REPOSITORY = /^[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+$/;
const PART = "[A-Za-z0-9_][A-Za-z0-9_\\-]*(?:\\.[A-Za-z0-9_\\-]+)*";
const BRANCH = new RegExp(`^${PART}(?:/${PART})*$`);

function field(label: string, control: HTMLElement, hint = ""): HTMLLabelElement {
  return el(
    "label",
    { className: "mr-field" },
    el("span", {}, label),
    control,
    ...(hint ? [el("small", { className: "muted" }, hint)] : []),
  );
}

/** Why the branch is refused, or "" when git takes it. */
function branchError(branch: string): string {
  if (!BRANCH.test(branch)) return "A branch of words that git takes, such as feature/health-check.";
  if (branch.split("/").some((part) => part.endsWith(".lock"))) return "No part of a branch ends in .lock.";
  return "";
}

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const task = el("textarea", {
    name: "task",
    required: true,
    placeholder: "What the agent should do, as you would write it in an issue.",
  });
  const repository = el("input", {
    name: "repository",
    required: true,
    placeholder: "example/web",
    pattern: REPOSITORY.source,
  });
  const branch = el("input", {
    name: "branch",
    required: true,
    placeholder: "feature/health-check",
  });
  branch.addEventListener("input", () => branch.setCustomValidity(branchError(branch.value.trim())));
  const implementer = implementerTable(claude("claude-opus-5-5", "high"));
  const quick = reviewPanel(
    "quick",
    "Quick review",
    [claude("claude-sonnet-5-5", "high"), claude("claude-sonnet-5-5", "high"), claude("claude-opus-5-5", "high")],
    claude("claude-opus-5-5", "medium"),
    MOST,
  );
  const deep = reviewPanel(
    "deep",
    "Deep review",
    [claude("claude-opus-5-5", "xhigh"), claude("claude-opus-5-5", "xhigh"), claude("claude-fable-5-2", "xhigh")],
    claude("claude-opus-5-5", "medium"),
    MOST,
  );
  const button = el("button", { className: "btn", type: "submit" }, "Start the full cycle");
  const status = el("p", { className: "mr-status", role: "status" });
  status.dataset.testid = "mr-status";
  const form = el(
    "form",
    { className: "mr-form" },
    el(
      "ol",
      { className: "mr-steps muted" },
      el("li", {}, "The implementer implements the task on its own branch, m3/<branch>, and opens a draft pull request into your branch."),
      el("li", {}, "CI is fixed until it passes, then the quick review runs. A verifier on the implementer's model checks its medium, high and blocker findings. The implementer fixes what every reviewer found, unless the verifier refuted it, and what the verifier confirmed, and the loop goes round."),
      el("li", {}, "The deep review follows, with its own fixes through the quick loop."),
      el("li", {}, "The rest comes to My Queue: you decide Fix, Ignore or Defer on each finding, then Ready or Rework."),
    ),
    field("Task", task, "The agent reads it as it is. The reviewers read it too."),
    field("Repository", repository, "On GitHub, as owner/name. The code worker keeps a clone of it."),
    field("Branch", branch, "Your branch. The flow creates it from main when GitHub has none."),
    el(
      "div",
      { className: "mr-field" },
      el("span", {}, "Implementer"),
      implementer.node,
      el("small", { className: "muted" }, "Implements the task, fixes what the reviews found, and reworks what you mark Fix."),
    ),
    el(
      "div",
      { className: "mr-field" },
      el("span", {}, "Reviews"),
      el("div", { className: "mr-panels" }, quick.node, deep.node),
      el("small", { className: "muted" }, "Each review's reviewers read the pull request in parallel, and its consolidator merges their findings."),
    ),
    el("div", { className: "mr-actions" }, button),
    status,
  );

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    const why = branchError(branch.value.trim());
    if (why) {
      branch.setCustomValidity(why);
      branch.reportValidity();
      return;
    }
    button.disabled = true;
    status.replaceChildren("Starting the run…");
    status.className = "mr-status";
    const agent = implementer.value();
    try {
      const run = await host.startRun(FLOW, {
        task: task.value.trim(),
        branch: branch.value.trim(),
        repository: repository.value.trim(),
        implementer_harness: agent.harness,
        implementer_provider: agent.model_provider,
        implementer_model: agent.model,
        implementer_effort: agent.effort,
        quick_reviewers: JSON.stringify(quick.reviewers()),
        quick_consolidator: JSON.stringify(quick.consolidator()),
        deep_reviewers: JSON.stringify(deep.reviewers()),
        deep_consolidator: JSON.stringify(deep.consolidator()),
      });
      // The run takes long: each triage comes to My Queue, and the run shows in My Runs.
      host.toast(`Full cycle ${run.run_id.slice(0, 8)} started: its triages come to My Queue`);
      location.hash = "#/my-runs";
      return;
    } catch (error) {
      status.replaceChildren((error as ConsoleError).message);
      status.className = "mr-status st-warn";
    }
    button.disabled = false;
  };
  form.addEventListener("submit", submit);
  root.append(form);
  task.focus();
  return () => form.removeEventListener("submit", submit);
}
