// The screen of the flow sec_triage: a pull request's link, which Claude Haiku triages for
// security, and which Fable or Opus then reviews for security alone.
import type { ConsoleHost } from "m3-console";
import { el, field, start } from "./form.ts";

const FLOW = "sec_triage";
const TRIAGE_RUNNER = "sec-triage";
const MINUTES = [30, 60, 120];
const PULL_REQUEST = /^https:\/\/github\.com\/[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+\/pull\/[0-9]+\/?$/;

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const link = el("input", {
    name: "pull_request",
    type: "url",
    required: true,
    placeholder: "https://github.com/example/web/pull/7",
    pattern: PULL_REQUEST.source,
  });
  const minutes = el(
    "select",
    { name: "minutes" },
    ...MINUTES.map((m) => el("option", { value: String(m) }, `${m} minutes`)),
  );
  minutes.value = "60";
  const button = el("button", { className: "btn", type: "submit" }, "Triage the pull request");
  const status = el("p", { className: "sec-status", role: "status" });
  status.dataset.testid = "sec-status";
  const form = el(
    "form",
    { className: "sec-form" },
    el(
      "ol",
      { className: "sec-steps muted" },
      el("li", {}, "Claude Haiku reads the pull request, and says whether it touches authentication, authorization, roles, sessions, tokens, secrets or cryptography."),
      el("li", {}, "If it does, Claude Fable reviews it for security at extra-high effort; if not, Claude Opus does, at medium effort."),
      el("li", {}, "The run's output is a report, with each finding, its file and line, and its fix. The agent runs nothing of the pull request's."),
    ),
    field("Pull request", link, "A pull request of a repository that the code worker keeps."),
    field("Time limit", minutes, "The run ends then, both reviews included."),
    el("div", { className: "sec-actions" }, button),
    status,
  );

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    button.disabled = true;
    const deadline = new Date(Date.now() + Number(minutes.value) * 60_000);
    await start(host, status, FLOW, {
      pull_request: link.value.trim(),
      deadline: host.datetime(deadline),
      triage_runner: TRIAGE_RUNNER,
    });
    button.disabled = false;
  };
  form.addEventListener("submit", submit);
  root.append(form);
  link.focus();
  return () => form.removeEventListener("submit", submit);
}
