import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, existsSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { contextBlock } from "../lib/context.js";
import { fromToolContext, resolveConversation, REFUSAL } from "../lib/conversation.js";
import { execClosed } from "../lib/exec.js";
import { createSender, register } from "../lib/plugin.js";
import { createRuntime, limitFor, presentationFor, progressText, STOP_WARNING } from "../lib/run.js";
import { jobPath, readJob, statePath, writeJob } from "../lib/state.js";
import { TOOL_NAMES } from "../lib/tools.js";

const dm = {
  channel: "telegram",
  channelId: "123456789",
  accountId: "default",
  senderId: "123456789",
  sessionKey: "agent:main:telegram:direct:123456789",
};

const group = {
  channel: "telegram",
  channelId: "-1001234567890",
  accountId: "default",
  senderId: "555",
  sessionKey: "agent:main:telegram:group:-1001234567890",
};

const dmTool = {
  sessionKey: "agent:main:telegram:direct:42",
  deliveryContext: { channel: "telegram", to: "telegram:42", accountId: "default" },
  requesterSenderId: "42",
};
const DM_KEY = "telegram:default:42";

const groupTool = {
  sessionKey: "agent:main:telegram:group:-500",
  deliveryContext: { channel: "telegram", to: "telegram:-500", accountId: "default" },
  requesterSenderId: "7",
};
const GROUP_KEY = "telegram:default:-500";

function tempHome() {
  return mkdtempSync(path.join(tmpdir(), "prometeo-plugin-"));
}

function ok(messages, extra = {}) {
  return { stdout: JSON.stringify({ ok: true, messages, buttons: [], state: {}, job: null, ...extra }), exitCode: 0 };
}

function runtime(overrides = {}) {
  const calls = [];
  const sends = [];
  const logs = [];
  const home = overrides.home || tempHome();
  const rt = createRuntime({
    handlerLimitMs: 5000,
    ackAfterMs: 60_000,
    env: { PROMETEO_HOME: home, HOME: home, PROMETEO_BIN: "prometeo" },
    execFile: async (bin, args, opts) => {
      calls.push({ bin, args, stdin: opts.stdin, env: opts.env });
      return ok(["Session: note", "part two"]);
    },
    send: async (message) => {
      sends.push(message);
    },
    appendLog: (line) => logs.push(line),
    ...overrides,
  });
  return { rt, calls, sends, logs, home };
}

function writeState(home, key, focus, allowed = []) {
  const file = statePath(key, { PROMETEO_HOME: home });
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, JSON.stringify({ conversation: key, updated_at: "2026-09-25T09:00:00Z", focus, allowed, others: [] }));
}

const discussing = {
  item_id: "rivers", title: "Rivers", phase: "DISCUSSING", label: "discussing", bite_id: "b1", kind: "diagnostic",
  concept: { concept_key: "sea", title: "Rivers find the sea", principle: "Water runs downhill because of gravity." },
  turns: 0, last_sent: "Rivers find the sea. What would stop one?", probe: null, quiz: null, scope_question: null,
};
const quizzing = {
  ...discussing,
  phase: "QUIZZING",
  label: "quizzing",
  kind: "quiz",
  concept: { concept_key: "sea", title: "Rivers find the sea" },
  quiz: {
    current: 1,
    total: 3,
    question_type: "mcq",
    concept_key: "sea",
    concept_title: "Rivers find the sea",
    prompt: "A dam is built across a river. What happens upstream?",
    choices: ["Water pools upstream", "Water reverses uphill forever", "Gravity stops acting", "The ocean rises instantly"],
  },
};

function later(ms = 20) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

test("a Telegram DM uses to, not channelId", () => {
  const resolved = resolveConversation({
    channel: "telegram",
    channelId: "telegram",
    from: "telegram:111111111",
    to: "telegram:111111111",
    accountId: "default",
    sessionKey: "agent:main:telegram:direct:111111111",
    senderId: "111111111",
    messageThreadId: null,
    chatId: null,
  });
  assert.equal(resolved.ok, true);
  assert.equal(resolved.key, "telegram:default:111111111");
  assert.equal(resolved.route.target, "111111111");
});

test("a Telegram group uses to, not the sender", () => {
  const resolved = resolveConversation({
    channel: "telegram",
    channelId: "telegram",
    from: "telegram:group:-1001234567890",
    to: "telegram:-1001234567890",
    accountId: "default",
    senderId: "555",
    sessionKey: "agent:main:telegram:group:-1001234567890",
  });
  assert.equal(resolved.ok, true);
  assert.equal(resolved.key, "telegram:default:-1001234567890");
  assert.notEqual(resolved.route.target, "555");
});

test("empty stdin is closed so scope does not wait forever", async () => {
  const result = await execClosed("python3", ["-c", "import sys; print(repr(sys.stdin.read()))"], { stdin: "", timeoutMs: 3000 });
  assert.equal(result.exitCode, 0);
  assert.equal(result.stdout, "''\n");
});

test("ingest with no URL does not start the CLI", async () => {
  const { rt, calls } = runtime();
  const reply = await rt.handleCommand(dm, { command: "ingest", args: [""] });
  assert.equal(calls.length, 0);
  assert.match(reply.text, /attached PDF is not read/);
});

test("B8 group key uses the chat id", () => {
  const resolved = resolveConversation(group);
  assert.equal(resolved.ok, true);
  assert.equal(resolved.key, "telegram:default:-1001234567890");
  assert.equal(resolved.route.target, "-1001234567890");
  assert.notEqual(resolved.route.target, group.senderId);
});

test("B9 disagreement refuses and does not start the CLI", async () => {
  const { rt, calls, logs } = runtime();
  const ctx = { ...group, channelId: "999", sessionKey: "agent:main:telegram:group:-1001234567890" };
  const reply = await rt.handleCommand(ctx, { command: "today", args: [] });
  assert.equal(reply.text, REFUSAL);
  assert.equal(calls.length, 0);
  assert.equal(JSON.parse(logs[0]).kind, "refuse");
});

test("B10 explicit session with no chat field is refused", async () => {
  const { rt, calls, logs } = runtime();
  const reply = await rt.handleCommand(
    { channel: "telegram", sessionKey: "agent:main:explicit:11111111-2222-3333-4444-555555555555" },
    { command: "today", args: [] },
  );
  assert.equal(reply.text, REFUSAL);
  assert.equal(calls.length, 0);
  assert.equal(JSON.parse(logs[0]).kind, "refuse");
});

