/** Agent tools. The conversation comes from the tool context, never from arguments. */

import { EVENTS } from "./run.js";

export const TOOL_NAMES = ["prometeo_status", "prometeo_event", "prometeo_ingest", "prometeo_image"];

export function toolFactory(runtime) {
  return (ctx) => [
    {
      name: "prometeo_status",
      label: "Prometeo status",
      description: "What Prometeo is doing in this chat: focused topic, sources, phase, concept, allowed events, other topics, background mapping progress. Starts nothing.",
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
        "During CHECKING, check_answer submits the learner's verbatim explanation (pass their faithful voice transcript in text, or omit text for raw typed inbound).",
        "bites lists all learning bites delivered so far for the focused topic with their sub_ids (b1, b2, ...); refresh recalls a bite by sub_id in arg; check starts an understanding check for sub_id in arg (optionally with inline explanation in text).",
        "quiz starts a spaced-repetition review quiz of due concepts from previous days.",
        "topic_new creates a multi-document study topic (title in text); sources lists documents in the focused topic; remove_source removes a source_id (in arg).",
        "stop needs confirm true after the learner agreed.",
      ].join(" "),
      parameters: {
        type: "object",
        additionalProperties: false,
        required: ["event"],
        properties: {
          event: { type: "string", enum: EVENTS },
          text: { type: "string", description: "scope: the learner's focus in words (or yes, whole, change). topic_new: the new topic's title. check_answer (or inline check): the learner's verbatim explanation / voice transcript." },
          arg: { type: "string", description: "refresh or check: a bite sub_id (e.g. b1) or concept_key. review: a concept_key. use or resume: an item_id. remove_source: a source_id (e.g. s2)." },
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
      description: "Ingest a document (https URL or local attachment: markdown, text, JSON, PDF). Omit topic to start a new topic from this document, or pass topic ('current' or an existing item_id) to add it to a multi-document topic.",
      parameters: {
        type: "object",
        additionalProperties: false,
        required: ["source"],
        properties: {
          source: { type: "string", description: "An https URL, or the local path of an attachment." },
          topic: { type: "string", description: "Optional: 'current' to add to the focused topic, or an existing topic item_id." },
        },
      },
      async execute(_id, params) {
        return result(await runtime.ingest(ctx, params || {}));
      },
    },
    {
      name: "prometeo_image",
      label: "Prometeo image",
      description: [
        "Generate an educational visualization or diagram image using NanoBanana 3 and send it directly to this chat.",
        "Use when the learner asks for a visualization image or diagram to clarify a concept, or when a custom diagram will clarify a topic.",
        "When the result has reply_with NO_REPLY, answer exactly NO_REPLY.",
      ].join(" "),
      parameters: {
        type: "object",
        additionalProperties: false,
        required: ["prompt"],
        properties: {
          prompt: {
            type: "string",
            description: "Detailed, self-contained educational diagram or illustration prompt (clean light background, crisp labels, accurate to the concept).",
          },
          caption: {
            type: "string",
            description: "Optional short one-sentence caption sent with the image.",
          },
        },
      },
      async execute(_id, params) {
        return result(await runtime.image(ctx, params || {}));
      },
    },
  ];
}

function result(payload) {
  return { content: [{ type: "text", text: JSON.stringify(payload) }], details: payload };
}
