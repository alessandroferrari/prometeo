/** Spawn a CLI and always close stdin, including when the text is empty. */

import { spawn } from "node:child_process";

export function execClosed(bin, args, options = {}) {
  return new Promise((resolve) => {
    const child = spawn(bin, args, { env: options.env });
    let stdout = "";
    let stderr = "";
    let pendingErr = "";
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(result);
    };
    const timer = setTimeout(() => {
      child.kill();
      finish({ stdout, stderr, exitCode: 1, killed: true });
    }, options.timeoutMs ?? 5 * 60 * 1000);
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
      pendingErr += chunk;
      let splitAt = pendingErr.indexOf("\n");
      while (splitAt >= 0) {
        const line = pendingErr.slice(0, splitAt).trim();
        pendingErr = pendingErr.slice(splitAt + 1);
        if (line && options.onStderrLine) options.onStderrLine(line);
        splitAt = pendingErr.indexOf("\n");
      }
    });
    child.on("error", (error) => finish({ stdout, stderr: error.message, exitCode: 1 }));
    child.on("close", (code) => finish({ stdout, stderr, exitCode: code ?? 1 }));
    child.stdin.end(options.stdin ?? "");
  });
}
