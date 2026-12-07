// What the screen cycle chooses its agents with: a harness, one of its models and one of its
// efforts, as multi_review_functions.AGENTS lists them, and the panel of a review, which folds
// its reviewers and its consolidator under one line.

/** An agent, as the flow full_cycle_code_review takes it. An empty effort is the harness's
 * default. */
export interface Agent {
  harness: string;
  model_provider: string;
  model: string;
  effort: string;
}

interface Harness {
  id: string;
  label: string;
  efforts: string[];
  models: { provider: string; model: string; label: string }[];
}

const CLAUDE = "nvidia.fabric.claude";

// As multi_review_functions.AGENTS, with the labels of examples/extensions/catalog.toml.
const HARNESSES: Harness[] = [
  {
    id: CLAUDE,
    label: "Claude Code",
    efforts: ["low", "medium", "high", "xhigh", "max"],
    models: [
      { provider: "anthropic", model: "claude-opus-5-5", label: "Claude Opus 5.5" },
      { provider: "anthropic", model: "claude-sonnet-5-5", label: "Claude Sonnet 5.5" },
      { provider: "anthropic", model: "claude-haiku-5-5", label: "Claude Haiku 5.5" },
      { provider: "anthropic", model: "claude-fable-5-2", label: "Claude Fable 5.2" },
    ],
  },
  {
    id: "nvidia.fabric.codex",
    label: "Codex",
    efforts: ["low", "medium", "high"],
    models: [
      { provider: "openrouter", model: "openai/gpt-6.2-sol", label: "GPT-6.2 Sol" },
      { provider: "openrouter", model: "openai/gpt-6.1-terra", label: "GPT-6.1 Terra" },
      { provider: "openai", model: "gpt-5.6-luna", label: "GPT-5.6 Luna, on ChatGPT" },
      { provider: "openai", model: "gpt-5.6-terra", label: "GPT-5.6 Terra, on ChatGPT" },
    ],
  },
  {
    id: "nvidia.fabric.opencode",
    label: "OpenCode",
    efforts: [],
    models: [
      { provider: "openrouter", model: "nvidia/nemotron-3-ultra-550b-a55b", label: "Nemotron 3 Ultra" },
      { provider: "openrouter", model: "nvidia/nemotron-3.5-super-vl", label: "Nemotron 3.5 Super VL" },
      { provider: "openrouter", model: "nvidia/nemotron-3.5-lightning", label: "Nemotron 3.5 Lightning" },
      { provider: "openrouter", model: "google/gemini-4-neon", label: "Gemini 4 Neon" },
      { provider: "openrouter", model: "google/gemini-4-hydrogen", label: "Gemini 4 Hydrogen" },
      { provider: "openrouter", model: "mistralai/mistral-large-4-0", label: "Mistral Large 4" },
    ],
  },
  {
    id: "nvidia.fabric.hermes",
    label: "Hermes",
    efforts: ["low", "medium", "high"],
    models: [
      { provider: "openrouter", model: "google/gemini-4-neon", label: "Gemini 4 Neon" },
      { provider: "openrouter", model: "google/gemini-4-hydrogen", label: "Gemini 4 Hydrogen" },
      { provider: "openrouter", model: "google/gemini-4-carbon", label: "Gemini 4 Carbon" },
      { provider: "openrouter", model: "nvidia/nemotron-3-ultra-550b-a55b", label: "Nemotron 3 Ultra" },
      { provider: "openrouter", model: "nvidia/nemotron-3.5-super-vl", label: "Nemotron 3.5 Super VL" },
      { provider: "openrouter", model: "nvidia/nemotron-3.5-lightning", label: "Nemotron 3.5 Lightning" },
    ],
  },
];

/** Claude Code on a model of Claude's, at an effort. */
export function claude(model: string, effort: string): Agent {
  return { harness: CLAUDE, model_provider: "anthropic", model, effort };
}

/** An element with these children, as the console's page allows: no inline HTML, no style. */
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<HTMLElementTagNameMap[K]> = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function harnessOf(id: string): Harness {
  return HARNESSES.find((h) => h.id === id) ?? HARNESSES[0];
}

/** An agent in a few words: "Claude Opus 5.5 · high", or "GPT-6.2 Sol on Codex · high". */
export function agentLabel(agent: Agent): string {
  const harness = harnessOf(agent.harness);
  const model = harness.models.find((m) => m.provider === agent.model_provider && m.model === agent.model);
  const on = harness.id === CLAUDE ? "" : ` on ${harness.label}`;
  return `${model?.label ?? agent.model}${on}${agent.effort ? ` · ${agent.effort}` : ""}`;
}

/** A list of agents in a few words, the same ones counted once: "Claude Sonnet 5.5 · high ×2,
 * Claude Opus 5.5 · high". */
function agentsLabel(agents: Agent[]): string {
  const counts = new Map<string, number>();
  agents.forEach((a) => counts.set(agentLabel(a), (counts.get(agentLabel(a)) ?? 0) + 1));
  return [...counts].map(([label, n]) => (n > 1 ? `${label} ×${n}` : label)).join(", ");
}

/** The three choices of one agent. The models and the efforts follow the harness. */
export interface AgentChoice {
  cells: HTMLSelectElement[];
  value: () => Agent;
  /** Names the choices for a screen reader: "Model of quick reviewer-2". */
  name: (who: string) => void;
}

