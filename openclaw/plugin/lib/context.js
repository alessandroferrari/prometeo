/** The `[Prometeo]` block the agent sees before each turn. */

export const CONTEXT_LIMIT = 2_500;

const KIND = { diagnostic: "diagnostic bite", review: "review bite", new: "new bite", quiz: "spaced quiz" };
const LABELS = ["A", "B", "C", "D"];

export function contextBlock(state) {
  if (!state || (!state.focus && !(state.others || []).length && !state.job)) return null;
  const lines = [];
  const focus = state.focus;
  if (focus) {
    const kind = focus.kind ? ` · ${KIND[focus.kind] || `${focus.kind} bite`}` : "";
    lines.push(`[Prometeo] Focused: ${focus.title} (${focus.item_id}) · ${focus.label || focus.phase}${kind}`);
    if (Array.isArray(focus.sources) && (focus.sources.length !== 1 || focus.phase === "SCOPING")) {
      if (focus.sources.length === 0) {
        lines.push("Sources (0): none yet.");
      } else {
        const list = focus.sources
          .map((s) => `[${s.source_id}] ${clip(s.title, 60)}${s.scoped ? "" : " (unscoped)"}`)
          .join("; ");
        lines.push(`Sources (${focus.sources.length}): ${list}`);
      }
    }
    if (focus.concept) {
      const principle = focus.concept.principle ? ` — ${clip(focus.concept.principle, 300)}` : "";
      lines.push(`Concept: ${focus.concept.title}${principle}`);
    }
    if (focus.quiz) {
      const q = focus.quiz;
      const typeLabel = q.question_type === "mcq" ? "MCQ" : "True/False";
      lines.push(`Active quiz (${q.current} of ${q.total} · ${typeLabel}): ${clip(q.prompt, 400)}`);
      if (Array.isArray(q.choices) && q.choices.length) {
        const opts = q.choices.map((c, i) => `${LABELS[i] || i + 1}) ${clip(c, 120)}`).join(" | ");
        lines.push(`Choices: ${opts}`);
      } else {
        lines.push("Choices: True / False");
      }
    } else if (focus.scope_question) {
      lines.push(`Scope question sent: ${clip(focus.scope_question, 600)}`);
    } else if (focus.last_sent) {
      lines.push(`Last Prometeo turn (excerpt): ${clip(focus.last_sent, 500)}`);
    }
  } else {
    lines.push("[Prometeo] No session is focused.");
  }
  lines.push(`Allowed now: ${(state.allowed || []).join(", ") || "none"}`);
  const others = (state.others || []).map((other) => `${other.title} (${other.item_id}, ${other.label}${other.due ? `, ${other.due} due` : ""})`);
  lines.push(`Also enrolled: ${others.length ? others.join("; ") : "none"}. Background job: ${jobText(state.job)}.`);
  if (focus?.phase === "DISCUSSING") {
    lines.push("Questions, challenges, or go deeper are reply. When the learner is finished with this bite, call done to save it for tomorrow's quiz and start today's review quiz if reviews are due.");
  } else if (focus?.phase === "QUIZZING") {
    lines.push("The learner's answer (A/B/C/D or True/False) goes to answer. Never hint at or reveal the answer.");
  }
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
