// The screen of the flow full_cycle_code_review: a task's description, the repository and the
// person's branch. A code agent implements the task on m3/<branch>, CI and two multi reviews run
// in nested loops with their fixes, and a person triages what is left on the screen triage, from
// My Queue.
import type { ConsoleError, ConsoleHost } from "m3-console";

const FLOW = "full_cycle_code_review";
// As multi_review_full_cycle.py checks them: owner/name, and a branch of words that git takes.
const REPOSITORY = /^[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+$/;
const PART = "[A-Za-z0-9_][A-Za-z0-9_\\-]*(?:\\.[A-Za-z0-9_\\-]+)*";
const BRANCH = new RegExp(`^${PART}(?:/${PART})*$`);

/** An element with these children, as the console's page allows: no inline HTML, no style. */
function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<HTMLElementTagNameMap[K]> = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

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
  const button = el("button", { className: "btn", type: "submit" }, "Start the full cycle");
  const status = el("p", { className: "mr-status", role: "status" });
  status.dataset.testid = "mr-status";
  const form = el(
    "form",
    { className: "mr-form" },
    el(
      "ol",
      { className: "mr-steps muted" },
      el("li", {}, "A code agent implements the task on its own branch, m3/<branch>, and opens a draft pull request into your branch."),
      el("li", {}, "CI is fixed until it passes, then a quick review runs: 2 Sonnet and 1 Opus. The agent fixes what every reviewer found, and the loop goes round."),
      el("li", {}, "A deep review follows: 2 Opus and 1 Fable, with its own fixes through the quick loop."),
      el("li", {}, "The rest comes to My Queue: you decide Fix, Ignore or Defer on each finding, then Ready or Rework."),
    ),
    field("Task", task, "The agent reads it as it is. The reviewers read it too."),
    field("Repository", repository, "On GitHub, as owner/name. The code worker keeps a clone of it."),
    field("Branch", branch, "Your branch. The flow creates it from main when GitHub has none."),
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
    try {
      const run = await host.startRun(FLOW, {
        task: task.value.trim(),
        branch: branch.value.trim(),
        repository: repository.value.trim(),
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