test("B11 forum topic is part of the key and the route", async () => {
  const { rt, sends } = runtime();
  const ctx = { ...group, messageThreadId: 42 };
  const reply = await rt.handleCommand(ctx, { command: "today", args: [] });
  assert.equal(reply.text, "Session: note");
  assert.equal(sends.length, 1);
  assert.equal(sends[0].thread, "42");
  assert.equal(sends[0].target, "-1001234567890");
  const resolved = resolveConversation(ctx);
  assert.equal(resolved.key.endsWith(":t42"), true);
});

test("B12 one conversation runs jobs in arrival order", async () => {
  const order = [];
  let marker = "";
  const { rt } = runtime({
    execFile: (bin, args) => new Promise((resolve) => {
      const command = args[3];
      setTimeout(() => {
        if (command === "today") marker = "first";
        if (command === "pause") order.push(marker);
        order.push(command);
        resolve(ok([command]));
      }, command === "today" ? 40 : 0);
    }),
  });
  const first = rt.handleCommand(dm, { command: "today", args: [] });
  await later(10);
  const second = rt.handleCommand(dm, { command: "pause", args: [] });
  const [a, b] = await Promise.all([first, second]);
  assert.deepEqual(order, ["today", "first", "pause"]);
  assert.equal(a.text, "today");
  assert.equal(b.text, "pause");
});

test("B13 two chats run in parallel and reply on their own routes", async () => {
  const { rt, sends } = runtime({
    execFile: () => new Promise((resolve) => {
      setTimeout(() => resolve(ok(["one", "two"])), 300);
    }),
  });
  const started = Date.now();
  const [dmReply, groupReply] = await Promise.all([
    rt.handleCommand(dm, { command: "today", args: [] }),
    rt.handleCommand(group, { command: "today", args: [] }),
  ]);
  const elapsed = Date.now() - started;
  assert.ok(elapsed < 550, `elapsed ${elapsed}`);
  assert.equal(dmReply.text, "one");
  assert.equal(groupReply.text, "one");
  assert.deepEqual(sends.map((message) => message.target).sort(), ["-1001234567890", "123456789"]);
});

test("B20 a slow job acknowledges, then sends to the route captured at ingress", async () => {
  const sends = [];
  const { rt } = runtime({
    handlerLimitMs: 40,
    send: async (message) => sends.push({ ...message }),
    execFile: () => new Promise((resolve) => {
      setTimeout(() => resolve(ok(["slow"])), 120);
    }),
  });
  const reply = await rt.handleCommand(dm, { command: "today", args: [] });
  assert.equal(reply.text, "Working on it…");
  await rt.handleCommand(group, { command: "pause", args: [] });
  await later(200);
  const slow = sends.find((message) => message.text === "slow");
  assert.ok(slow);
  assert.equal(slow.target, "123456789");
  assert.equal(slow.thread, null);
});

test("progress lines of a command are sent while it runs", async () => {
  assert.equal(progressText('{"progress":"Mapped 2 of 40.","done":2,"total":40}'), "Mapped 2 of 40.");
  assert.equal(progressText("not json"), null);
  const sends = [];
  const { rt } = runtime({
    send: async (message) => sends.push(message.text),
    execFile: async (_bin, _args, opts) => {
      opts.onStderrLine('{"progress":"Resolving the scope."}');
      return ok(["done"]);
    },
  });
  const reply = await rt.handleCommand(dm, { command: "today", args: [] });
  assert.deepEqual(sends, ["Resolving the scope."]);
  assert.equal(reply.text, "done");
});

test("scope and map jobs are allowed 60 minutes", () => {
  assert.equal(limitFor("scope"), 60 * 60 * 1000);
  assert.equal(limitFor("map"), 60 * 60 * 1000);
  assert.equal(limitFor("today"), 5 * 60 * 1000);
});

test("scope buttons use interactive callbacks, not slash text", () => {
  const presentation = presentationFor([
    { label: "Whole document", event: "scope", arg: "whole" },
    { label: "A subset", event: "scope", arg: "subset" },
  ]).presentation;
  assert.deepEqual(presentation.blocks[0].buttons, [
    { label: "Whole document", action: { type: "callback", value: "prometeo:scope:whole" } },
    { label: "A subset", action: { type: "callback", value: "prometeo:scope:subset" } },
  ]);
});

test("B21 a command log line has the key and raw fields and no message text", async () => {
  const { rt, logs } = runtime();
  await rt.handleCommand({ ...dm, args: "" }, { command: "scope", args: ["-"], stdin: "secret focus words" });
  const line = JSON.parse(logs[0]);
  assert.equal(line.kind, "command");
  assert.equal(line.conversation, "telegram:default:123456789");
  assert.equal(line.raw.channelId, "123456789");
  assert.equal(line.raw.senderId, "123456789");
  assert.equal(line.raw.sessionKey, dm.sessionKey);
  assert.equal(JSON.stringify(logs).includes("secret focus words"), false);
});

test("C1 a tool context resolves to the chat key and route", () => {
  const resolved = resolveConversation(fromToolContext(dmTool));
  assert.equal(resolved.ok, true);
  assert.equal(resolved.key, DM_KEY);
  assert.equal(resolved.route.target, "42");
});

test("C2 a disagreeing or explicit tool context is refused without the CLI", async () => {
  const { rt, calls, logs } = runtime();
  const disagree = { ...dmTool, deliveryContext: { channel: "telegram", to: "telegram:43" } };
  const explicit = { sessionKey: "agent:main:explicit:abc", messageChannel: "telegram" };
  for (const ctx of [disagree, explicit]) {
    const result = await rt.event(ctx, { event: "today" });
    assert.equal(result.ok, false);
    assert.equal(result.refused.reason, REFUSAL);
  }
  assert.equal(calls.length, 0);
  assert.equal(logs.every((line) => JSON.parse(line).kind === "refuse"), true);
});

test("C3 answer outside an open check is refused with phase and allowed", async () => {
  const { rt, calls, sends, home } = runtime();
  writeState(home, DM_KEY, discussing, ["reply", "test", "today", "pause", "snooze", "stop"]);
  rt.captureInbound(fromToolContext(dmTool), { content: "the dam floods the valley", senderId: "42" });
  const result = await rt.event(dmTool, { event: "answer" });
  assert.equal(result.ok, false);
  assert.equal(result.refused.phase, "DISCUSSING");
  assert.deepEqual(result.refused.allowed, ["reply", "test", "today", "pause", "snooze", "stop"]);
  assert.equal(result.reply_with, null);
  assert.equal(calls.length, 0);
  assert.equal(sends.length, 0);
});

