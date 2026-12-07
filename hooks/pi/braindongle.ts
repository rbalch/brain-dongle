// @ts-nocheck
// braindongle: add Ryan's lessons to pi's system prompt. Install: see hooks/README.md.
// Every failure is silent and leaves the session unchanged. Node standard library only.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function gitRemote(cwd: string): string {
  try {
    return execFileSync("git", ["-C", cwd, "remote", "get-url", "origin"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 2000,
    }).trim();
  } catch {
    return "";
  }
}

function sessionId(ctx: any): string | undefined {
  try {
    const id = ctx.sessionManager.getSessionId();
    return typeof id === "string" && id ? id : undefined;
  } catch {
    return undefined;
  }
}

export default function (pi: any) {
  let text = "";

  pi.on("session_start", async (_event: any, ctx: any) => {
    text = "";
    try {
      const tokenFile =
        process.env.BDONGLE_TOKEN_FILE || path.join(os.homedir(), ".config", "bdongle", "token");
      const token = fs.readFileSync(tokenFile, "utf8").trim();
      if (!token) return;
      const cwd = ctx?.cwd || process.cwd();
      const base = process.env.BDONGLE_URL || "http://brain-dongle:8765";
      const id = sessionId(ctx);
      const res = await fetch(`${base}/prime?tool=pi`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
          "X-Git-Remote": gitRemote(cwd),
          "X-Host": os.hostname(),
        },
        body: JSON.stringify(id ? { session_id: id, cwd } : { cwd }),
        signal: AbortSignal.timeout(3000),
      });
      if (!res.ok) return;
      const data = await res.json();
      if (typeof data?.text === "string") text = data.text;
    } catch {
      text = "";
    }
  });

  // pi resets the prompt to its base each turn unless a handler returns one, so append on every turn.
  pi.on("before_agent_start", async (event: any) => {
    if (!text) return;
    return { systemPrompt: `${event.systemPrompt}\n\n${text}` };
  });
}
