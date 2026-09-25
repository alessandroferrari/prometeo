/** Conversation key from a handler context. A disagreement is a refusal. */

const SESSION_RE = /:([^:]+):(direct|group|channel):([^:]+)$/;

export function resolveConversation(ctx) {
  const raw = {
    channel: ctx.channel ?? null,
    channelId: ctx.channelId ?? null,
    from: ctx.from ?? null,
    to: ctx.to ?? null,
    accountId: ctx.accountId ?? null,
    sessionKey: ctx.sessionKey ?? null,
    senderId: ctx.senderId ?? null,
    messageThreadId: ctx.messageThreadId ?? null,
    chatId: ctx.chatId ?? null,
  };
  const explicit = explicitChatId(ctx);
  const fromSession = sessionChatId(ctx.sessionKey);
  if (explicit && fromSession && explicit.id !== fromSession.id) {
    return { ok: false, raw, reason: "chat field and session key disagree" };
  }
  const chosen = explicit || fromSession;
  if (!chosen) {
    return { ok: false, raw, reason: "no resolvable conversation" };
  }
  const channel = ctx.channel || fromSession?.channel;
  if (!channel) {
    return { ok: false, raw, reason: "no channel" };
  }
  const account = ctx.accountId || "default";
  const thread = ctx.messageThreadId != null && ctx.messageThreadId !== ""
    ? String(ctx.messageThreadId)
    : null;
  let key = `${channel}:${account}:${chosen.id}`;
  if (thread) key += `:t${thread}`;
  return {
    ok: true,
    key,
    raw,
    route: { channel, account, target: chosen.id, thread },
    kind: chosen.kind || fromSession?.kind || null,
  };
}

function explicitChatId(ctx) {
  // On Telegram, `to` is `telegram:<chat id>` for both DMs and groups.
  // `channelId` is the channel name ("telegram"), not the chat.
  const fromTo = chatFromAddress(ctx.to, ctx.channel) || chatFromAddress(ctx.from, ctx.channel);
  if (fromTo) return fromTo;
  const value = ctx.channelId ?? ctx.chatId ?? ctx.channelContext?.chat?.id;
  if (value == null || value === "") return null;
  const id = bareId(String(value), ctx.channel);
  if (!looksLikeChatId(id, ctx.channel)) return null;
  return { id, kind: null };
}

function chatFromAddress(value, channel) {
  if (value == null || value === "") return null;
  const text = String(value);
  if (channel && text.startsWith(`${channel}:group:`)) return null;
  const id = bareId(text, channel);
  if (!looksLikeChatId(id, channel)) return null;
  return { id, kind: null };
}

function looksLikeChatId(value, channel) {
  if (!value || value === channel) return false;
  return /^-?\d+$/.test(value);
}

function sessionChatId(sessionKey) {
  if (!sessionKey || sessionKey.includes(":explicit:") || sessionKey.includes(":cron:")) {
    return null;
  }
  const match = String(sessionKey).match(SESSION_RE);
  if (!match) return null;
  return { channel: match[1], id: match[3], kind: match[2] };
}

function bareId(value, channel) {
  if (channel && value.startsWith(`${channel}:`)) return value.slice(channel.length + 1);
  return value;
}

/** An agent tool context, in the command-context shape. */
export function fromToolContext(ctx = {}) {
  const delivery = ctx.deliveryContext || {};
  return {
    channel: delivery.channel ?? ctx.messageChannel ?? null,
    to: delivery.to ?? null,
    accountId: delivery.accountId ?? ctx.agentAccountId ?? null,
    messageThreadId: delivery.threadId ?? null,
    sessionKey: ctx.sessionKey ?? null,
    senderId: ctx.requesterSenderId ?? null,
  };
}

/** A `message_received` context. `conversationId` is `telegram:<chat id>`. */
export function fromMessageContext(event = {}, ctx = {}) {
  return {
    channel: ctx.channelId ?? null,
    to: ctx.conversationId ?? null,
    accountId: ctx.accountId ?? null,
    messageThreadId: event.threadId ?? null,
    sessionKey: ctx.sessionKey ?? null,
    senderId: event.senderId ?? ctx.senderId ?? null,
  };
}

/** A `before_prompt_build` context. It carries no account, so the key uses the default one. */
export function fromAgentContext(ctx = {}) {
  return {
    channel: ctx.channel ?? ctx.messageProvider ?? null,
    to: ctx.chatId ?? null,
    accountId: null,
    messageThreadId: null,
    sessionKey: ctx.sessionKey ?? null,
    senderId: ctx.senderId ?? null,
  };
}

export const REFUSAL = "Prometeo can’t tell which chat this came from, so nothing was done.";
