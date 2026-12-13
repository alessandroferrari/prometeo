/** Registration: slash commands, agent tools, inbound capture, context block, morning timer. */

import { appendFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { contextBlock } from "./context.js";
import { fromAgentContext, fromMessageContext, resolveConversation } from "./conversation.js";
import { execClosed } from "./exec.js";
import { fileStore } from "./inbound.js";
import { startMorning } from "./morning.js";
import { COMMANDS, createRuntime } from "./run.js";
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
];

const NO_ARGS = ["prometeo_sessions", "prometeo_sources", "prometeo_today", "prometeo_pause", "prometeo_snooze", "prometeo_done", "prometeo_quiz", "prometeo_test", "prometeo_another", "prometeo_wrap"];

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
    send: deps.send || defaultSend,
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
        if (spec.name === "prometeo_resume" && !raw) {
          return runtime.handleCommand(ctx, { command: "sessions", args: ["--stopped"] });
        }
        if (spec.name === "prometeo_topic" && !raw) {
          return runtime.handleCommand(ctx, { command: "sessions", args: [] });
        }
        return runtime.handleCommand(ctx, { command: spec.command, args: spec.args(raw), stdin: spec.stdin ? raw : undefined });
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

async function defaultSend(message) {
  const bin = process.env.PROMETEO_OPENCLAW_BIN || "openclaw";
  const args = ["message", "send", "--channel", message.channel, "--target", message.target, "--message", message.text];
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