test("C4 and C5 reply sends the captured message once", async () => {
  const { rt, calls, home } = runtime();
  writeState(home, DM_KEY, discussing, ["reply", "test"]);
  rt.captureInbound(fromToolContext(dmTool), { messageId: "m1", content: "why  does gravity matter?\n", senderId: "42" });
  const first = await rt.event(dmTool, { event: "reply", text: "agent paraphrase is ignored" });
  assert.equal(first.ok, true);
  assert.deepEqual(calls[0].args, ["--conversation", DM_KEY, "--json", "reply", "-"]);
  assert.equal(calls[0].stdin, "why  does gravity matter?\n");
  const second = await rt.event(dmTool, { event: "reply" });
  assert.equal(second.ok, false);
  assert.match(second.refused.reason, /No learner message to send/);
  assert.equal(calls.length, 1);
});

test("answer in an open quiz runs answer with the raw message", async () => {
  const { rt, calls, home } = runtime();
  writeState(home, DM_KEY, quizzing, ["answer", "today"]);
  rt.captureInbound(fromToolContext(dmTool), { content: "A", senderId: "42" });
  const result = await rt.event(dmTool, { event: "answer" });
  assert.equal(result.ok, true);
  assert.equal(calls[0].args[3], "answer");
  assert.equal(calls[0].stdin, "A");
  const refused = await rt.event(dmTool, { event: "reply" });
  assert.equal(refused.ok, false);
  assert.match(refused.refused.reason, /quiz question is open/);
});

test("a message captured by one plugin instance is sent by another, once", async () => {
  const home = tempHome();
  const env = { PROMETEO_HOME: home, HOME: home };
  const hooks = {};
  const deps = (calls) => ({ env, execFile: async (_b, args, opts) => { calls.push({ args, stdin: opts.stdin }); return ok(["graded"]); }, send: async () => {}, appendLog: () => {} });
  register({ registerCommand() {}, registerTool() {}, on: (name, handler) => { hooks[name] = handler; } }, deps([]));
  let tools = null;
  const calls = [];
  register({ registerCommand() {}, registerTool: (factory) => { tools = factory; }, on() {} }, deps(calls));
  writeState(home, DM_KEY, quizzing, ["answer"]);
  hooks.message_received(
    { content: "B", messageId: "5", senderId: "42" },
    { channelId: "telegram", conversationId: "telegram:42", accountId: "default", sessionKey: "agent:main:telegram:direct:42" },
  );
  const event = tools(dmTool).find((tool) => tool.name === "prometeo_event");
  const first = JSON.parse((await event.execute("c1", { event: "answer" })).content[0].text);
  assert.equal(first.ok, true);
  assert.equal(calls[0].stdin, "B");
  const second = JSON.parse((await event.execute("c2", { event: "answer" })).content[0].text);
  assert.match(second.refused.reason, /No learner message/);
});

test("the DISCUSSING block steers discussion to reply and finishing to done", () => {
  const block = contextBlock({ focus: discussing, allowed: ["reply", "done"], others: [], job: null });
  assert.match(block, /call done to save it for tomorrow's quiz/);
  assert.equal(contextBlock({ focus: quizzing, allowed: ["answer"], others: [], job: null }).includes("call done"), false);
});

test("a stale or slash inbound message is not sent", async () => {
  let clock = 1_000_000;
  const { rt, calls, home } = runtime({ now: () => clock });
  writeState(home, DM_KEY, discussing, ["reply"]);
  rt.captureInbound(fromToolContext(dmTool), { content: "an old question", senderId: "42" });
  clock += 16 * 60 * 1000;
  assert.equal((await rt.event(dmTool, { event: "reply" })).ok, false);
  rt.captureInbound(fromToolContext(dmTool), { content: "/prometeo_done", senderId: "42" });
  assert.equal((await rt.event(dmTool, { event: "reply" })).ok, false);
  assert.equal(calls.length, 0);
});

test("C6 in a group another member's message is never graded", async () => {
  const { rt, calls, home } = runtime();
  writeState(home, GROUP_KEY, quizzing, ["answer"]);
  rt.captureInbound(fromToolContext(groupTool), { content: "A", senderId: "8" });
  const result = await rt.event(groupTool, { event: "answer" });
  assert.equal(result.ok, false);
  assert.equal(calls.length, 0);
  rt.captureInbound(fromToolContext(groupTool), { content: "A", senderId: "7" });
  assert.equal((await rt.event(groupTool, { event: "answer" })).ok, true);
});

test("C7 an event delivers to the captured route and reports what it sent", async () => {
  const { rt, sends, home } = runtime({
    execFile: async () => {
      writeState(home, DM_KEY, quizzing, ["answer"]);
      return ok(["Quick review — 3 questions.", "Question 1 of 3"], {
        buttons: [
          { label: "A", event: "answer", arg: "A" },
          { label: "B", event: "answer", arg: "B" },
        ],
      });
    },
  });
  writeState(home, DM_KEY, discussing, ["done"]);
  const result = await rt.event(dmTool, { event: "quiz" });
  assert.equal(result.ok, true);
  assert.equal(result.reply_with, "NO_REPLY");
  assert.deepEqual(result.sent, ["Quick review — 3 questions.", "Question 1 of 3"]);
  assert.equal(result.state.focus.phase, "QUIZZING");
  assert.equal(result.refused, null);
  assert.deepEqual(sends.map((message) => [message.target, message.text]), [["42", "Quick review — 3 questions."], ["42", "Question 1 of 3"]]);
  assert.equal(sends[0].presentation, undefined);
  assert.deepEqual(sends[1].presentation.blocks[0].buttons.map((b) => b.action), [
    { type: "callback", value: "prometeo:answer:A" },
    { type: "callback", value: "prometeo:answer:B" },
  ]);
});

test("C8 the context block has the quiz question and choices, never correct answers", () => {
  const block = contextBlock({ focus: quizzing, allowed: ["answer", "today"], others: [], job: null });
  assert.match(block, /^\[Prometeo\] Focused: Rivers \(rivers\) · quizzing · spaced quiz/);
  assert.match(block, /Active quiz \(1 of 3 · MCQ\): A dam is built across a river\. What happens upstream\?/);
  assert.match(block, /Choices: A\) Water pools upstream/);
  assert.match(block, /Allowed now: answer, today/);
  assert.match(block, /Never hint at or reveal the answer/);
  assert.ok(block.length <= 2_500);
  const long = contextBlock({ focus: { ...discussing, last_sent: "x".repeat(9_000) }, allowed: [], others: Array.from({ length: 80 }, (_, i) => ({ item_id: `i${i}`, title: `Title ${i}`, label: "syllabus active", due: 1 })), job: null });
  assert.ok(long.length <= 2_500);
});

