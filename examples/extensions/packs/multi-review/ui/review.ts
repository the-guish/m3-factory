// The screen of the flow review_with_report: a pull request's link, the reviewers that review it
// in parallel, each a model at an effort, and the person's instructions for all of them. The
// sub-flow multi_review merges their findings, graded by majority vote, and the run then waits on
// the external queue review-ack until a person acknowledges the report.
import type { ConsoleError, ConsoleHost } from "m3-console";

const FLOW = "review_with_report";
const CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"];
const HERMES_EFFORTS = ["low", "medium", "high"];
// A model's label and its efforts. Hermes runs the Gemini and Nemotron models, through OpenRouter.
const MODELS: Record<string, { label: string; efforts: string[] }> = {
  haiku: { label: "Claude Haiku 5.5", efforts: CLAUDE_EFFORTS },
  sonnet: { label: "Claude Sonnet 5.5", efforts: CLAUDE_EFFORTS },
  opus: { label: "Claude Opus 5.5", efforts: CLAUDE_EFFORTS },
  fable: { label: "Claude Fable 5.2", efforts: CLAUDE_EFFORTS },
  "gemini-neon": { label: "Gemini 4 Neon", efforts: HERMES_EFFORTS },
  "gemini-hydrogen": { label: "Gemini 4 Hydrogen", efforts: HERMES_EFFORTS },
  "gemini-carbon": { label: "Gemini 4 Carbon", efforts: HERMES_EFFORTS },
  "nemotron-ultra": { label: "Nemotron 3 Ultra", efforts: HERMES_EFFORTS },
  "nemotron-super": { label: "Nemotron 3.5 Super VL", efforts: HERMES_EFFORTS },
  "nemotron-lightning": { label: "Nemotron 3.5 Lightning", efforts: HERMES_EFFORTS },
};
const FIRST_ROWS = [
  { model: "haiku", effort: "medium" },
  { model: "sonnet", effort: "medium" },
  { model: "opus", effort: "medium" },
];
const MOST = 10;
const MINUTES = [30, 60, 120];
const PULL_REQUEST = /^https:\/\/github\.com\/[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+\/pull\/[0-9]+\/?$/;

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

function choice(name: string, values: Record<string, string>, value: string): HTMLSelectElement {
  const select = el(
    "select",
    { name },
    ...Object.entries(values).map(([v, label]) => el("option", { value: v }, label)),
  );
  select.value = value;
  return select;
}

function effortsOf(model: string): Record<string, string> {
  return Object.fromEntries(MODELS[model].efforts.map((e) => [e, e]));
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
  const table = el(
    "table",
    { className: "mr-rows" },
    el("thead", {}, el("tr", {}, el("th", {}, "Reviewer"), el("th", {}, "Model"), el("th", {}, "Effort"), el("th"))),
    rows,
  );
  table.dataset.testid = "mr-reviewers";
  const add = el("button", { className: "btn ghost", type: "button" }, "Add a reviewer");

  const renumber = () => {
    [...rows.rows].forEach((row, i) => {
      row.cells[0].textContent = `reviewer-${i + 1}`;
      const model = row.querySelector<HTMLSelectElement>("select[name=model]")!;
      const effort = row.querySelector<HTMLSelectElement>("select[name=effort]")!;
      model.setAttribute("aria-label", `Model of reviewer-${i + 1}`);
      effort.setAttribute("aria-label", `Effort of reviewer-${i + 1}`);
      const remove = row.querySelector<HTMLButtonElement>("button")!;
      remove.setAttribute("aria-label", `Remove reviewer-${i + 1}`);
      remove.disabled = rows.rows.length === 1;
    });
    add.disabled = rows.rows.length >= MOST;
  };
  const addRow = (model: string, effort: string) => {
    const remove = el("button", { className: "btn ghost", type: "button" }, "Remove");
    const modelSelect = choice("model", Object.fromEntries(Object.entries(MODELS).map(([k, m]) => [k, m.label])), model);
    const effortSelect = choice("effort", effortsOf(model), effort);
    // The efforts are the model's own: a change of model keeps the effort when the new model takes
    // it, and falls back to "medium" when it doesn't.
    modelSelect.addEventListener("change", () => {
      const kept = effortSelect.value;
      const values = effortsOf(modelSelect.value);
      effortSelect.replaceChildren(...Object.entries(values).map(([v, label]) => el("option", { value: v }, label)));
      effortSelect.value = kept in values ? kept : "medium";
    });
    const row = el("tr", {}, el("td"), el("td", {}, modelSelect), el("td", {}, effortSelect), el("td", {}, remove));
    remove.addEventListener("click", () => {
      row.remove();
      renumber();
    });
    rows.append(row);
    renumber();
  };
  FIRST_ROWS.forEach((r) => addRow(r.model, r.effort));
  add.addEventListener("click", () => addRow("sonnet", "medium"));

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
    const reviewers = [...rows.rows].map((row) => ({
      model: row.querySelector<HTMLSelectElement>("select[name=model]")!.value,
      effort: row.querySelector<HTMLSelectElement>("select[name=effort]")!.value,
    }));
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
