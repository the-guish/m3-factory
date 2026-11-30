// What acme's two screens share: a labelled field, and the outcome of a run they start.
import type { ConsoleError, ConsoleHost, StartedRun } from "m3-console";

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

/** A label above its control. */
export function field(label: string, control: HTMLElement): HTMLLabelElement {
  return el("label", { className: "acme-field" }, el("span", {}, label), control);
}

/** Starts the run, and says in `status` how it went: its id and a link to neorc, or why not. */
export async function start(
  host: ConsoleHost,
  status: HTMLElement,
  flow: string,
  inputs: Record<string, unknown>,
): Promise<StartedRun | null> {
  status.replaceChildren("Starting the run…");
  status.className = "acme-status";
  try {
    const run = await host.startRun(flow, inputs);
    const link = host.runLink(run);
    status.replaceChildren(
      el("strong", {}, "Run started: "),
      el("code", {}, run.run_id),
      ...(link ? [" ", link] : []),
    );
    status.dataset.runId = run.run_id;
    host.toast(`${flow}: run started`);
    return run;
  } catch (error) {
    status.replaceChildren((error as ConsoleError).message);
    status.className = "acme-status st-warn";
    return null;
  }
}