test("C9 before_prompt_build adds nothing without state and never starts Python", async () => {
  const hooks = {};
  const calls = [];
  const home = tempHome();
  register(
    { registerCommand() {}, registerTool() {}, on: (name, handler) => { hooks[name] = handler; } },
    { env: { PROMETEO_HOME: home, HOME: home }, execFile: async () => { calls.push(1); return ok([]); }, send: async () => {}, appendLog: () => {} },
  );
  const agentCtx = { channel: "telegram", chatId: "telegram:42", sessionKey: "agent:main:telegram:direct:42" };
  assert.equal(hooks.before_prompt_build({ prompt: "hi", messages: [] }, agentCtx), undefined);
  writeState(home, DM_KEY, quizzing, ["answer"]);
  const added = hooks.before_prompt_build({ prompt: "hi", messages: [] }, agentCtx);
  assert.match(added.prependContext, /quizzing/);
  assert.equal(hooks.before_prompt_build({}, { sessionKey: "agent:main:explicit:x" }), undefined);
  assert.equal(calls.length, 0);
});

test("quiz and bite inline buttons map to interactive callbacks", () => {
  const mcq = presentationFor([
    { label: "A", event: "answer", arg: "A" },
    { label: "B", event: "answer", arg: "B" },
  ]);
  assert.deepEqual(mcq.presentation.blocks[0].buttons.map((b) => b.action), [
    { type: "callback", value: "prometeo:answer:A" },
    { type: "callback", value: "prometeo:answer:B" },
  ]);
  const bite = presentationFor([
    { label: "Go deeper", event: "reply", arg: "go deeper" },
    { label: "Done", event: "done" },
  ]);
  assert.deepEqual(bite.presentation.blocks[0].buttons.map((b) => b.action), [
    { type: "callback", value: "prometeo:reply:go deeper" },
    { type: "callback", value: "prometeo:done" },
  ]);
});

test("message_received feeds the reply tool through the registered hooks", async () => {
  const hooks = {};
  let tools = null;
  const calls = [];
  const home = tempHome();
  register(
    { registerCommand() {}, registerTool: (factory, opts) => { tools = { factory, opts }; }, on: (name, handler) => { hooks[name] = handler; } },
    { env: { PROMETEO_HOME: home, HOME: home }, execFile: async (_b, args, opts) => { calls.push({ args, stdin: opts.stdin }); return ok(["coach says"]); }, send: async () => {}, appendLog: () => {} },
  );
  assert.deepEqual(tools.opts.names, TOOL_NAMES);
  writeState(home, DM_KEY, discussing, ["reply"]);
  hooks.message_received(
    { content: "what if the river is underground?", messageId: "9", senderId: "42" },
    { channelId: "telegram", conversationId: "telegram:42", accountId: "default", sessionKey: "agent:main:telegram:direct:42" },
  );
  const byName = Object.fromEntries(tools.factory(dmTool).map((tool) => [tool.name, tool]));
  assert.deepEqual(Object.keys(byName).sort(), [...TOOL_NAMES].sort());
  const out = await byName.prometeo_event.execute("call1", { event: "reply" });
  const payload = JSON.parse(out.content[0].text);
  assert.equal(payload.reply_with, "NO_REPLY");
  assert.equal(calls[0].stdin, "what if the river is underground?");
  const status = JSON.parse((await byName.prometeo_status.execute("call2", {})).content[0].text);
  assert.equal(status.conversation, DM_KEY);
  assert.equal(status.focus.phase, "DISCUSSING");
  assert.equal(calls.length, 1);
});

function mapFake(home, { release, fail = false } = {}) {
  const calls = [];
  const execFile = async (_bin, args, opts) => {
    calls.push({ args, stdin: opts.stdin });
    const command = args[3];
    if (command === "scope") {
      return ok(["Scope confirmed. Mapping 40 parts in the background."], { job: { kind: "map", item_id: "rivers", total: 40 } });
    }
    if (command === "map") {
      opts.onStderrLine('{"progress":"Mapping started. 40 parts.","done":0,"total":40}');
      opts.onStderrLine('{"progress":"Mapped 12 of 40.","done":12,"total":40}');
      await release;
      opts.onStderrLine('{"progress":"Mapped 20 of 40.","done":20,"total":40}');
      if (fail) return { stdout: JSON.stringify({ ok: false, messages: [], error: "model timed out" }), exitCode: 1 };
      return ok(["Mapped 9 concepts."]);
    }
    return ok([command]);
  };
  return { calls, execFile };
}

test("C10 and C11 scope returns at once, maps in the background, refuses a second scope", async () => {
  const home = tempHome();
  let open;
  const release = new Promise((resolve) => { open = resolve; });
  const fake = mapFake(home, { release });
  const { rt, sends } = runtime({ home, execFile: fake.execFile });
  const started = Date.now();
  const result = await rt.event(dmTool, { event: "scope", text: "yes" });
  assert.ok(Date.now() - started < 5_000);
  assert.deepEqual(fake.calls[0].args, ["--conversation", DM_KEY, "--json", "scope", "-", "--defer-map"]);
  assert.equal(fake.calls[0].stdin, "yes");
  assert.equal(result.job.item_id, "rivers");
  assert.deepEqual(fake.calls[1].args, ["--conversation", DM_KEY, "--json", "map", "rivers"]);
  await later();
  assert.equal(readJob(DM_KEY, { PROMETEO_HOME: home }).done, 12);
  assert.equal((await rt.status(dmTool)).job.done, 12);
  const second = await rt.event(dmTool, { event: "scope", text: "yes" });
  assert.equal(second.ok, false);
  assert.match(second.refused.reason, /already mapping: mapping rivers, 12 of 40/);
  const viaCommand = await rt.handleCommand({ ...dm, sessionKey: "agent:main:telegram:direct:42", channelId: "42" }, { command: "scope", args: ["-"], stdin: "yes" });
  assert.match(viaCommand.text, /already mapping/);
  const paused = await rt.event(dmTool, { event: "pause" });
  assert.equal(paused.ok, true);
  open();
  await rt.running.get(DM_KEY).promise;
  assert.equal(fake.calls.filter((call) => call.args[3] === "map").length, 1);
  assert.equal(existsSync(jobPath(DM_KEY, { PROMETEO_HOME: home })), false);
  const texts = sends.map((message) => message.text);
  assert.ok(texts.includes("Mapping is halfway: 20 of 40 parts."));
  assert.equal(texts.at(-1), "Mapped 9 concepts.");
  assert.equal(texts.some((text) => text.startsWith("Mapped 12")), false);
  assert.equal(sends.at(-1).target, "42");
});

