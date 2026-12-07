// The screen of a review_with_report's task acknowledge: My Queue opens it, at
// #/x/multi-review/ack?task=<id>, in the place of neorc's UI. It shows the pull request and the
// merged findings, and Acknowledge completes the task. Each finding opens to the reviewers'
// own findings that the consolidation merged into it.
import type { ConsoleError, ConsoleHost } from "m3-console";
import { modelLabel } from "./agents.ts";

interface Link {
  finding: number;
  severity: string;
}

interface Group {
  key: string;
  severity: string;
  title: string;
  description: string;
  links: Record<string, Link>;
}

interface Finding {
  finding: number;
  severity: string;
  title: string;
  file: string;
  line: number | null;
  detail: string;
  fix: string;
}

interface Review {
  pull_request: string;
  reviewers: Record<string, { harness?: string; model: string; effort: string; findings: number }>;
  findings: Group[];
  reviews: Record<string, { summary: string; findings: Finding[] }>;
}

// The severities, least severe first.
const SEVERITIES = ["low", "medium", "high", "blocker"];

/** The reviewers' severities of a group, from the lowest to the highest: "low-high", or
 * "medium" when they all agree. */
function severityRange(severities: string[]): string {
  const ranks = severities.map((s) => SEVERITIES.indexOf(s)).filter((r) => r >= 0);
  if (!ranks.length) return "";
  const low = SEVERITIES[Math.min(...ranks)];
  const high = SEVERITIES[Math.max(...ranks)];
  return low === high ? low : `${low}-${high}`;
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<HTMLElementTagNameMap[K]> = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

export async function mount(root: HTMLElement, host: ConsoleHost): Promise<void> {
  const id = host.params.task;
  const status = el("p", { className: "mr-status", role: "status" });
  status.dataset.testid = "ack-status";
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
  const review = task.inputs.review as Review;
  const findings = el(
    "div",
    { className: "mr-findings" },
    ...review.findings.map((g) => group(g, review)),
  );
  const pull = el("a", { href: review.pull_request, target: "_blank", rel: "noopener noreferrer" }, review.pull_request);
  const button = el("button", { className: "btn", type: "button" }, "Acknowledge");
  if (task.status !== "pending") {
    button.disabled = true;
    status.replaceChildren(`This task is ${task.status}: nothing to acknowledge.`);
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await host.completeTask(id, {
        status: "acknowledged",
        // PENDING: the browser sets completed_by, and nothing checks it: a call to the
        // console's API can name anyone. To validate, the console's server should set it, or
        // check it against the person signed in.
        completed_by: host.user,
      });
      host.toast("Review acknowledged");
      location.hash = "#/my-queue";
    } catch (error) {
      status.replaceChildren((error as ConsoleError).message);
      status.className = "mr-status st-warn";
      button.disabled = false;
    }
  });
  root.append(
    el("p", {}, pull),
    review.findings.length ? findings : el("p", { className: "muted" }, "The reviewers found nothing."),
    el("div", { className: "mr-actions" }, button, back),
    status,
  );
}

/** A merged finding: its line, with how many reviewers found it and the range of their
 * severities, which opens to each reviewer's own finding. */
function group(g: Group, review: Review): HTMLDetailsElement {
  const reviewers = Object.keys(g.links).sort();
  const total = Object.keys(review.reviewers).length;
  const found = el("span", { className: "mr-found" }, `${reviewers.length}/${total}`);
  found.title = `Found by ${reviewers.length} of ${total} reviewers`;
  const range = el(
    "span",
    { className: "mr-range" },
    severityRange(reviewers.map((r) => g.links[r].severity)),
  );
  range.title = "Severities the reviewers gave, from the lowest to the highest";
  const summary = el(
    "summary",
    {},
    el("strong", {}, g.key),
    el("span", { className: `mr-sev mr-sev-${g.severity}` }, g.severity),
    el("span", { className: "mr-title" }, g.title),
    found,
    range,
  );
  const details = el(
    "details",
    { className: "mr-group" },
    summary,
    el("p", { className: "mr-description" }, g.description),
    ...reviewers.map((r) => response(r, g.links[r], review)),
  );
  details.dataset.key = g.key;
  return details;
}

/** A reviewer in a few words: "opus · high effort", or "Gemini 4 Neon on Hermes · low effort".
 * An empty effort, the harness's default, goes unsaid. */
function reviewerLabel(who: Review["reviewers"][string]): string {
  const model = modelLabel(who.harness ?? "", who.model);
  return who.effort ? `${model} · ${who.effort} effort` : model;
}

/** One reviewer's finding, as it answered it: its line names the reviewer, and opens to the
 * finding. */
function response(reviewer: string, link: Link, review: Review): HTMLDetailsElement {
  const who = review.reviewers[reviewer];
  const finding = review.reviews[reviewer]?.findings[link.finding - 1];
  const head = el(
    "summary",
    {},
    el("strong", {}, reviewer),
    el("span", { className: "muted" }, who ? reviewerLabel(who) : ""),
    el("span", { className: `mr-sev mr-sev-${link.severity}` }, link.severity),
  );
  const card = el("details", { className: "mr-response" }, head);
  card.dataset.reviewer = reviewer;
  if (!finding) {
    card.append(el("p", { className: "muted" }, `Finding ${link.finding} is not in the report.`));
    return card;
  }
  const where = finding.file + (finding.line ? `:${finding.line}` : "");
  card.append(
    el("p", {}, el("strong", {}, finding.title), " ", el("code", {}, where)),
    el("p", {}, finding.detail),
  );
  if (finding.fix) card.append(el("p", {}, el("span", { className: "muted" }, "Fix: "), finding.fix));
  return card;
}
