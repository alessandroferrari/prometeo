/** Morning timer. OpenClaw cron sessions have no chat, so the plugin owns the clock. */

export function startMorning(runtime, { everyMs = 15 * 60 * 1000, schedule = setInterval } = {}) {
  const timer = schedule(() => {
    runtime.morningOnce().catch(() => {});
  }, everyMs);
  if (timer.unref) timer.unref();
  return timer;
}