test("a failed map keeps the failure marker and says how to resume", async () => {
  const home = tempHome();
  const fake = mapFake(home, { release: Promise.resolve(), fail: true });
  const { rt, sends } = runtime({ home, execFile: fake.execFile });
  await rt.event(dmTool, { event: "scope", text: "whole" });
  await rt.running.get(DM_KEY).promise;
  const job = readJob(DM_KEY, { PROMETEO_HOME: home });
  assert.equal(job.failed, "model timed out");
  assert.match(sends.at(-1).text, /Mapping stopped: model timed out/);
  assert.match(contextBlock({ focus: null, allowed: [], others: [], job }), /mapping rivers failed/);
  const retry = await rt.event(dmTool, { event: "scope", text: "yes" });
  assert.equal(retry.ok, true);
});

test("gateway start clears running markers and keeps failed ones", () => {
  const home = tempHome();
  const env = { PROMETEO_HOME: home };
  writeJob(DM_KEY, { kind: "map", item_id: "a", done: 3, total: 9, failed: null }, env);
  writeJob(GROUP_KEY, { kind: "map", item_id: "b", done: 3, total: 9, failed: "boom" }, env);
  const { rt } = runtime({ home });
  rt.gatewayStart();
  assert.equal(readJob(DM_KEY, env), null);
  assert.equal(readJob(GROUP_KEY, env).failed, "boom");
});

test("C12 stop without confirm returns the warning and runs nothing", async () => {
  const { rt, calls } = runtime();
  const result = await rt.event(dmTool, { event: "stop" });
  assert.equal(result.ok, false);
  assert.match(result.refused.reason, /Stop programmed learning/);
  assert.equal(calls.length, 0);
  const confirmed = await rt.event(dmTool, { event: "stop", confirm: true });
  assert.equal(confirmed.ok, true);
  assert.deepEqual(calls[0].args.slice(3), ["stop"]);
});

test("C13 ingest reads only attachments and the workspace", async () => {
  const home = tempHome();
  const media = path.join(home, ".openclaw", "media", "inbound");
  const workspace = path.join(home, "workspace");
  mkdirSync(media, { recursive: true });
  mkdirSync(workspace, { recursive: true });
  const outside = path.join(home, "secret.md");
  writeFileSync(outside, "# secret");
  writeFileSync(path.join(media, "notes.md"), "# notes");
  writeFileSync(path.join(workspace, "book.pdf"), "%PDF");
  const { rt, calls } = runtime({ home });
  const ctx = { ...dmTool, workspaceDir: workspace };
  const refused = await rt.ingest(ctx, { source: outside });
  assert.equal(refused.ok, false);
  assert.match(refused.refused.reason, /outside/);
  const sneaky = await rt.ingest(ctx, { source: path.join(media, "..", "..", "..", "secret.md") });
  assert.equal(sneaky.ok, false);
  assert.equal(calls.length, 0);
  const accepted = await rt.ingest(ctx, { source: path.join(media, "notes.md") });
  assert.equal(accepted.ok, true);
  assert.deepEqual(calls[0].args.slice(3), ["ingest", path.join(media, "notes.md"), "--name", "notes.md"]);
  const pdf = await rt.ingest(ctx, { source: path.join(workspace, "book.pdf") });
  assert.match(pdf.refused.reason, /PROMETEO_PDF2MD is not set/);
  const url = await rt.ingest(ctx, { source: "https://example.org/a.md" });
  assert.equal(url.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["ingest", "https://example.org/a.md"]);
});

test("a PDF is converted with PROMETEO_PDF2MD, then ingested as markdown", async () => {
  const home = tempHome();
  const workspace = path.join(home, "workspace");
  mkdirSync(workspace, { recursive: true });
  writeFileSync(path.join(workspace, "Alpamayo R1.pdf"), "%PDF");
  const calls = [];
  const { rt } = runtime({
    home,
    env: { PROMETEO_HOME: home, HOME: home, PROMETEO_BIN: "prometeo", PROMETEO_PDF2MD: "/opt/pdf2md.sh {in} {out}" },
    execFile: async (bin, args) => {
      calls.push({ bin, args });
      if (bin === "/opt/pdf2md.sh") {
        writeFileSync(args[1], "# converted");
        return { stdout: "", stderr: "", exitCode: 0 };
      }
      assert.equal(readFileSync(args[4], "utf8"), "# converted");
      return ok(["Session: alpamayo r1"]);
    },
  });
  const result = await rt.ingest({ ...dmTool, workspaceDir: workspace }, { source: path.join(workspace, "Alpamayo R1.pdf") });
  assert.equal(result.ok, true);
  assert.equal(calls[0].args[0], path.join(workspace, "Alpamayo R1.pdf"));
  assert.deepEqual(calls[1].args.slice(5), ["--name", "Alpamayo R1.md"]);
  assert.equal(existsSync(calls[0].args[1]), false);
});