export function agentChoice(initial: Agent, onChange: () => void): AgentChoice {
  const harness = el(
    "select",
    { name: "harness" },
    ...HARNESSES.map((h) => el("option", { value: h.id }, h.label)),
  );
  const model = el("select", { name: "model" });
  const effort = el("select", { name: "effort" });
  // The models and the efforts of the harness chosen, keeping the effort when it has it.
  const fill = (chosen: Agent) => {
    const h = harnessOf(chosen.harness);
    harness.value = h.id;
    model.replaceChildren(...h.models.map((m, i) => el("option", { value: String(i) }, m.label)));
    const at = h.models.findIndex((m) => m.provider === chosen.model_provider && m.model === chosen.model);
    model.value = String(Math.max(at, 0));
    if (h.efforts.length) {
      effort.replaceChildren(...h.efforts.map((e) => el("option", { value: e }, e)));
      effort.value = h.efforts.includes(chosen.effort) ? chosen.effort : h.efforts.includes("high") ? "high" : h.efforts[0];
      effort.disabled = false;
    } else {
      // OpenCode takes no effort: the harness keeps its own.
      effort.replaceChildren(el("option", { value: "" }, "default"));
      effort.disabled = true;
    }
  };
  const value = (): Agent => {
    const h = harnessOf(harness.value);
    const m = h.models[Number(model.value)] ?? h.models[0];
    return { harness: h.id, model_provider: m.provider, model: m.model, effort: effort.disabled ? "" : effort.value };
  };
  fill(initial);
  harness.addEventListener("change", () => {
    fill({ harness: harness.value, model_provider: "", model: "", effort: effort.value });
    onChange();
  });
  model.addEventListener("change", onChange);
  effort.addEventListener("change", onChange);
  return {
    cells: [harness, model, effort],
    value,
    name: (who) => {
      harness.setAttribute("aria-label", `Harness of ${who}`);
      model.setAttribute("aria-label", `Model of ${who}`);
      effort.setAttribute("aria-label", `Effort of ${who}`);
    },
  };
}

/** The head of a table of agents: a first column that names each row, or none. */
function head(first: string | null): HTMLTableSectionElement {
  const names = first === null ? [] : [el("th", {}, first)];
  return el("thead", {}, el("tr", {}, ...names, el("th", {}, "Harness"), el("th", {}, "Model"), el("th", {}, "Effort"), el("th")));
}

/** The implementer's choices, as a table of one row. */
export function implementerTable(initial: Agent): { node: HTMLTableElement; value: () => Agent } {
  const choice = agentChoice(initial, () => {});
  choice.name("the implementer");
  const node = el(
    "table",
    { className: "mr-rows" },
    head(null),
    el("tbody", {}, el("tr", {}, ...choice.cells.map((c) => el("td", {}, c)), el("td"))),
  );
  node.dataset.testid = "mr-implementer";
  return { node, value: choice.value };
}

/** A review's panel: a line that says who reviews and who consolidates, which opens to their
 * table. The person adds and removes reviewers, from 1 to `most`; the consolidator stays. */
export interface ReviewPanel {
  node: HTMLDetailsElement;
  reviewers: () => Agent[];
  consolidator: () => Agent;
}

export function reviewPanel(
  tier: string,
  title: string,
  reviewers: Agent[],
  consolidator: Agent,
  most: number,
): ReviewPanel {
  const rows = el("tbody");
  const choices = new Map<HTMLTableRowElement, AgentChoice>();
  const said = el("span", { className: "mr-title muted" });
  const add = el("button", { className: "btn ghost", type: "button" }, "Add a reviewer");
  add.setAttribute("aria-label", `Add a ${tier} reviewer`);
  const last = agentChoice(consolidator, () => update());
  last.name(`the ${tier} consolidator`);

  const panel: ReviewPanel = {
    node: el("details", { className: "mr-group mr-panel" }),
    reviewers: () => [...rows.rows].map((row) => choices.get(row)!.value()),
    consolidator: last.value,
  };
  const update = () => {
    said.textContent = `${agentsLabel(panel.reviewers())}; consolidation: ${agentLabel(last.value())}`;
  };
  const renumber = () => {
    [...rows.rows].forEach((row, i) => {
      const who = `${tier} reviewer-${i + 1}`;
      row.cells[0].textContent = `reviewer-${i + 1}`;
      choices.get(row)!.name(who);
      const remove = row.querySelector<HTMLButtonElement>("button")!;
      remove.setAttribute("aria-label", `Remove ${who}`);
      remove.disabled = rows.rows.length === 1;
    });
    add.disabled = rows.rows.length >= most;
    update();
  };
  const addRow = (agent: Agent) => {
    const choice = agentChoice(agent, () => update());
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
  reviewers.forEach(addRow);
  // A new reviewer is the last one again, as the person set it.
  add.addEventListener("click", () => addRow(panel.reviewers().at(-1) ?? consolidator));

  const table = el(
    "table",
    { className: "mr-rows" },
    head("Reviewer"),
    rows,
    el(
      "tfoot",
      {},
      el("tr", {}, el("td", {}, "consolidator"), ...last.cells.map((c) => el("td", {}, c)), el("td")),
    ),
  );
  table.dataset.testid = `mr-${tier}-reviewers`;
  panel.node.dataset.tier = tier;
  panel.node.append(
    el("summary", {}, el("strong", {}, title), said),
    table,
    el("div", { className: "mr-actions" }, add),
  );
  update();
  return panel;
}
