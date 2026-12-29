/** Per-conversation queue, CLI spawn, agent tool events, and background map jobs. Routes are captured at ingress. */

import { mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { REFUSAL, fromToolContext, resolveConversation } from "./conversation.js";
import { jobText } from "./context.js";
import { createInbound } from "./inbound.js";
import { clearJob, clearRunningJobs, combinedState, publicJob, readJob, readState, writeJob } from "./state.js";

export const EVENTS = ["scope", "today", "reply", "done", "quiz", "answer", "another", "wrap", "review", "bites", "refresh", "check", "check_answer", "use", "pause", "snooze", "stop", "resume", "sessions", "test", "topic_new", "sources", "remove_source"];
export const STOP_WARNING = "Stop programmed learning for this session? What you already learned stays. Send /prometeo_stop yes to confirm.";
export const SENT_LIMIT = 6_000;
const CONVERTED = new Set([".pdf", ".epub", ".docx"]);
const MAP_LIMIT_MS = 60 * 60 * 1000;

export function createRuntime(options) {
  const execFile = options.execFile;
  const send = options.send;
  const appendLog = options.appendLog;
  const env = options.env || process.env;
  const handlerLimitMs = options.handlerLimitMs ?? 90_000;
  const ackAfterMs = options.ackAfterMs ?? 3_000;
  const now = options.now || (() => Date.now());
  const inbound = options.inbound || createInbound({ now, store: options.inboundStore });
  const queues = new Map();
  const running = new Map();

  function enqueue(key, job) {
    const previous = queues.get(key) || Promise.resolve();
    const run = previous.then(job, job);
    queues.set(key, run.catch(() => {}));
    return run;
  }

  async function handleCommand(ctx, spec, opts = {}) {
    const deliverAll = Boolean(opts.deliverAll);
    const started = Date.now();
    const resolved = resolveConversation(ctx);
    if (!resolved.ok) {
      writeLog({ kind: "refuse", command: spec.command, conversation: null, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      return deliverAll ? { delivered: false, text: REFUSAL } : { text: REFUSAL };
    }
    if ((spec.command === "ingest" || spec.command === "add") && !ingestSource(spec.args)) {
      writeLog({ kind: "refuse", command: spec.command, conversation: resolved.key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      const text = `Send a markdown, text, or JSON URL: /prometeo_${spec.command} https://… . An attached PDF is not read.`;
      if (deliverAll) {
        await deliver(resolved.route, [text]);
        return { delivered: true };
      }
      return { text };
    }
    if (spec.command === "stop" && spec.args[0] !== "yes") {
      writeLog({ kind: "command", command: "stop", conversation: resolved.key, raw: resolved.raw, exit: 0, elapsed: Date.now() - started });
      if (deliverAll) {
        await deliver(resolved.route, [STOP_WARNING]);
        return { delivered: true };
      }
      return { text: STOP_WARNING };
    }
    if (spec.command === "stop") spec = { ...spec, args: [] };
    if (spec.command === "scope") {
      const busy = jobRunning(resolved.key);
      if (busy) {
        writeLog({ kind: "refuse", command: "scope", conversation: resolved.key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
        const text = busyText(busy);
        if (deliverAll) {
          await deliver(resolved.route, [text]);
          return { delivered: true };
        }
        return { text };
      }
      spec = { ...spec, args: [...(spec.args || []), "--defer-map"] };
    }
    const route = resolved.route;
    let progress = null;
    const job = () => runCli(resolved.key, spec, route, { ack: true, onProgress: (text) => { progress = text; } });
    const pending = enqueue(resolved.key, job).then((result) => {
      startJobFrom(resolved.key, route, result);
      return result;
    });
    let timer;
    const ack = new Promise((resolve) => {
      timer = setTimeout(() => resolve({ timedOut: true }), handlerLimitMs);
    });
    const winner = await Promise.race([pending.then((result) => ({ timedOut: false, result })), ack]);
    clearTimeout(timer);
    if (winner.timedOut) {
      writeLog({ kind: "command", command: spec.command, conversation: resolved.key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      pending.then((result) => deliver(route, result.messages, result.ok ? null : result.error, result.buttons, result.media));
      const text = progress || "Working on it…";
      if (deliverAll) {
        await deliver(route, [text]);
        return { delivered: true };
      }
      return { text };
    }
    const result = winner.result;
    writeLog({ kind: "command", command: spec.command, conversation: resolved.key, raw: resolved.raw, exit: result.exit, elapsed: Date.now() - started });
    const messages = result.messages || [];
    const media = result.media || [];
    if (deliverAll) {
      await deliver(route, messages.length || media.length ? messages : [result.error || "Done."], result.ok ? null : result.error, result.buttons, media);
      return { delivered: true };
    }
    if (media.length > 0) {
      await deliver(route, messages, result.ok ? null : result.error, result.buttons, media);
      return {};
    }
    if (messages.length > 1) {
      await deliver(route, messages.slice(1), null, result.buttons);
      return { text: messages[0] || result.error || "Done." };
    }
    return {
      text: messages[0] || result.error || "Done.",
      ...presentationFor(result.buttons),
    };
  }

  function handleInteractive(ctx, spec) {
    return handleCommand(ctx, spec, { deliverAll: true });
  }

  /** `message_received`: keep the raw text for a later `reply` or `answer`. */
  function captureInbound(fields, message) {
    const resolved = resolveConversation(fields);
    if (!resolved.ok) {
      writeLog({ kind: "capture", command: null, conversation: null, raw: resolved.raw, exit: null, elapsed: 0 });
      return false;
    }
    const stored = inbound.capture(resolved.key, message);
    writeLog({ kind: stored ? "capture" : "skip", command: null, conversation: resolved.key, raw: resolved.raw, exit: null, elapsed: 0 });
    return stored;
  }

  function resolveTool(toolCtx, name) {
    const fields = fromToolContext(toolCtx);
    const resolved = resolveConversation(fields);
    if (!resolved.ok) {
      writeLog({ kind: "refuse", command: name, conversation: null, raw: resolved.raw, exit: null, elapsed: 0 });
    }
    return resolved;
  }

  function status(toolCtx) {
    const resolved = resolveTool(toolCtx, "status");
    if (!resolved.ok) return refusal(REFUSAL);
    const { known, ...state } = combinedState(resolved.key, env);
    return state;
  }

  async function event(toolCtx, params = {}) {
    const started = Date.now();
    const name = String(params.event || "");
    const resolved = resolveTool(toolCtx, name || "event");
    if (!resolved.ok) return refusal(REFUSAL);
    const key = resolved.key;
    const current = combinedState(key, env);
    const refuse = (reason) => {
      writeLog({ kind: "refuse", command: name, conversation: key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      return refusal(reason, current);
    };
    if (!EVENTS.includes(name)) return refuse(`Unknown event ${JSON.stringify(name)}.`);
    const phase = current.focus?.phase ?? null;
    let spec;
    if (name === "answer" || name === "reply") {
      if (name === "answer" && phase !== "QUIZZING") {
        return refuse(`answer only grades an open quiz question, and the phase is ${phase || "none"}.`);
      }
      if (name === "reply" && phase === "QUIZZING") {
        return refuse("A quiz question is open, so the learner's answer goes to answer, not reply.");
      }
      if (name === "reply" && phase === "CHECKING") {
        return refuse("An understanding check is open, so the learner's explanation goes to check_answer, not reply.");
      }
      const taken = inbound.take(key, { requesterSenderId: toolCtx.requesterSenderId, group: isGroup(resolved, resolved.raw) });
      if (!taken.message) return refuse(taken.reason);
      spec = { command: name === "answer" ? "answer" : "reply", args: ["-"], stdin: taken.message.content };
    } else if (name === "check_answer") {
      if (phase !== "CHECKING") {
        return refuse(`check_answer only evaluates an open understanding check, and the phase is ${phase || "none"}.`);
      }
      const provided = String(params.text ?? "").trim();
      let submission = provided;
      if (submission) {
        // Consume any pending inbound message for this turn so it isn't re-used later.
        inbound.take(key, { requesterSenderId: toolCtx.requesterSenderId, group: isGroup(resolved, resolved.raw) });
      } else {
        const taken = inbound.take(key, { requesterSenderId: toolCtx.requesterSenderId, group: isGroup(resolved, resolved.raw) });
        if (!taken.message) return refuse(taken.reason);
        submission = taken.message.content;
      }
      spec = { command: "check-answer", args: ["-"], stdin: submission };
    } else if (name === "refresh") {
      const arg = String(params.arg ?? "").trim();
      if (!arg) return refuse("refresh needs arg: a bite sub_id (such as b1).");
      spec = { command: "refresh", args: [arg] };
    } else if (name === "check") {
      const arg = String(params.arg ?? "").trim();
      if (!arg) return refuse("check needs arg: a bite sub_id (such as b1).");
      const text = String(params.text ?? "").trim();
      spec = text ? { command: "check", args: [arg, "-"], stdin: text } : { command: "check", args: [arg] };
    } else if (name === "stop") {
      if (params.confirm !== true) {
        writeLog({ kind: "tool", command: "stop", conversation: key, raw: resolved.raw, exit: 0, elapsed: Date.now() - started });
        return refusal(`${STOP_WARNING} Ask the learner; call stop again with confirm true only after they agree.`, current);
      }
      spec = { command: "stop", args: [] };
    } else if (name === "scope") {
      const text = String(params.text ?? "").trim();
      if (!text) return refuse("scope needs the learner's focus in words, or yes, whole, or change.");
      const busy = jobRunning(key);
      if (busy) return refuse(busyText(busy));
      if (current.job?.failed) clearJob(key, env);
      spec = { command: "scope", args: ["-", "--defer-map"], stdin: text };
    } else if (name === "topic_new") {
      const text = String(params.text ?? "").trim();
      if (!text) return refuse("topic_new needs the topic title in text.");
      spec = { command: "topic", args: ["new", "-"], stdin: text };
    } else if (name === "remove_source") {
      const arg = String(params.arg ?? "").trim();
      if (!arg) return refuse("remove_source needs arg: a source_id (such as s2).");
      const busy = jobRunning(key);
      if (busy) return refuse(busyText(busy));
      spec = { command: "remove-source", args: [arg] };
    } else if (name === "review" || name === "use") {
      const arg = String(params.arg ?? "").trim();
      if (!arg) return refuse(`${name} needs arg: ${name === "review" ? "a concept_key" : "an item_id"}.`);
      spec = { command: name, args: [arg] };
    } else if (name === "resume") {
      const arg = String(params.arg ?? "").trim();
      spec = arg ? { command: "resume", args: [arg] } : { command: "sessions", args: ["--stopped"] };
    } else {
      spec = { command: name, args: [] };
    }
    const route = resolved.route;
    const result = await enqueue(key, () => runCli(key, spec, route, { ack: false }));
    writeLog({ kind: "tool", command: name, conversation: key, raw: resolved.raw, exit: result.exit, elapsed: Date.now() - started });
    return finishTool(key, route, result);
  }

  async function ingest(toolCtx, params = {}) {
    const started = Date.now();
    const resolved = resolveTool(toolCtx, "ingest");
    if (!resolved.ok) return refusal(REFUSAL);
    const key = resolved.key;
    const refuse = (reason) => {
      writeLog({ kind: "refuse", command: "ingest", conversation: key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      return refusal(reason, combinedState(key, env));
    };
    const source = String(params.source ?? "").trim();
    if (!source) return refuse("ingest needs an https URL or a local file path.");
    const topic = params.topic != null ? String(params.topic).trim() : "";
    const command = topic ? "add" : "ingest";
    const topicArgs = topic && topic !== "current" && topic !== "focused" ? ["--topic", topic] : [];
    let spec;
    let scratch = null;
    if (/^https?:\/\//i.test(source)) {
      spec = { command, args: [source, ...topicArgs] };
    } else {
      const local = allowedPath(source, [mediaDir(env), toolCtx.workspaceDir].filter(Boolean));
      if (!local) return refuse("That file is outside the chat's attachments and the agent workspace, so Prometeo will not read it.");
      const ext = path.extname(local).toLowerCase();
      if (CONVERTED.has(ext)) {
        if (!env.PROMETEO_PDF2MD) return refuse(`Prometeo cannot read ${ext} files here: PROMETEO_PDF2MD is not set.`);
        scratch = mkdtempSync(path.join(tmpdir(), "prometeo-"));
        const out = path.join(scratch, `${path.basename(local, ext)}.md`);
        const converted = await convert(env.PROMETEO_PDF2MD, local, out);
        if (!converted.ok) {
          rmSync(scratch, { recursive: true, force: true });
          return refuse(`The ${ext} could not be converted to text: ${converted.error}`);
        }
        spec = { command, args: [out, "--name", path.basename(out), ...topicArgs] };
      } else {
        spec = { command, args: [local, "--name", path.basename(local), ...topicArgs] };
      }
    }
    const route = resolved.route;
    try {
      const result = await enqueue(key, () => runCli(key, spec, route, { ack: false }));
      writeLog({ kind: "tool", command: "ingest", conversation: key, raw: resolved.raw, exit: result.exit, elapsed: Date.now() - started });
      return await finishTool(key, route, result);
    } finally {
      if (scratch) rmSync(scratch, { recursive: true, force: true });
    }
  }

  async function image(toolCtx, params = {}) {
    const started = Date.now();
    const resolved = resolveTool(toolCtx, "image");
    if (!resolved.ok) return refusal(REFUSAL);
    const key = resolved.key;
    const refuse = (reason) => {
      writeLog({ kind: "refuse", command: "image", conversation: key, raw: resolved.raw, exit: null, elapsed: Date.now() - started });
      return refusal(reason, combinedState(key, env));
    };
    const prompt = String(params.prompt ?? "").trim();
    if (!prompt) return refuse("image needs a non-empty prompt describing the visualization.");
    const caption = params.caption != null ? String(params.caption).trim() : "";
    const args = ["-"];
    if (caption) args.push("--caption", caption);
    const route = resolved.route;
    const result = await enqueue(key, () => runCli(key, { command: "image", args, stdin: prompt }, route, { ack: false }));
    writeLog({ kind: "tool", command: "image", conversation: key, raw: resolved.raw, exit: result.exit, elapsed: Date.now() - started });
    return finishTool(key, route, result);
  }

  async function finishTool(key, route, result) {
    if (!result.ok) {
      return { ok: false, sent: [], sent_media: [], state: combinedState(key, env), refused: null, job: null, error: result.error || "Prometeo failed.", reply_with: null };
    }
    const messages = result.messages || [];
    const media = result.media || [];
    await deliver(route, messages, null, result.buttons, media);
    startJobFrom(key, route, result);
    const { known, ...state } = combinedState(key, env);
    return {
      ok: true,
      sent: clipSent(messages),
      sent_media: media.map((m) => ({ path: m.path, caption: m.caption || "" })),
      state,
      refused: null,
      job: state.job,
      reply_with: "NO_REPLY",
    };
  }

  function convert(template, input, output) {
    const [bin, ...rest] = template.trim().split(/\s+/);
    const args = rest.map((part) => part.replaceAll("{in}", input).replaceAll("{out}", output));
    return execFile(bin, args, { env: pickEnv(env), stdin: "", timeoutMs: 10 * 60 * 1000 }).then((result) => {
      const exit = result.exitCode ?? result.exit ?? 0;
      return exit === 0 ? { ok: true } : { ok: false, error: String(result.stderr || `exit ${exit}`).trim().slice(0, 300) };
    });
  }

  function jobRunning(key) {
    const job = running.get(key) || readJob(key, env);
    return job && !job.failed ? job : null;
  }

  function startJobFrom(key, route, result) {
    const job = result?.job;
    if (!job || job.kind !== "map" || running.has(key)) return;
    startMap(key, route, job);
  }

  function startMap(key, route, job) {
    const state = { kind: "map", item_id: job.item_id, done: 0, total: job.total ?? null, started_at: new Date(now()).toISOString(), failed: null };
    running.set(key, state);
    writeJob(key, state, env);
    let halfSent = false;
    writeLog({ kind: "job", command: "map", conversation: key, raw: route, exit: null, elapsed: 0 });
    const run = runCli(key, { command: "map", args: [job.item_id], limitMs: MAP_LIMIT_MS }, route, {
      ack: false,
      forward: false,
      onCount: (done, total) => {
        state.done = done;
        state.total = total;
        writeJob(key, state, env);
        if (!halfSent && total > 20 && done * 2 >= total) {
          halfSent = true;
          send({ ...route, text: `Mapping is halfway: ${done} of ${total} parts.` }).catch(() => {});
        }
      },
    });
    const finished = run.then(async (result) => {
      running.delete(key);
      writeLog({ kind: "job", command: "map", conversation: key, raw: route, exit: result.exit, elapsed: Date.now() - Date.parse(state.started_at) });
      if (result.ok) {
        clearJob(key, env);
        await deliver(route, result.messages, null, result.buttons);
      } else {
        const message = result.error || (result.messages || [])[0] || "Mapping failed.";
        writeJob(key, { ...state, failed: message }, env);
        await deliver(route, [`Mapping stopped: ${message} Confirming the scope again resumes from what was already mapped.`], null, null);
      }
      return result;
    });
    state.promise = finished;
    return finished;
  }

  function runCli(key, spec, route, { ack = true, forward = true, onProgress, onCount } = {}) {
    const bin = env.PROMETEO_BIN || "prometeo";
    const args = ["--conversation", key, "--json", spec.command, ...(spec.args || [])];
    const limitMs = spec.limitMs ?? limitFor(spec.command);
    let ackTimer;
    let limitTimer;
    const run = execFile(bin, args, {
      env: pickEnv(env),
      stdin: spec.stdin ?? "",
      timeoutMs: limitMs,
      onStderrLine: (line) => {
        const parsed = progressLine(line);
        if (!parsed) return;
        clearTimeout(ackTimer);
        if (onCount && parsed.total != null) onCount(parsed.done, parsed.total);
        if (onProgress) onProgress(parsed.text);
        if (forward) send({ ...route, text: parsed.text }).catch(() => {});
      },
    });
    const limited = new Promise((resolve, reject) => {
      limitTimer = setTimeout(() => reject(Object.assign(new Error("job limit"), { killed: true })), limitMs);
    });
    if (ack) {
      ackTimer = setTimeout(() => {
        send({ ...route, text: "Working on it…" }).catch(() => {});
      }, ackAfterMs);
    }
    return Promise.race([run, limited]).then((result) => {
      clearTimeout(ackTimer);
      clearTimeout(limitTimer);
      if (result.killed) return timedOut(route);
      return { ...parseResult(result), route };
    }).catch(() => {
      clearTimeout(ackTimer);
      clearTimeout(limitTimer);
      return timedOut(route);
    });
  }

  async function deliver(route, messages, error, buttons, media = []) {
    const texts = messages && messages.length ? messages : error ? [error] : [];
    const items = Array.isArray(media) ? media.filter((m) => m && m.path) : [];
    for (let index = 0; index < texts.length; index += 1) {
      const last = index === texts.length - 1 && items.length === 0;
      await send({ ...route, text: texts[index], ...presentationFor(last ? buttons : null) });
      writeLog({ kind: "send", command: null, conversation: null, raw: route, exit: null, elapsed: 0 });
    }
    for (let index = 0; index < items.length; index += 1) {
      const last = index === items.length - 1;
      const item = items[index];
      await send({
        ...route,
        text: item.caption ? String(item.caption).slice(0, 900) : "",
        mediaUrl: item.path,
        ...presentationFor(last ? buttons : null),
      });
      writeLog({ kind: "send_media", command: null, conversation: null, raw: route, exit: null, elapsed: 0 });
    }
  }

  function writeLog(entry) {
    if (!appendLog) return;
    appendLog(JSON.stringify({
      time: new Date().toISOString(),
      kind: entry.kind,
      command: entry.command,
      conversation: entry.conversation,
      raw: entry.raw,
      exit: entry.exit,
      elapsed: entry.elapsed,
    }));
  }

  async function morningOnce() {
    const bin = env.PROMETEO_BIN || "prometeo";
    const result = await execFile(bin, ["--json", "morning", "--all"], { env: pickEnv(env), stdin: "", timeoutMs: 5 * 60 * 1000 });
    const lines = String(result.stdout || "").split("\n").filter(Boolean);
    for (const line of lines) {
      const row = JSON.parse(line);
      if (!row.ok || !row.route) continue;
      writeLog({ kind: "morning", command: "morning", conversation: row.conversation, raw: row.route, exit: 0, elapsed: 0 });
      await deliver(row.route, row.messages, null, row.buttons, row.media);
    }
  }

  function gatewayStart() {
    clearRunningJobs(env);
  }

  function readContextState(key) {
    return readState(key, env) || readJob(key, env) ? combinedState(key, env) : null;
  }

  return { handleCommand, handleInteractive, captureInbound, status, event, ingest, image, enqueue, morningOnce, runCli, gatewayStart, readContextState, running };
}

function refusal(reason, state = null) {
  const out = { ok: false, sent: [], state: null, refused: { reason }, job: null, reply_with: null };
  if (state) {
    const { known, ...rest } = state;
    out.state = rest;
    out.refused.phase = rest.focus?.phase ?? null;
    out.refused.allowed = rest.allowed;
    out.job = rest.job;
  }
  return out;
}

function busyText(job) {
  return `Prometeo is already mapping: ${jobText(publicJob(job))}. Scope changes wait until it finishes.`;
}

function timedOut(route) {
  return {
    ok: false,
    exit: 1,
    messages: ["Prometeo stopped that job because it took too long. Nothing was saved."],
    error: "timeout",
    route,
  };
}

function clipSent(messages) {
  const out = [];
  let left = SENT_LIMIT;
  for (const text of messages) {
    if (left <= 0) break;
    out.push(text.length <= left ? text : `${text.slice(0, left - 1)}…`);
    left -= text.length;
  }
  return out;
}

function mediaDir(env) {
  const state = env.OPENCLAW_STATE_DIR || path.join(env.HOME || "", ".openclaw");
  return path.join(state, "media", "inbound");
}

export function allowedPath(source, roots) {
  let real;
  try {
    real = realpathSync(source);
  } catch {
    return null;
  }
  for (const root of roots) {
    let base;
    try {
      base = realpathSync(root);
    } catch {
      continue;
    }
    if (real.startsWith(base + path.sep)) return real;
  }
  return null;
}

function ingestSource(args) {
  const value = (args && args[0] ? String(args[0]) : "").trim();
  return value && value !== ".";
}

export function progressLine(line) {
  try {
    const payload = JSON.parse(line);
    if (payload && typeof payload.progress === "string" && payload.progress.trim()) {
      return {
        text: payload.progress,
        done: Number.isInteger(payload.done) ? payload.done : null,
        total: Number.isInteger(payload.total) ? payload.total : null,
      };
    }
  } catch {
    return null;
  }
  return null;
}

export function progressText(line) {
  return progressLine(line)?.text ?? null;
}

export function limitFor(command) {
  return command === "scope" || command === "map" ? MAP_LIMIT_MS : 5 * 60 * 1000;
}

function parseResult(result) {
  const exit = result.exitCode ?? result.exit ?? 0;
  let payload = null;
  try {
    payload = JSON.parse(String(result.stdout || "").trim());
  } catch {
    payload = null;
  }
  if (!payload) {
    return { ok: false, exit, messages: [], error: String(result.stderr || "prometeo returned no JSON").slice(0, 500) };
  }
  return {
    ok: payload.ok !== false,
    exit,
    messages: payload.messages || [],
    media: payload.media || [],
    buttons: payload.buttons || [],
    error: payload.error,
    job: payload.job || null,
  };
}

export const INTERACTIVE_NAMESPACE = "prometeo";

export const SLASH = {
  scope: "prometeo_scope",
  today: "prometeo_today",
  reply: "prometeo_reply",
  done: "prometeo_done",
  quiz: "prometeo_quiz",
  answer: "prometeo_answer",
  test: "prometeo_test",
  another: "prometeo_another",
  wrap: "prometeo_wrap",
  review: "prometeo_review",
  bites: "prometeo_bites",
  refresh: "prometeo_refresh",
  check: "prometeo_check_my_understanding",
  use: "prometeo_use",
  resume: "prometeo_resume",
  sources: "prometeo_sources",
};

export function presentationFor(buttons) {
  const row = (buttons || []).flatMap((button) => {
    const name = SLASH[button.event];
    if (!name || !button.label) return [];
    const arg = button.arg == null ? "" : String(button.arg);
    const callbackValue = arg ? `${INTERACTIVE_NAMESPACE}:${button.event}:${arg}` : `${INTERACTIVE_NAMESPACE}:${button.event}`;
    if (Buffer.byteLength(callbackValue, "utf8") <= 52) {
      return [{ label: button.label, action: { type: "callback", value: callbackValue } }];
    }
    const command = arg ? `/${name} ${arg}` : `/${name}`;
    return [{ label: button.label, action: { type: "command", command } }];
  });
  if (!row.length) return {};
  return { presentation: { blocks: [{ type: "buttons", buttons: row }] } };
}

function pickEnv(env) {
  const out = {};
  if (env.PATH) out.PATH = env.PATH;
  if (env.HOME) out.HOME = env.HOME;
  if (env.OPENCLAW_STATE_DIR) out.OPENCLAW_STATE_DIR = env.OPENCLAW_STATE_DIR;
  if (env.GEMINI_API_KEY) out.GEMINI_API_KEY = env.GEMINI_API_KEY;
  for (const [key, value] of Object.entries(env)) {
    if (key.startsWith("PROMETEO_") && value != null) out[key] = value;
  }
  return out;
}

function isGroup(resolved, raw) {
  if (resolved.kind === "group" || resolved.kind === "channel") return true;
  const key = raw?.sessionKey || "";
  return key.includes(":group:") || key.includes(":channel:");
}

export const COMMANDS = [
  { name: "prometeo_sessions", command: "sessions", menu: true, args: () => [] },
  { name: "prometeo_today", command: "today", menu: true, args: () => [] },
  { name: "prometeo_pause", command: "pause", menu: true, args: () => [] },
  { name: "prometeo_snooze", command: "snooze", menu: true, args: () => [] },
  { name: "prometeo_ingest", command: "ingest", menu: false, args: (raw) => [raw] },
  { name: "prometeo_topic", command: "topic", menu: false, args: () => ["new", "-"], stdin: true },
  { name: "prometeo_add", command: "add", menu: false, args: (raw) => [raw] },
  { name: "prometeo_sources", command: "sources", menu: false, args: () => [] },
  { name: "prometeo_remove_source", command: "remove-source", menu: false, args: (raw) => [raw] },
  { name: "prometeo_scope", command: "scope", menu: false, args: () => ["-"], stdin: true },
  { name: "prometeo_reply", command: "reply", menu: false, args: () => ["-"], stdin: true },
  { name: "prometeo_done", command: "done", menu: false, args: () => [] },
  { name: "prometeo_quiz", command: "quiz", menu: false, args: () => [] },
  { name: "prometeo_answer", command: "answer", menu: false, args: () => ["-"], stdin: true },
  { name: "prometeo_test", command: "test", menu: false, args: () => [] },
  { name: "prometeo_another", command: "another", menu: false, args: () => [] },
  { name: "prometeo_wrap", command: "wrap", menu: false, args: () => [] },
  { name: "prometeo_review", command: "review", menu: false, args: (raw) => [raw] },
  { name: "prometeo_bites", command: "bites", menu: false, args: () => [] },
  { name: "prometeo_refresh", command: "refresh", menu: false, args: (raw) => (raw ? [raw] : []) },
  { name: "prometeo_check_my_understanding", command: "check", menu: false, args: (raw) => (raw ? [raw] : []) },
  { name: "prometeo_use", command: "use", menu: false, args: (raw) => [raw] },
  { name: "prometeo_stop", command: "stop", menu: false, args: (raw) => (raw === "yes" ? ["yes"] : []) },
  { name: "prometeo_resume", command: "resume", menu: false, args: (raw) => (raw ? [raw] : []) },
  { name: "prometeo_image", command: "image", menu: false, args: () => ["-"], stdin: true },
];