test("C15 slash commands keep their CLI calls", async () => {
  const commands = {};
  const calls = [];
  const home = tempHome();
  register(
    { registerCommand: (spec) => { commands[spec.name] = spec; }, registerTool() {}, on() {} },
    { env: { PROMETEO_HOME: home, HOME: home }, execFile: async (_b, args, opts) => { calls.push({ args: args.slice(3), stdin: opts.stdin }); return ok(["ok"]); }, send: async () => {}, appendLog: () => {} },
  );
  const run = async (name, args = "") => {
    calls.length = 0;
    const reply = await commands[name].handler({ ...dm, args });
    return { reply, call: calls[0] };
  };
  assert.deepEqual((await run("prometeo_today")).call.args, ["today"]);
  assert.deepEqual((await run("prometeo_sessions")).call.args, ["sessions"]);
  assert.deepEqual((await run("prometeo_pause")).call.args, ["pause"]);
  assert.deepEqual((await run("prometeo_snooze")).call.args, ["snooze"]);
  assert.deepEqual((await run("prometeo_test")).call.args, ["test"]);
  assert.deepEqual((await run("prometeo_another")).call.args, ["another"]);
  assert.deepEqual((await run("prometeo_wrap")).call.args, ["wrap"]);
  assert.deepEqual((await run("prometeo_review", "sea")).call.args, ["review", "sea"]);
  assert.deepEqual((await run("prometeo_use", "rivers")).call.args, ["use", "rivers"]);
  assert.deepEqual((await run("prometeo_resume")).call.args, ["sessions", "--stopped"]);
  assert.deepEqual((await run("prometeo_resume", "rivers")).call.args, ["resume", "rivers"]);
  assert.deepEqual((await run("prometeo_ingest", "https://x.org/a.md")).call.args, ["ingest", "https://x.org/a.md"]);
  const scope = await run("prometeo_scope", "chapter 2");
  assert.deepEqual(scope.call, { args: ["scope", "-", "--defer-map"], stdin: "chapter 2" });
  const warn = await run("prometeo_stop");
  assert.equal(warn.reply.text, STOP_WARNING);
  assert.equal(warn.call, undefined);
  assert.deepEqual((await run("prometeo_stop", "yes")).call.args, ["stop"]);
  assert.deepEqual((await run("prometeo_topic", "RLHF Study")).call, { args: ["topic", "new", "-"], stdin: "RLHF Study" });
  assert.deepEqual((await run("prometeo_topic")).call.args, ["sessions"]);
  assert.deepEqual((await run("prometeo_add", "https://x.org/b.md")).call.args, ["add", "https://x.org/b.md"]);
  assert.deepEqual((await run("prometeo_sources")).call.args, ["sources"]);
  assert.deepEqual((await run("prometeo_remove_source", "s2")).call.args, ["remove-source", "s2"]);
});

test("multi-source topic tools: topic_new, sources, remove_source, and ingest into topic", async () => {
  const home = tempHome();
  const workspace = path.join(home, "workspace");
  mkdirSync(workspace, { recursive: true });
  writeFileSync(path.join(workspace, "p2.md"), "# Paper 2");
  const { rt, calls } = runtime({ home });
  const ctx = { ...dmTool, workspaceDir: workspace };

  const created = await rt.event(ctx, { event: "topic_new", text: "Post-Training RL" });
  assert.equal(created.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["topic", "new", "-"]);
  assert.equal(calls.at(-1).stdin, "Post-Training RL");

  const addedCurrent = await rt.ingest(ctx, { source: path.join(workspace, "p2.md"), topic: "current" });
  assert.equal(addedCurrent.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["add", path.join(workspace, "p2.md"), "--name", "p2.md"]);

  const addedNamed = await rt.ingest(ctx, { source: "https://example.org/p3.md", topic: "post_training_rl" });
  assert.equal(addedNamed.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["add", "https://example.org/p3.md", "--topic", "post_training_rl"]);

  const listed = await rt.event(ctx, { event: "sources" });
  assert.equal(listed.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["sources"]);

  const removed = await rt.event(ctx, { event: "remove_source", arg: "s2" });
  assert.equal(removed.ok, true);
  assert.deepEqual(calls.at(-1).args.slice(3), ["remove-source", "s2"]);
});

test("contextBlock lists sources for multi-source and empty topics", () => {
  const block = contextBlock({
    focus: {
      ...discussing,
      sources: [
        { source_id: "s1", title: "Attention Is All You Need", sections: 18, scoped: true },
        { source_id: "s2", title: "FlashAttention", sections: 7, scoped: false },
      ],
    },
    allowed: ["reply", "done"],
    others: [],
  });
  assert.match(block, /Sources \(2\): \[s1\] Attention Is All You Need; \[s2\] FlashAttention \(unscoped\)/);
});

test("interactive Telegram callback buttons execute Prometeo directly and bypass LLM", async () => {
  let interactive = null;
  const calls = [];
  const sends = [];
  let cleared = 0;
  const home = tempHome();
  register(
    {
      registerCommand() {},
      registerTool() {},
      registerInteractiveHandler: (reg) => { interactive = reg; },
      on() {},
    },
    {
      env: { PROMETEO_HOME: home, HOME: home },
      execFile: async (_b, args, opts) => {
        calls.push({ args: args.slice(3), stdin: opts.stdin });
        return ok(
          ["Correct!", "Question 2/4: Next question?"],
          { buttons: [{ label: "A", event: "answer", arg: "A" }] },
        );
      },
      send: async (msg) => { sends.push(msg); },
      appendLog: () => {},
    },
  );
  assert.equal(interactive.channel, "telegram");
  assert.equal(interactive.namespace, "prometeo");

  const res = await interactive.handler({
    channel: "telegram",
    conversationId: "7908988435",
    accountId: "default",
    senderId: "7908988435",
    auth: { isAuthorizedSender: true },
    callback: { data: "prometeo:answer:D", namespace: "prometeo", payload: "answer:D" },
    clearButtons: async () => { cleared += 1; },
  });
  assert.deepEqual(res, { handled: true });
  assert.equal(cleared, 1);
  assert.deepEqual(calls[0], { args: ["answer", "-"], stdin: "D" });
  assert.equal(sends.length, 2);
  assert.equal(sends[0].text, "Correct!");
  assert.equal(sends[0].presentation, undefined);
  assert.equal(sends[1].text, "Question 2/4: Next question?");
  assert.deepEqual(sends[1].presentation.blocks[0].buttons[0].action, { type: "callback", value: "prometeo:answer:A" });
});

