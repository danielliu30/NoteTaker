// UI smoke test — builds the app against a scratch backend, serves it via
// `vite preview`, and drives real Chrome (Playwright, channel:"chrome")
// through the correctness edge cases: identity/permissions, optimistic
// concurrency (409 conflict UI), revert, upload, search, member mgmt.
//
// Usage:  cd ui && node e2e/ui_smoke.mjs
// Requires: ../.venv (python deps installed), Chrome installed.

import { chromium } from "playwright";
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const UI_DIR = join(dirname(fileURLToPath(import.meta.url)), "..");
const ROOT = join(UI_DIR, "..");
const API = "http://localhost:8123";
const WEB = "http://localhost:4173";
const PY = join(ROOT, ".venv", "Scripts", "python.exe");

let passed = 0, failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) { passed++; console.log(`PASS  ${name}`); }
  else { failed++; console.log(`FAIL  ${name}  ${extra}`); }
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(url, tries = 60) {
  for (let i = 0; i < tries; i++) {
    try { const r = await fetch(url); if (r.ok) return; } catch {}
    await sleep(500);
  }
  throw new Error(`timeout waiting for ${url}`);
}

// Direct API helper for setup/assertions that bypass the UI.
async function api(method, path, { author = "alice", json, body, headers = {} } = {}) {
  const h = { "X-Author-Id": author, ...headers };
  let payload = body;
  if (json !== undefined) { h["Content-Type"] = "application/json"; payload = JSON.stringify(json); }
  const r = await fetch(`${API}${path}`, { method, headers: h, body: payload });
  const data = await r.json().catch(() => null);
  return { status: r.status, data };
}

const children = [];
function run(cmd, args, opts = {}) {
  const p = spawn(cmd, args, { stdio: "ignore", ...opts });
  children.push(p);
  return p;
}

