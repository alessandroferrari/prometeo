/** The CLI's state file and the plugin's job file. Both are read without starting Python. */

import { mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import path from "node:path";

export function prometeoHome(env = process.env) {
  if (env.PROMETEO_HOME) return env.PROMETEO_HOME;
  if (env.OPENCLAW_STATE_DIR) return path.join(env.OPENCLAW_STATE_DIR, "prometeo");
  return path.join(env.HOME || homedir(), ".openclaw", "prometeo");
}

export function slugFor(key) {
  const slug = key.replace(/[^A-Za-z0-9_-]/g, "_");
  const digest = createHash("sha256").update(key).digest("hex").slice(0, 8);
  return `${slug}_${digest}`;
}

export function conversationsDir(env) {
  return path.join(prometeoHome(env), "conversations");
}

export function statePath(key, env) {
  return path.join(conversationsDir(env), `${slugFor(key)}.state.json`);
}

export function jobPath(key, env) {
  return path.join(conversationsDir(env), `${slugFor(key)}.job.json`);
}

function readJson(file) {
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return null;
    throw error;
  }
}

export function readState(key, env) {
  return readJson(statePath(key, env));
}

export function readJob(key, env) {
  return readJson(jobPath(key, env));
}

export function writeJob(key, job, env) {
  const file = jobPath(key, env);
  mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, JSON.stringify(job));
  renameSync(tmp, file);
}

export function clearJob(key, env) {
  rmSync(jobPath(key, env), { force: true });
}

/** A running marker cannot outlive the gateway that owned the process. Failed markers stay. */
export function clearRunningJobs(env) {
  let names = [];
  try {
    names = readdirSync(conversationsDir(env));
  } catch {
    return;
  }
  for (const name of names) {
    if (!name.endsWith(".job.json")) continue;
    const file = path.join(conversationsDir(env), name);
    const job = readJson(file);
    if (!job || !job.failed) rmSync(file, { force: true });
  }
}

/** The state file plus the job file, as the agent sees it. */
export function combinedState(key, env) {
  const state = readState(key, env);
  const job = readJob(key, env);
  return {
    conversation: key,
    focus: state?.focus ?? null,
    allowed: state?.allowed ?? ["ingest", "sessions"],
    others: state?.others ?? [],
    job: job ? publicJob(job) : null,
    known: Boolean(state),
  };
}

export function publicJob(job) {
  return {
    kind: job.kind,
    item_id: job.item_id,
    done: job.done ?? 0,
    total: job.total ?? null,
    started_at: job.started_at,
    failed: job.failed ?? null,
  };
}