test("createSender uses in-process outbound adapter when available and falls back on error", async () => {
  const sentPayloads = [];
  const fallbackCalls = [];
  const sender = createSender(
    {
      config: { channels: {} },
      runtime: {
        channel: {
          outbound: {
            loadAdapter: async (channel) => {
              assert.equal(channel, "telegram");
              return {
                sendPayload: async (args) => { sentPayloads.push(args); },
              };
            },
          },
        },
      },
    },
    async (msg) => { fallbackCalls.push(msg); },
  );
  await sender({
    channel: "telegram",
    target: "7908988435",
    account: "default",
    text: "Hello",
    presentation: { blocks: [] },
  });
  assert.equal(sentPayloads.length, 1);
  assert.equal(sentPayloads[0].to, "telegram:7908988435");
  assert.deepEqual(sentPayloads[0].payload, { text: "Hello", presentation: { blocks: [] } });
  assert.equal(fallbackCalls.length, 0);

  const failingSender = createSender(
    {
      config: {},
      runtime: {
        channel: {
          outbound: {
            loadAdapter: async () => { throw new Error("boom"); },
          },
        },
      },
    },
    async (msg) => { fallbackCalls.push(msg); },
  );
  await failingSender({ channel: "telegram", target: "42", text: "Fallback" });
  assert.equal(fallbackCalls.length, 1);
  assert.equal(fallbackCalls[0].text, "Fallback");
});

test("learning bite with generated media delivers text first, then image with buttons", async () => {
  const { rt, sends, home } = runtime({
    execFile: async () => {
      writeState(home, DM_KEY, discussing, ["reply", "done"]);
      return ok(["Session: Rivers\nWater runs downhill."], {
        media: [{ path: "/tmp/diagram.jpg", caption: "Gravity pulls water downhill.", mime_type: "image/jpeg" }],
        buttons: [
          { label: "Go deeper", event: "reply", arg: "go deeper" },
          { label: "Done", event: "done" },
        ],
      });
    },
  });
  const res = await rt.event(dmTool, { event: "today" });
  assert.equal(res.ok, true);
  assert.equal(res.reply_with, "NO_REPLY");
  assert.deepEqual(res.sent_media, [{ path: "/tmp/diagram.jpg", caption: "Gravity pulls water downhill." }]);
  assert.equal(sends.length, 2);
  assert.equal(sends[0].text, "Session: Rivers\nWater runs downhill.");
  assert.equal(sends[0].mediaUrl, undefined);
  assert.equal(sends[0].presentation, undefined);
  assert.equal(sends[1].mediaUrl, "/tmp/diagram.jpg");
  assert.equal(sends[1].text, "Gravity pulls water downhill.");
  assert.deepEqual(sends[1].presentation.blocks[0].buttons.map((b) => b.label), ["Go deeper", "Done"]);
});

test("slash command with media delivers text then image and returns empty object", async () => {
  const { rt, sends } = runtime({
    execFile: async () => ok(["Lesson text"], {
      media: [{ path: "/tmp/bite.jpg", caption: "Lesson visual", mime_type: "image/jpeg" }],
      buttons: [{ label: "Done", event: "done" }],
    }),
  });
  const reply = await rt.handleCommand(dm, { command: "today", args: [] });
  assert.deepEqual(reply, {});
  assert.equal(sends.length, 2);
  assert.equal(sends[0].text, "Lesson text");
  assert.equal(sends[0].mediaUrl, undefined);
  assert.equal(sends[1].mediaUrl, "/tmp/bite.jpg");
  assert.equal(sends[1].text, "Lesson visual");
});

test("prometeo_image tool validates prompt, invokes CLI image, and delivers media", async () => {
  const { rt, calls, sends } = runtime({
    execFile: async (bin, args, opts) => {
      calls.push({ bin, args, stdin: opts.stdin, env: opts.env });
      return ok([], { media: [{ path: "/tmp/custom.jpg", caption: "Attention matrix", mime_type: "image/jpeg" }] });
    },
    env: { PROMETEO_HOME: tempHome(), HOME: "/tmp", PROMETEO_BIN: "prometeo", GEMINI_API_KEY: "secret-key" },
  });
  const refused = await rt.image(dmTool, { prompt: "   " });
  assert.equal(refused.ok, false);
  assert.match(refused.refused.reason, /non-empty prompt/);

  const res = await rt.image(dmTool, { prompt: "Clean diagram of Q K V attention", caption: "Attention matrix" });
  assert.equal(res.ok, true);
  assert.equal(res.reply_with, "NO_REPLY");
  assert.deepEqual(calls[0].args.slice(3), ["image", "-", "--caption", "Attention matrix"]);
  assert.equal(calls[0].stdin, "Clean diagram of Q K V attention");
  assert.equal(calls[0].env.GEMINI_API_KEY, "secret-key");
  assert.equal(sends.length, 1);
  assert.equal(sends[0].mediaUrl, "/tmp/custom.jpg");
  assert.equal(sends[0].text, "Attention matrix");
});

test("createSender passes mediaUrl and mediaLocalRoots to sendPayload", async () => {
  const sentPayloads = [];
  const sender = createSender({
    config: {},
    runtime: {
      channel: {
        outbound: {
          loadAdapter: async () => ({
            sendPayload: async (args) => { sentPayloads.push(args); },
          }),
        },
      },
    },
  });
  await sender({
    channel: "telegram",
    target: "7908988435",
    account: "default",
    text: "Diagram caption",
    mediaUrl: "/home/oraclaw/.openclaw/media/prometeo/test.jpg",
    presentation: { blocks: [] },
  });
  assert.equal(sentPayloads.length, 1);
  assert.equal(sentPayloads[0].payload.mediaUrl, "/home/oraclaw/.openclaw/media/prometeo/test.jpg");
  assert.equal(sentPayloads[0].payload.text, "Diagram caption");
  assert.deepEqual(sentPayloads[0].mediaLocalRoots, ["/home/oraclaw/.openclaw/media/prometeo"]);
});

test("slash commands /prometeo_bites, /prometeo_refresh, and /prometeo_check_my_understanding", async () => {
  const calls = [];
  const commands = {};
  register(
    {
      registerCommand: (spec) => { commands[spec.name] = spec; },
      registerTool() {},
      on() {},
    },
    {
      env: { PROMETEO_HOME: tempHome(), HOME: "/tmp", PROMETEO_BIN: "prometeo" },
      execFile: async (bin, args, opts) => {
        calls.push({ args, stdin: opts.stdin });
        return ok(["ok"]);
      },
      send: async () => {},
      appendLog: () => {},
    },
  );
  assert.equal(commands.prometeo_bites.acceptsArgs, false);
  assert.equal(commands.prometeo_refresh.acceptsArgs, true);
  assert.equal(commands.prometeo_check_my_understanding.acceptsArgs, true);

  await commands.prometeo_bites.handler({ ...dm, commandBody: "/prometeo_bites" });
  await commands.prometeo_refresh.handler({ ...dm, commandBody: "/prometeo_refresh b2" });
  await commands.prometeo_check_my_understanding.handler({ ...dm, commandBody: "/prometeo_check_my_understanding b2" });
  await commands.prometeo_check_my_understanding.handler({
    ...dm,
    commandBody: "/prometeo_check_my_understanding b2 LoRA trains low-rank adapters.",
  });

  assert.deepEqual(calls[0].args.slice(3), ["bites"]);
  assert.deepEqual(calls[1].args.slice(3), ["refresh", "b2"]);
  assert.deepEqual(calls[2].args.slice(3), ["check", "b2"]);
  assert.equal(calls[2].stdin, "");
  assert.deepEqual(calls[3].args.slice(3), ["check", "b2", "-"]);
  assert.equal(calls[3].stdin, "LoRA trains low-rank adapters.");
});

