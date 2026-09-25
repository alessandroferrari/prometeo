/** The latest raw learner message per conversation, consumed once. */

import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import { conversationsDir, slugFor } from "./state.js";

export const INBOUND_TTL_MS = 15 * 60 * 1000;

export function memoryStore() {
  const latest = new Map();
  return {
    read: (key) => latest.get(key) || null,
    write: (key, entry) => { latest.set(key, entry); },
  };
}

/** OpenClaw may run hooks and tools in different plugin instances, so the capture lives on disk. */
export function fileStore(env) {
  const file = (key) => path.join(conversationsDir(env), `${slugFor(key)}.inbound.json`);
  return {
    read(key) {
      try {
        return JSON.parse(readFileSync(file(key), "utf8"));
      } catch {
        return null;
      }
    },
    write(key, entry) {
      const target = file(key);
      mkdirSync(path.dirname(target), { recursive: true });
      const tmp = `${target}.tmp`;
      writeFileSync(tmp, JSON.stringify(entry), { mode: 0o600 });
      renameSync(tmp, target);
    },
  };
}

export function createInbound({ now = () => Date.now(), ttlMs = INBOUND_TTL_MS, store = memoryStore() } = {}) {
  function capture(key, message) {
    const content = String(message.content ?? "");
    if (!content.trim() || content.trimStart().startsWith("/")) return false;
    store.write(key, {
      messageId: message.messageId ?? null,
      content,
      senderId: message.senderId != null ? String(message.senderId) : null,
      at: now(),
      consumed: false,
    });
    return true;
  }

  /** Returns `{message}` or `{reason}`. In a group the message must be the requester's own. */
  function take(key, { requesterSenderId = null, group = false } = {}) {
    const entry = store.read(key);
    if (!entry || entry.consumed || now() - entry.at > ttlMs) {
      return { reason: "No learner message to send." };
    }
    if (group && (!requesterSenderId || entry.senderId !== String(requesterSenderId))) {
      return { reason: "The latest message in this group is not from the learner asking, so nothing was sent." };
    }
    store.write(key, { ...entry, consumed: true });
    return { message: entry };
  }

  return { capture, take };
}
