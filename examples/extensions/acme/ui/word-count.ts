// The screen of the flow acme_word_count: a text, whose words acme's tools worker counts.
import type { ConsoleHost } from "m3-console";
import { el, field, start } from "./form.ts";

const FLOW = "acme_word_count";

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const text = el("textarea", { name: "text", rows: 6, required: true });
  const button = el("button", { className: "btn", type: "submit" }, "Count the words");
  const status = el("p", { className: "acme-status", role: "status" });
  status.dataset.testid = "acme-status";
  const form = el(
    "form",
    { className: "acme-form" },
    el("p", { className: "muted" }, "acme's tools worker counts the words and the lines of a text."),
    field("Text", text),
    el("div", { className: "acme-actions" }, button),
    status,
  );

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    button.disabled = true;
    await start(host, status, FLOW, { text: text.value });
    button.disabled = false;
  };
  form.addEventListener("submit", submit);
  root.append(form);
  text.focus();
  return () => form.removeEventListener("submit", submit);
}
