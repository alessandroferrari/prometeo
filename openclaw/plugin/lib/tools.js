/** Agent tools. The conversation comes from the tool context, never from arguments. */

import { EVENTS } from "./run.js";

export const TOOL_NAMES = ["prometeo_status", "prometeo_event", "prometeo_ingest"];

export function toolFactory(runtime) {
  return (ctx) => [
    {
      name: "prometeo_status",
      label: "Prometeo status",
      description: "What Prometeo is doing in this chat: focused session, phase, concept, allowed events, other sessions, background mapping progress. Starts nothing.",
      parameters: { type: "object", additionalProperties: false, properties: {} },
      async execute() {
        return result(runtime.status(ctx));
      },
    },
    {
      name: "prometeo_event",
      label: "Prometeo event",
      description: [
        "Send one learning event to Prometeo for this chat. Prometeo sends its own messages to the learner;",
        "when the result has reply_with NO_REPLY, answer exactly NO_REPLY.",
        "reply and answer take no text: the tool sends the learner's latest message verbatim.",
        "During DISCUSSING, reply is for questions/discussion/go deeper, and done finishes the bite (saving it for tomorrow and immediately launching today's review quiz if earlier topics are due).",
        "During QUIZZING, answer submits the learner's A/B/C/D or True/False choice.",
        "quiz starts a spaced-repetition review quiz of due concepts from previous days.",
        "stop needs confirm true after the learner agreed.",
      ].join(" "),
      parameters: {
        type: "object",
        additionalProperties: false,
        required: ["event"],
        properties: {
          event: { type: "string", enum: EVENTS },
          text: { type: "string", description: "scope only: the learner's focus in words, or yes, whole, change." },
          arg: { type: "string", description: "review: a concept_key. use or resume: an item_id." },
          confirm: { type: "boolean", description: "stop only: true after the learner confirmed in words." },
        },
      },
      async execute(_id, params) {
        return result(await runtime.event(ctx, params || {}));
      },
    },
    {
      name: "prometeo_ingest",
      label: "Prometeo ingest",
      description: "Start studying a document: an https URL, or a local file the learner attached (markdown, text, JSON, PDF). Prometeo sends the outline and asks which part to study.",
      parameters: {
        type: "object",
        additionalProperties: false,
        required: ["source"],
        properties: {
          source: { type: "string", description: "An https URL, or the local path of an attachment." },
        },
      },
      async execute(_id, params) {
        return result(await runtime.ingest(ctx, params || {}));
      },
    },
  ];
}

function result(payload) {
  return { content: [{ type: "text", text: JSON.stringify(payload) }], details: payload };
}