test("prometeo_event routes bites, refresh, check, and check_answer (voice transcript & raw fallback)", async () => {
  const { rt, calls, home } = runtime();
  const checking = {
    item_id: "llm_notes",
    title: "LLM Notes",
    phase: "CHECKING",
    label: "checking",
    bite_id: "chk1",
    kind: "check",
    concept: { concept_key: "lora_adapters", sub_id: "b1", title: "LoRA", principle: "Low-rank adapters.", key_terms: ["LoRA", "rank r"] },
    check: { sub_id: "b1", concept_key: "lora_adapters", title: "LoRA", principle: "Low-rank adapters.", key_terms: ["LoRA", "rank r"], supporting_context: ["Zero latency merge."] },
    turns: 0,
    last_sent: "Understanding check · [b1] LoRA",
    probe: null,
    quiz: null,
    scope_question: null,
  };
  writeState(home, DM_KEY, discussing, ["reply", "done", "bites"]);

  // check_answer refused outside CHECKING
  const wrongPhase = await rt.event(dmTool, { event: "check_answer", text: "my answer" });
  assert.equal(wrongPhase.ok, false);
  assert.match(wrongPhase.refused.reason, /open understanding check/);
  assert.equal(calls.length, 0);

  // bites, refresh, check events
  const resBites = await rt.event(dmTool, { event: "bites" });
  assert.equal(resBites.ok, true);
  assert.deepEqual(calls[0].args.slice(3), ["bites"]);

  const resRefresh = await rt.event(dmTool, { event: "refresh", arg: "b1" });
  assert.equal(resRefresh.ok, true);
  assert.deepEqual(calls[1].args.slice(3), ["refresh", "b1"]);

  const resCheck = await rt.event(dmTool, { event: "check", arg: "b1" });
  assert.equal(resCheck.ok, true);
  assert.deepEqual(calls[2].args.slice(3), ["check", "b1"]);

  // Now in CHECKING: reply is refused; check_answer accepts agent voice transcript even with no inbound text
  writeState(home, DM_KEY, checking, ["check_answer", "refresh", "bites", "done"]);
  const refusedReply = await rt.event(dmTool, { event: "reply" });
  assert.equal(refusedReply.ok, false);
  assert.match(refusedReply.refused.reason, /check_answer/);

  const voiceAnswer = await rt.event(dmTool, {
    event: "check_answer",
    text: "LoRA freezes the base weights and trains low-rank matrices A and B.",
  });
  assert.equal(voiceAnswer.ok, true);
  assert.deepEqual(calls[3].args.slice(3), ["check-answer", "-"]);
  assert.equal(calls[3].stdin, "LoRA freezes the base weights and trains low-rank matrices A and B.");

  // Typed fallback: when text is omitted, check_answer uses captured raw inbound message
  rt.captureInbound({ channel: "telegram", to: "telegram:42", accountId: "default", senderId: "42" }, {
    messageId: "m9",
    content: "Typed explanation of LoRA.",
    senderId: "42",
  });
  const typedAnswer = await rt.event(dmTool, { event: "check_answer" });
  assert.equal(typedAnswer.ok, true);
  assert.deepEqual(calls[4].args.slice(3), ["check-answer", "-"]);
  assert.equal(calls[4].stdin, "Typed explanation of LoRA.");
});

test("contextBlock includes STT domain glossary and verbatim transcription rules in CHECKING and DISCUSSING", () => {
  const checkBlock = contextBlock({
    focus: {
      item_id: "llm_notes",
      title: "LLM Notes",
      phase: "CHECKING",
      label: "checking",
      kind: "check",
      check: {
        sub_id: "b1",
        concept_key: "lora_adapters",
        title: "LoRA Low-Rank Adaptation",
        principle: "Freezes base weights and trains low-rank adapter matrices.",
        key_terms: ["LoRA", "low-rank", "rank r", "KV-cache"],
        supporting_context: ["Zero added inference latency after merging."],
      },
    },
    allowed: ["check_answer", "refresh", "bites", "done"],
    others: [],
    job: null,
  });
  assert.match(checkBlock, /Understanding check active: \[b1\] LoRA Low-Rank Adaptation/);
  assert.match(checkBlock, /Reference principle \(for STT accuracy only/);
  assert.match(checkBlock, /Expected domain terminology \/ acronyms \(for STT\): LoRA, low-rank, rank r, KV-cache/);
  assert.match(checkBlock, /transcribe what they ACTUALLY said faithfully and verbatim/);
  assert.match(checkBlock, /check_answer/);

  const discBlock = contextBlock({
    focus: {
      ...discussing,
      concept: { ...discussing.concept, sub_id: "b1", key_terms: ["gravity", "hydraulic-head"] },
    },
    allowed: ["reply", "done"],
    others: [],
    job: null,
  });
  assert.match(discBlock, /Concept: \[b1\] Rivers find the sea/);
  assert.match(discBlock, /Key terms \(for STT\): gravity, hydraulic-head/);
});

test("refresh and check inline buttons map to interactive callbacks", () => {
  const pres = presentationFor([
    { label: "Refresh b1", event: "refresh", arg: "b1" },
    { label: "Check understanding", event: "check", arg: "b1" },
  ]);
  const btns = pres.presentation.blocks[0].buttons;
  assert.equal(btns[0].action.type, "callback");
  assert.equal(btns[0].action.value, "prometeo:refresh:b1");
  assert.equal(btns[1].action.type, "callback");
  assert.equal(btns[1].action.value, "prometeo:check:b1");
});
