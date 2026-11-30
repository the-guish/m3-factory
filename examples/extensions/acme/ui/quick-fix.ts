// The screen of the flow acme_code_task: a repository, a branch and a short fix, which acme's
// coding worker hands to an agent. The deadline is a choice of minutes from now.
import type { ConsoleHost } from "m3-console";
import { el, field, start } from "./form.ts";

const FLOW = "acme_code_task";
const MINUTES = [15, 30, 60];

export function mount(root: HTMLElement, host: ConsoleHost): void {
  const repository = el("input", { name: "repository", placeholder: "acme/web", required: true });
  const branch = el("input", { name: "base_branch", value: "main", required: true });
  const prompt = el("textarea", { name: "prompt", rows: 4, required: true });
  const minutes = el(
    "select",
    { name: "minutes" },
    ...MINUTES.map((m) => el("option", { value: String(m) }, `${m} minutes`)),
  );
  const status = el("p", { className: "acme-status", role: "status" });
  status.dataset.testid = "acme-status";
  const button = el("button", { className: "btn", type: "submit" }, "Start the fix");
  const form = el(
    "form",
    { className: "acme-form" },
    el("p", { className: "muted" }, "Claude Code changes the repository, on acme's model. acme asks for a fix of three words at least."),
    field("Repository", repository),
    field("Base branch", branch),
    field("Fix", prompt),
    field("Time limit", minutes),
    el("div", { className: "acme-actions" }, button),
    status,
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    const deadline = new Date(Date.now() + Number(minutes.value) * 60_000);
    await start(host, status, FLOW, {
      repository: repository.value.trim(),
      base_branch: branch.value.trim(),
      prompt: prompt.value,
      deadline: host.datetime(deadline),
    });
    button.disabled = false;
  });
  root.append(form);
}
