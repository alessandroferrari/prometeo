/** The `[Prometeo]` block the agent sees before each turn. */

export const CONTEXT_LIMIT = 2_500;

const KIND = { diagnostic: "diagnostic bite", review: "review bite", new: "new bite" };

export function contextBlock(state) {
  if (!state || (!state.focus && !(state.others || []).length && !state.job)) return null;
  const lines = [];
  const focus = state.focus;
  if (focus) {
    const kind = focus.kind ? ` · ${KIND[focus.kind] || `${focus.kind} bite`}` : "";
    lines.push(`[Prometeo] Focused: ${focus.title} (${focus.item_id}) · ${focus.label || focus.phase}${kind}`);
    if (focus.concept) {
      lines.push(`Concept: ${focus.concept.title} — ${clip(focus.concept.principle, 300)}`);
    }
    if (focus.probe) lines.push(`Open check (graded on the learner's next answer): ${clip(focus.probe, 500)}`);
    if (focus.scope_question) lines.push(`Scope question sent: ${clip(focus.scope_question, 600)}`);
    else if (focus.last_sent) lines.push(`Last Prometeo turn (excerpt): ${clip(focus.last_sent, 500)}`);
  } else {
    lines.push("[Prometeo] No session is focused.");
  }
  lines.push(`Allowed now: ${(state.allowed || []).join(", ") || "none"}`);
  const others = (state.others || []).map((other) => `${other.title} (${other.item_id}, ${other.label}${other.due ? `, ${other.due} due` : ""})`);
  lines.push(`Also enrolled: ${others.length ? others.join("; ") : "none"}. Background job: ${jobText(state.job)}.`);
  if (focus?.phase === "DISCUSSING") lines.push("Anything about the lesson, including continue or resume, is reply. Use test only if the learner explicitly asks to be tested.");
  lines.push("Route with prometeo_event. Do not teach or answer this concept yourself.");
  const text = lines.join("\n");
  return text.length <= CONTEXT_LIMIT ? text : `${text.slice(0, CONTEXT_LIMIT - 1)}…`;
}

export function jobText(job) {
  if (!job) return "none";
  if (job.failed) return `mapping ${job.item_id} failed: ${clip(job.failed, 200)}`;
  const total = job.total ? ` of ${job.total}` : "";
  return `mapping ${job.item_id}, ${job.done ?? 0}${total} parts done, started ${job.started_at}`;
}

function clip(text, limit) {
  const value = String(text ?? "").replace(/\s+/g, " ").trim();
  return value.length <= limit ? value : `${value.slice(0, limit - 1)}…`;
}
