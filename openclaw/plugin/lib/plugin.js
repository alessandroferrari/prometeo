/** Registration: slash commands, agent tools, inbound capture, context block, morning timer. */

import { appendFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { contextBlock } from "./context.js";
import { fromAgentContext, fromMessageContext, resolveConversation } from "./conversation.js";
import { execClosed } from "./exec.js";
import { fileStore } from "./inbound.js";
import { startMorning } from "./morning.js";
import { COMMANDS, INTERACTIVE_NAMESPACE, createRuntime } from "./run.js";
import { prometeoHome } from "./state.js";
import { TOOL_NAMES, toolFactory } from "./tools.js";

const CONFIG_KEYS = [
  "PROMETEO_BIN",
  "PROMETEO_HOME",
  "PROMETEO_BACKEND",
  "PROMETEO_OPENCLAW_BIN",
  "PROMETEO_MODEL",
  "PROMETEO_THINKING",
  "PROMETEO_INFER_TRANSPORT",
  "PROMETEO_MODEL_TIMEOUT_S",
  "PROMETEO_PDF2MD",
  "GEMINI_API_KEY",
  "PROMETEO_GEMINI_API_KEY",
  "PROMETEO_GEMINI_KEY_FILE",
  "PROMETEO_IMAGE_MODEL",
  "PROMETEO_IMAGE_DIR",
  "PROMETEO_IMAGE_ENABLED",
  "PROMETEO_IMAGE_TIMEOUT_S",
];

const NO_ARGS = ["prometeo_sessions", "prometeo_sources", "prometeo_bites", "prometeo_today", "prometeo_pause", "prometeo_snooze", "prometeo_done", "prometeo_quiz", "prometeo_test", "prometeo_another", "prometeo_wrap"];

export function prometeoEnv(config = {}) {
  const env = {
    PATH: process.env.PATH,
    HOME: process.env.HOME,
    OPENCLAW_STATE_DIR: process.env.OPENCLAW_STATE_DIR,
  };
  for (const key of CONFIG_KEYS) env[key] = config[key] || process.env[key];
  return env;
}

export function register(api, deps = {}) {
  const env = deps.env || prometeoEnv(api.config?.plugins?.entries?.prometeo?.config || api.pluginConfig || {});
  const logPath = path.join(prometeoHome(env), "plugin.jsonl");
  const appendLog = deps.appendLog || ((line) => {
    mkdirSync(path.dirname(logPath), { recursive: true });
    appendFileSync(logPath, `${line}\n`);
  });
  const runtime = createRuntime({
    execFile: deps.execFile || execClosed,
    send: deps.send || createSender(api),
    env,
    appendLog,
    handlerLimitMs: deps.handlerLimitMs,
    ackAfterMs: deps.ackAfterMs,
    now: deps.now,
    inboundStore: fileStore(env),
  });

  for (const spec of COMMANDS) {
    api.registerCommand({
      name: spec.name,
      description: spec.name.replaceAll("_", " "),
      requireAuth: true,
      acceptsArgs: !NO_ARGS.includes(spec.name),
      handler: async (ctx) => {
        const raw = commandText(ctx, spec.name);
        return runtime.handleCommand(ctx, commandSpecFor(spec, raw));
      },
    });
  }

  if (api.registerInteractiveHandler) {
    const byCommand = new Map(COMMANDS.map((spec) => [spec.command, spec]));
    api.registerInteractiveHandler({
      channel: "telegram",
      namespace: INTERACTIVE_NAMESPACE,
      handler: async (ctx) => {
        if (ctx?.auth?.isAuthorizedSender === false) return { handled: true };
        const parsed = parseInteractivePayload(ctx?.callback?.payload);
        if (!parsed) return { handled: false };
        const spec = byCommand.get(parsed.event);
        if (!spec) return { handled: false };
        if (typeof ctx.clearButtons === "function") {
          try {
            await ctx.clearButtons();
          } catch {
            // Best-effort cleanup of tapped inline keyboard.
          }
        }
        await runtime.handleInteractive(
          {
            channel: ctx.channel || "telegram",
            channelId: ctx.conversationId,
            to: ctx.conversationId ? `${ctx.channel || "telegram"}:${ctx.conversationId}` : undefined,
            accountId: ctx.accountId,
            messageThreadId: ctx.threadId,
            senderId: ctx.senderId,
          },
          commandSpecFor(spec, parsed.arg),
        );
        return { handled: true };
      },
    });
  }

  if (api.registerTool) api.registerTool(toolFactory(runtime), { names: TOOL_NAMES });

  if (api.on) {
    api.on("message_received", (event, ctx) => {
      if (ctx?.isAuthorizedSender === false) return;
      runtime.captureInbound(fromMessageContext(event, ctx), {
        messageId: event?.messageId,
        content: event?.content,
        senderId: event?.senderId ?? ctx?.senderId,
      });
    });
    api.on("before_prompt_build", (_event, ctx) => promptContext(runtime, ctx, appendLog));
    api.on("gateway_start", () => {
      runtime.gatewayStart();
      startMorning(runtime);
    });
  }
  return runtime;
}

export function promptContext(runtime, ctx, appendLog) {
  const resolved = resolveConversation(fromAgentContext(ctx || {}));
  if (!resolved.ok) return undefined;
  try {
    const block = contextBlock(runtime.readContextState(resolved.key));
    return block ? { prependContext: block } : undefined;
  } catch (error) {
    appendLog?.(JSON.stringify({ time: new Date().toISOString(), kind: "skip", command: "context", conversation: resolved.key, raw: null, exit: null, elapsed: 0 }));
    return undefined;
  }
}

function commandText(ctx, name) {
  const args = (ctx.args || "").trim();
  if (args) return args;
  const body = (ctx.commandBody || "").trim();
  const prefix = `/${name}`;
  if (body.toLowerCase().startsWith(prefix)) return body.slice(prefix.length).trim();
  return "";
}

function commandSpecFor(spec, raw) {
  if (spec.name === "prometeo_resume" && !raw) {
    return { command: "sessions", args: ["--stopped"] };
  }
  if (spec.name === "prometeo_topic" && !raw) {
    return { command: "sessions", args: [] };
  }
  if (spec.name === "prometeo_check_my_understanding") {
    if (!raw) return { command: "check", args: [] };
    const match = raw.match(/^(\S+)(?:\s+([\s\S]+))?$/);
    if (match && match[2] && match[2].trim()) {
      return { command: "check", args: [match[1], "-"], stdin: match[2].trim() };
    }
    return { command: "check", args: [raw] };
  }
  return { command: spec.command, args: spec.args(raw), stdin: spec.stdin ? raw : undefined };
}

function parseInteractivePayload(payload) {
  const text = String(payload || "").trim();
  if (!text) return null;
  const idx = text.indexOf(":");
  if (idx === -1) return { event: text, arg: "" };
  return { event: text.slice(0, idx).trim(), arg: text.slice(idx + 1).trim() };
}

export function createSender(api, fallback = defaultSend) {
  return async function send(message) {
    const loadAdapter = api?.runtime?.channel?.outbound?.loadAdapter;
    if (typeof loadAdapter === "function") {
      try {
        const adapter = await loadAdapter(message.channel);
        const target = message.channel === "telegram" && !String(message.target).startsWith("telegram:")
          ? `telegram:${message.target}`
          : String(message.target);
        const mediaLocalRoots = message.mediaUrl && !/^https?:\/\//i.test(message.mediaUrl)
          ? [path.dirname(path.resolve(message.mediaUrl))]
          : undefined;
        const base = {
          cfg: api.config,
          to: target,
          accountId: message.account || undefined,
          threadId: message.thread ?? undefined,
          ...(mediaLocalRoots ? { mediaLocalRoots } : {}),
        };
        if (typeof adapter?.sendPayload === "function") {
          const payload = { text: message.text || "" };
          if (message.mediaUrl) payload.mediaUrl = message.mediaUrl;
          if (message.presentation) payload.presentation = message.presentation;
          await adapter.sendPayload({ ...base, payload });
          return;
        }
        if (message.mediaUrl && typeof adapter?.sendMedia === "function" && !message.presentation) {
          await adapter.sendMedia({ ...base, text: message.text || "", mediaUrl: message.mediaUrl });
          return;
        }
        if (!message.mediaUrl && typeof adapter?.sendText === "function" && !message.presentation) {
          await adapter.sendText({ ...base, text: message.text });
          return;
        }
      } catch {
        // Fall through to CLI send if in-process outbound adapter is unavailable.
      }
    }
    return fallback(message);
  };
}

async function defaultSend(message) {
  const bin = process.env.PROMETEO_OPENCLAW_BIN || "openclaw";
  const args = ["message", "send", "--channel", message.channel, "--target", message.target];
  if (message.text) args.push("--message", message.text);
  if (message.mediaUrl) args.push("--media", message.mediaUrl);
  if (message.account) args.push("--account", message.account);
  if (message.thread) args.push("--thread-id", String(message.thread));
  if (message.presentation) args.push("--presentation", JSON.stringify(message.presentation));
  await new Promise((resolve, reject) => {
    const child = spawn(bin, args, { env: process.env });
    child.on("error", reject);
    child.on("close", (code) => (code === 0 ? resolve() : reject(new Error(`message send exited ${code}`))));
    child.stdin.end();
  });
}
