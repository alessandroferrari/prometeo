/** The `[Prometeo]` block the agent sees before each turn. */

export const CONTEXT_LIMIT = 2_500;

const KIND = {
  diagnostic: "diagnostic bite",
  review: "review bite",
  refresh: "refresh bite",
  new: "new bite",
  quiz: "spaced quiz",
  check: "understanding check",
};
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
    if (focus.phase === "CHECKING" && focus.check) {
      const c = focus.check;
      const tag = c.sub_id ? `[${c.sub_id}] ` : "";
      lines.push(`Understanding check active: ${tag}${c.title}`);
      if (c.principle) {
        lines.push(`Reference principle (for STT accuracy only — never reveal or hint): ${clip(c.principle, 350)}`);
      }
      if (Array.isArray(c.key_terms) && c.key_terms.length) {
        lines.push(`Expected domain terminology / acronyms (for STT): ${clip(c.key_terms.join(", "), 450)}`);
      }
      if (Array.isArray(c.supporting_context) && c.supporting_context.length) {
        lines.push(`Supporting context (for STT only): ${clip(c.supporting_context.join("; "), 300)}`);
      }
    } else if (focus.concept) {
      const subTag = focus.concept.sub_id ? `[${focus.concept.sub_id}] ` : "";
      const principle = focus.concept.principle ? ` — ${clip(focus.concept.principle, 300)}` : "";
      lines.push(`Concept: ${subTag}${focus.concept.title}${principle}`);
      if (focus.phase === "DISCUSSING" && Array.isArray(focus.concept.key_terms) && focus.concept.key_terms.length) {
        lines.push(`Key terms (for STT): ${clip(focus.concept.key_terms.join(", "), 350)}`);
      }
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
    } else if (focus.last_sent && focus.phase !== "CHECKING") {
      lines.push(`Last Prometeo turn (excerpt): ${clip(focus.last_sent, 500)}`);
    }
  } else {
    lines.push("[Prometeo] No session is focused.");
  }
  lines.push(`Allowed now: ${(state.allowed || []).join(", ") || "none"}`);
  const others = (state.others || []).map((other) => `${other.title} (${other.item_id}, ${other.label}${other.due ? `, ${other.due} due` : ""})`);
  lines.push(`Also enrolled: ${others.length ? others.join("; ") : "none"}. Background job: ${jobText(state.job)}.`);
  if (focus?.phase === "DISCUSSING") {
    lines.push("Questions, challenges, visualization requests, or go deeper are reply (which can also generate and send an explanatory diagram). Use prometeo_image if the learner asks for a standalone or adjusted visualization image. When the learner is finished with this bite, call done to save it for tomorrow's quiz and start today's review quiz if reviews are due.");
  } else if (focus?.phase === "QUIZZING") {
    lines.push("The learner's answer (A/B/C/D or True/False) goes to answer. Never hint at or reveal the answer.");
  } else if (focus?.phase === "CHECKING") {
    lines.push("The learner's explanation (typed or Telegram voice note) goes to check_answer. If they sent a voice message, transcribe what they ACTUALLY said faithfully and verbatim — use the domain terminology above ONLY to spell technical terms/acronyms accurately; never correct conceptual mistakes, add omitted details, paraphrase, or grade. Call prometeo_event check_answer with their verbatim transcript in text.");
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
