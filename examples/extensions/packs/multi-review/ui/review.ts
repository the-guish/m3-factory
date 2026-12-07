// The screen of the flow review_with_report: a pull request's link, the reviewers that review it
// in parallel, each a harness, one of its models and one of its efforts, and the person's
// instructions for all of them. The sub-flow multi_review merges their findings, graded by
// majority vote, and the run then waits on the external queue review-ack until a person
// acknowledges the report.
import type { ConsoleError, ConsoleHost } from "m3-console";
import { type Agent, type AgentChoice, agentChoice, claude, el } from "./agents.ts";

const FLOW = "review_with_report";
const FIRST_ROWS = [
  claude("claude-haiku-5-5", "medium"),
  claude("claude-sonnet-5-5", "medium"),
  claude("claude-opus-5-5", "medium"),
];
const MOST = 10;
const MINUTES = [30, 60, 120];
const PULL_REQUEST = /^https:\/\/github\.com\/[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+\/pull\/[0-9]+\/?$/;

function field(label: string, control: HTMLElement, hint = ""): HTMLLabelElement {
  return el(
    "label",
    { className: "mr-field" },
    el("span", {}, label),
    control,
    ...(hint ? [el("small", { className: "muted" }, hint)] : []),
  );
}

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const link = el("input", {
    name: "pull_request",
    type: "url",
    required: true,
    placeholder: "https://github.com/example/web/pull/7",
    pattern: PULL_REQUEST.source,
  });
  const rows = el("tbody");
  const choices = new Map<HTMLTableRowElement, AgentChoice>();
  const table = el(
    "table",
    { className: "mr-rows" },
    el(
      "thead",
      {},
      el("tr", {}, el("th", {}, "Reviewer"), el("th", {}, "Harness"), el("th", {}, "Model"), el("th", {}, "Effort"), el("th")),
    ),
    rows,
  );
  table.dataset.testid = "mr-reviewers";
  const add = el("button", { className: "btn ghost", type: "button" }, "Add a reviewer");

  const renumber = () => {
    [...rows.rows].forEach((row, i) => {
      const who = `reviewer-${i + 1}`;
      row.cells[0].textContent = who;
      choices.get(row)!.name(who);
      const remove = row.querySelector<HTMLButtonElement>("button")!;
      remove.setAttribute("aria-label", `Remove ${who}`);
      remove.disabled = rows.rows.length === 1;
    });
    add.disabled = rows.rows.length >= MOST;
  };
  const addRow = (agent: Agent) => {
    const choice = agentChoice(agent, () => {});
    const remove = el("button", { className: "btn ghost", type: "button" }, "Remove");
    const row = el("tr", {}, el("td"), ...choice.cells.map((c) => el("td", {}, c)), el("td", {}, remove));
    choices.set(row, choice);
    remove.addEventListener("click", () => {
      choices.delete(row);
      row.remove();
      renumber();
    });
    rows.append(row);
    renumber();
  };
  FIRST_ROWS.forEach(addRow);
  add.addEventListener("click", () => addRow(claude("claude-sonnet-5-5", "medium")));

  const instructions = el("textarea", {
    name: "instructions",
    placeholder: "Optional: what every reviewer should look at, or leave out.",
  });
  const minutes = el(
    "select",
    { name: "minutes" },
    ...MINUTES.map((m) => el("option", { value: String(m) }, `${m} minutes`)),
  );
  minutes.value = "60";
  const button = el("button", { className: "btn", type: "submit" }, "Review the pull request");
  const status = el("p", { className: "mr-status", role: "status" });
  status.dataset.testid = "mr-status";
  const form = el(
    "form",
    { className: "mr-form" },
    el(
      "ol",
      { className: "mr-steps muted" },
      el("li", {}, "Each reviewer reads the pull request on its own, and lists its findings: blocker, high, medium or low."),
      el("li", {}, "Claude Opus then merges the findings into groups, links each group to the reviewers' findings, and grades it by their majority vote."),
      el("li", {}, "The report then waits in neorc's queue review-ack until a person acknowledges it. The agents run nothing of the pull request's."),
    ),
    field("Pull request", link, "A pull request of a repository that the code worker keeps."),
    el("div", { className: "mr-field" }, el("span", {}, "Reviewers"), table, el("div", { className: "mr-actions" }, add)),
    field("Instructions", instructions, "Given to every reviewer. Empty by default."),
    field("Time limit", minutes, "The run ends then, every review included."),
    el("div", { className: "mr-actions" }, button),
    status,
  );

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    button.disabled = true;
    const reviewers = [...rows.rows].map((row) => choices.get(row)!.value());
    const deadline = new Date(Date.now() + Number(minutes.value) * 60_000);
    status.replaceChildren("Starting the run…");
    status.className = "mr-status";
    try {
      const run = await host.startRun(FLOW, {
        pull_request: link.value.trim(),
        reviewers: JSON.stringify(reviewers),
        instructions: instructions.value.trim(),
        deadline: host.datetime(deadline),
      });
      // The report waits in My Queue once the reviewers end: the person goes there now.
      host.toast(`Review ${run.run_id.slice(0, 8)} started, with ${reviewers.length} reviewers: its report comes to My Queue`);
      location.hash = "#/my-queue";
      return;
    } catch (error) {
      status.replaceChildren((error as ConsoleError).message);
      status.className = "mr-status st-warn";
    }
    button.disabled = false;
  };
  form.addEventListener("submit", submit);
  root.append(form);
  link.focus();
  return () => form.removeEventListener("submit", submit);
}