async function main() {
  // ---- scratch backend ----
  const dataDir = mkdtempSync(join(tmpdir(), "bt-ui-"));
  run(PY, ["-m", "uvicorn", "app.main:app", "--port", "8123"], {
    cwd: ROOT,
    env: {
      ...process.env,
      BLUESATAQ_DATA_DIR: dataDir,
      BLUESATAQ_DB_PATH: join(dataDir, "db.sqlite3"),
      BLUESATAQ_BLOB_DIR: join(dataDir, "blobs"),
      BLUESATAQ_QUEUE_DIR: join(dataDir, "queue"),
      BLUESATAQ_ADMINS: "eng:alice",
      BLUESATAQ_WORKER_INTERVAL: "999",
      BLUESATAQ_RATE_LIMIT: "0", // smoke isn't testing rate limits
    },
  });
  await waitFor(`${API}/health`);

  // Membership fixtures: alice=admin(bootstrap), bob=editor, carol=viewer.
  await api("PUT", "/teams/eng/members/bob", { author: "alice", json: { role: "editor" } });
  await api("PUT", "/teams/eng/members/carol", { author: "alice", json: { role: "viewer" } });

  // ---- build UI against scratch API, serve statically ----
  await new Promise((res, rej) => {
    const b = spawn(process.execPath,
      [join("node_modules", "vite", "bin", "vite.js"), "build"],
      { cwd: UI_DIR, env: { ...process.env, VITE_API_URL: API }, stdio: "inherit" });
    b.on("exit", (c) => (c === 0 ? res() : rej(new Error("vite build failed"))));
  });
  run("node", [join("node_modules", "vite", "bin", "vite.js"), "preview", "--port", "4173", "--strictPort"], { cwd: UI_DIR });
  await waitFor(WEB);

  // ---- browser ----
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const ctx = await browser.newContext({ acceptDownloads: true });
  const page = await ctx.newPage();
  page.setDefaultTimeout(8000);

  // Auto-accept prompts/confirms; capture prompt text for note titles.
  let promptAnswer = "UI smoke note";
  page.on("dialog", async (d) => {
    if (d.type() === "prompt") await d.accept(promptAnswer);
    else await d.accept();
  });

  const applyIdentity = async (team, member) => {
    await page.getByPlaceholder("eng").first().fill(team);
    await page.getByPlaceholder("alice").fill(member);
    await page.getByRole("button", { name: "Apply" }).click();
    await sleep(400); // let list fetch settle
  };
  const noteItems = () => page.locator(".note-item");
  const toastText = () => page.locator(".toast").textContent().catch(() => "");

  await page.goto(WEB);
  await applyIdentity("eng", "alice");

  // 1. create note via UI
  await page.getByRole("button", { name: "+" }).first().click();
  await sleep(500);
  check("UI: create note appears in list", (await noteItems().count()) === 1);
  check("UI: editor opened with title", (await page.locator(".editor-head input").inputValue()) === "UI smoke note");

  // 2. edit + save → version bumps
  const ta = page.locator(".editor textarea");
  await ta.fill("line one\nline two");
  await page.getByRole("button", { name: "Save" }).click();
  await sleep(500);
  check("UI: save bumps version to v2", (await page.locator(".note-meta").textContent()).includes("v2"));
  check("UI: content persisted", (await ta.inputValue()) === "line one\nline two");

  // 3. optimistic concurrency: external write, then UI save → 409 banner
  const noteId = await page.evaluate(async () => {
    const r = await fetch("http://localhost:8123/teams/eng/notes", { headers: { "X-Author-Id": "alice" } });
    return (await r.json())[0].id;
  });
  await api("PUT", `/teams/eng/notes/${noteId}/content`, {
    author: "bob", json: { offset: 0, data: "external edit", expected_version: 2, truncate: true },
  });
  await ta.fill("stale local edit");
  await page.getByRole("button", { name: "Save" }).click();
  await sleep(500);
  check("UI: 409 conflict banner shown", await page.locator(".conflict-banner").isVisible());
  await page.getByRole("button", { name: "Reload latest" }).click();
  await sleep(500);
  check("UI: reload shows external content", (await ta.inputValue()) === "external edit");

  // 4. rename via UI
  await page.locator(".editor-head input").fill("renamed note");
  await page.getByRole("button", { name: "Rename" }).click();
  await sleep(500);
  check("UI: rename reflected in list", (await noteItems().first().locator(".t").textContent()) === "renamed note");

  // 5. revert: make another edit, save, revert to earlier version
  await ta.fill("v3 content");
  await page.getByRole("button", { name: "Save" }).click();
  await sleep(500);
  await page.locator(".editor-actions select").selectOption({ label: "v3" });
  await page.getByRole("button", { name: "Revert" }).click();
  await sleep(500);
  check("UI: revert restores old content", (await ta.inputValue()) === "external edit");
  check("UI: revert bumps version", (await page.locator(".note-meta").textContent()).match(/v\d+/)[0] !== "v2");

  // 5b. preview-before-revert: modal shows old content, confirm reverts
  const vBefore = Number((await page.locator(".note-meta").textContent()).match(/v(\d+)/)[1]);
  await page.locator(".editor-actions select").selectOption({ index: 0 }); // oldest version
  await page.getByRole("button", { name: "Preview" }).click();
  await sleep(500);
  check("UI: preview modal opens", await page.locator(".modal").isVisible());
  check("UI: preview modal shows version content",
    (await page.locator(".modal-body").textContent()).length > 0);
  await page.getByRole("button", { name: "Revert to this version" }).click();
  await sleep(600);
  const vAfter = Number((await page.locator(".note-meta").textContent()).match(/v(\d+)/)[1]);
  check("UI: preview revert bumps version", vAfter === vBefore + 1, `${vBefore}->${vAfter}`);

  // 6. search filter
  await page.getByPlaceholder("Search titles…").fill("renamed");
  await sleep(600);
  check("UI: search finds note", (await noteItems().count()) === 1);
  await page.getByPlaceholder("Search titles…").fill("zzz-no-match");
  await sleep(600);
  check("UI: search empty state", (await noteItems().count()) === 0);
  await page.getByPlaceholder("Search titles…").fill("");
  await sleep(400);

  // 7. file upload via UI
  const tmpFile = join(dataDir, "upload.txt");
  writeFileSync(tmpFile, "uploaded file body\n".repeat(500)); // >64KiB → multi-chunk
  await page.locator('input[type="file"]').setInputFiles(tmpFile);
  await sleep(1500);
  check("UI: file upload creates note", (await noteItems().count()) === 2,
    `count=${await noteItems().count()} toast="${await toastText()}"`);

  // 8. permissions — viewer cannot save
  await applyIdentity("eng", "carol");
  await noteItems().first().click();
  await sleep(400);
  const ta2 = page.locator(".editor textarea");
  await ta2.fill("viewer edit attempt");
  await page.getByRole("button", { name: "Save" }).click();
  await sleep(500);
  check("UI: viewer save → 403 toast", (await toastText()).toLowerCase().includes("forbidden"));

  // 9. non-member gets error on list load
  await applyIdentity("eng", "eve");
  check("UI: non-member sees error toast", (await toastText()).length > 0);

  // 10. editor cannot delete author's note; admin can
  await applyIdentity("eng", "bob");
  await noteItems().first().click();
  await sleep(400);
  await page.getByRole("button", { name: "Delete" }).click();
  await sleep(500);
  check("UI: editor delete other's note → 403", (await toastText()).toLowerCase().includes("author or admin"));

  await applyIdentity("eng", "alice");
  await noteItems().first().click();
  await sleep(400);
  await page.getByRole("button", { name: "Delete" }).click();
  await sleep(600);
  check("UI: author/admin delete works", (await noteItems().count()) === 1);

  // 11. member management via side panel (alice is admin)
  await page.locator(".member-add input").fill("dave");
  await page.getByRole("button", { name: "Add" }).click();
  await sleep(500);
  check("UI: member added appears in panel", await page.locator(".member-row", { hasText: "dave" }).count() === 1);
  await page.locator(".member-row", { hasText: "dave" }).getByRole("button").click();
  await sleep(500);
  check("UI: member removed from panel", (await page.locator(".member-row", { hasText: "dave" }).count()) === 0);

  // 12. cross-team isolation: design team shows empty list for alice? alice isn't a member → error
  await applyIdentity("design", "alice");
  check("UI: non-member team → error toast", (await toastText()).length > 0);

  // 13. pagination — bulk-create >50 notes, "Load more" fetches the rest
  await applyIdentity("eng", "alice");
  for (let i = 0; i < 55; i++) {
    await api("POST", "/teams/eng/notes", { author: "alice", json: { title: `bulk-${i}` } });
  }
  await page.reload();
  await sleep(1200); // list fetch (first page = 50)
  const loadMore = page.locator(".load-more");
  check("UI: load-more button appears", await loadMore.isVisible(),
    `items=${await noteItems().count()} toast="${await toastText()}"`);
  const lmText = await loadMore.textContent().catch(() => "");
  check("UI: load-more shows counts", lmText.includes("50 of"), lmText);
  await loadMore.click();
  await sleep(800);
  check("UI: load-more fetches remaining notes",
    (await noteItems().count()) === 56, `count=${await noteItems().count()}`);

  // 14. metrics endpoint live
  const mres = await fetch(`${API}/metrics`);
  const mjson = await mres.json();
  check("API: /metrics has route stats",
    mres.ok && Object.keys(mjson.routes || {}).length > 0);

  await browser.close();

  console.log(`\n${passed}/${passed + failed} UI checks passed`);
  process.exit(failed ? 1 : 0);
}

main().catch((e) => { console.error("SMOKE CRASH:", e); process.exit(1); });
process.on("exit", () => children.forEach((p) => p.kill()));
