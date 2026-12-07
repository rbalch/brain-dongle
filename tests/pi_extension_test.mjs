// Acceptance test for hooks/pi/braindongle.ts. Run: node --experimental-strip-types tests/pi_extension_test.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const TOKEN = "test-token";
const REMOTE = "git@example.com:acme/web.git";
const here = path.dirname(new URL(import.meta.url).pathname);
const ext = (await import(pathToFileURL(path.join(here, "..", "hooks", "pi", "braindongle.ts")).href)).default;

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pi-ext-"));
const repo = path.join(tmp, "repo");
fs.mkdirSync(repo);
execFileSync("git", ["init", "-q"], { cwd: repo });
execFileSync("git", ["remote", "add", "origin", REMOTE], { cwd: repo });
const tokenFile = path.join(tmp, "token");
fs.writeFileSync(tokenFile, TOKEN + "\n");

const realFetch = globalThis.fetch;
let calls = [];

function stubFetch(impl) {
  calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return impl(url, init);
  };
}

const ok = (body) => async () => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) });

function load() {
  const handlers = {};
  ext({ on: (name, fn) => (handlers[name] = fn) });
  return handlers;
}

function mkCtx(...args) {
  const sessionId = args.length ? args[0] : "pi-sess-1";
  return {
    cwd: repo,
    sessionManager: {
      getSessionId: () => {
        if (sessionId === "throw") throw new Error("ephemeral");
        return sessionId;
      },
    },
  };
}

async function run(ctx = mkCtx()) {
  const h = load();
  await h.session_start({ reason: "startup" }, ctx);
  const turn = (base) => h.before_agent_start({ systemPrompt: base, prompt: "hi" }, ctx);
  return { turn };
}

async function test(name, fn) {
  process.env.BDONGLE_TOKEN_FILE = tokenFile;
  process.env.BDONGLE_URL = "http://127.0.0.1:9";
  try {
    await fn();
    console.log("ok", name);
  } catch (e) {
    console.error("FAIL", name, e);
    process.exitCode = 1;
  } finally {
    globalThis.fetch = realFetch;
  }
}

await test("posts token, tool, remote, session id, cwd; prompt on every turn", async () => {
  stubFetch(ok({ text: "LESSONS" }));
  const { turn } = await run();
  assert.equal(calls.length, 1);
  const { url, init } = calls[0];
  assert.equal(url, "http://127.0.0.1:9/prime?tool=pi");
  assert.equal(init.method, "POST");
  assert.equal(init.headers.Authorization, `Bearer ${TOKEN}`);
  assert.equal(init.headers["X-Git-Remote"], REMOTE);
  assert.equal(init.headers["X-Host"], os.hostname());
  assert.ok(init.signal);
  assert.deepEqual(JSON.parse(init.body), { session_id: "pi-sess-1", cwd: repo });
  const first = await turn("BASE");
  assert.equal(first.systemPrompt, "BASE\n\nLESSONS");
  const later = await turn("BASE2");
  assert.equal(later.systemPrompt, "BASE2\n\nLESSONS");
  assert.equal(calls.length, 1);
});

await test("no token file leaves the prompt alone and does not fetch", async () => {
  process.env.BDONGLE_TOKEN_FILE = path.join(tmp, "missing");
  stubFetch(ok({ text: "LESSONS" }));
  const { turn } = await run();
  assert.equal(calls.length, 0);
  assert.equal(await turn("BASE"), undefined);
});

await test("a rejected fetch leaves the prompt alone", async () => {
  stubFetch(async () => {
    throw new Error("network down");
  });
  const { turn } = await run();
  assert.equal(await turn("BASE"), undefined);
});

await test("a non-200 leaves the prompt alone", async () => {
  stubFetch(async () => ({ ok: false, status: 401, json: async () => ({ text: "NO" }), text: async () => "{}" }));
  const { turn } = await run();
  assert.equal(await turn("BASE"), undefined);
});

await test("bad JSON leaves the prompt alone", async () => {
  stubFetch(async () => ({
    ok: true,
    status: 200,
    json: async () => {
      throw new SyntaxError("bad");
    },
    text: async () => "not json",
  }));
  const { turn } = await run();
  assert.equal(await turn("BASE"), undefined);
});

await test("empty text leaves the prompt alone", async () => {
  stubFetch(ok({ text: "" }));
  const { turn } = await run();
  assert.equal(await turn("BASE"), undefined);
});

await test("no session id means no session_id in the body", async () => {
  for (const id of ["throw", null, undefined]) {
    stubFetch(ok({ text: "L" }));
    await run(mkCtx(id));
    const body = JSON.parse(calls[0].init.body);
    assert.equal("session_id" in body, false);
    assert.equal(body.cwd, repo);
  }
});

await test("BDONGLE_URL unset defaults to brain-dongle:8765", async () => {
  delete process.env.BDONGLE_URL;
  stubFetch(ok({ text: "L" }));
  await run();
  assert.equal(calls[0].url, "http://brain-dongle:8765/prime?tool=pi");
});

await test("a failed second session_start clears the first session's text", async () => {
  const h = load();
  const ctx = mkCtx();
  stubFetch(ok({ text: "OLD" }));
  await h.session_start({ reason: "startup" }, ctx);
  assert.equal((await h.before_agent_start({ systemPrompt: "B" }, ctx)).systemPrompt, "B\n\nOLD");
  stubFetch(async () => {
    throw new Error("network down");
  });
  await h.session_start({ reason: "new" }, ctx);
  assert.equal(await h.before_agent_start({ systemPrompt: "B" }, ctx), undefined);
});
