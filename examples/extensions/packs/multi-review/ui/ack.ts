// The screen of a review_with_report's task acknowledge: My Queue opens it, at
// #/x/multi-review/ack?task=<id>, in the place of neorc's UI. It shows the pull request and the
// merged findings, and Acknowledge completes the task.
import type { ConsoleError, ConsoleHost } from "m3-console";

interface Group {
  key: string;
  severity: string;
  title: string;
}

interface Review {
  pull_request: string;
  findings: Group[];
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
    "ul",
    { className: "mr-findings" },
    ...review.findings.map((g) =>
      el("li", {}, el("strong", {}, g.key), ` ${g.severity} · ${g.title}`),
    ),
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
