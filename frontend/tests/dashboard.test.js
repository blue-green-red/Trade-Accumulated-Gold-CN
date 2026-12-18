import { test } from "node:test";
import assert from "node:assert/strict";
globalThis.location = { hash: "#overview" };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.history = { replaceState: () => {}, pushState: () => {} };
globalThis.window = { addEventListener: () => {}, scrollTo: () => {} };
const {
  entryFor,
  loadPage,
  toggleNotification,
  toggleModel,
  setCodexModel,
  toggleDesktopAutoOrders,
  actionErrors,
  currentPage,
  marketView,
  header,
  selectMarketView,
  marketScroll,
  navigate,
} = await import("../src/composables/dashboard.js");
const response = (value) =>
  new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json", ETag: 'W/"test"' },
  });

test("model choice persists through stale control reads without triggering analysis", async () => {
  const entry = entryFor("ai", "control");
  entry.data = {
    model_controls: [
      { key: "codex", model_selection: { model: "gpt-6.2-sol", revision: 0 } },
    ],
  };
  entry.at = 0;
  entry.etag = "";
  let finish,
    reads = 0;
  const posts = [];
  const value = { model: "gpt-6.2-astra", revision: 1, choices: [] };
  globalThis.fetch = (url, opts) => {
    if (opts.method === "POST") {
      posts.push(url);
      assert.deepEqual(JSON.parse(opts.body), { model: "gpt-6.2-astra" });
      return Promise.resolve(response(value));
    }
    if (++reads === 1)
      return new Promise((resolve) => {
        finish = resolve;
      });
    return Promise.resolve(
      response({ model_controls: [{ key: "codex", model_selection: value }] }),
    );
  };
  const reading = loadPage("ai", { view: "control", force: true });
  const saving = setCodexModel("gpt-6.2-astra");
  await new Promise((resolve) => setTimeout(resolve, 0));
  finish(
    response({
      model_controls: [
        {
          key: "codex",
          model_selection: { model: "gpt-6.2-sol", revision: 0 },
        },
      ],
    }),
  );
  await Promise.all([reading, saving]);
  assert.equal(
    entry.data.model_controls[0].model_selection.model,
    "gpt-6.2-astra",
  );
  assert.deepEqual(posts, ["/api/models/codex/model"]);
});

test("failed model selection keeps the saved model and exposes a retryable error", async () => {
  const entry = entryFor("ai", "control");
  entry.data = {
    model_controls: [
      { key: "codex", model_selection: { model: "gpt-6.2-sol" } },
    ],
  };
  globalThis.fetch = () =>
    Promise.resolve(
      new Response(JSON.stringify({ error: "模型不可用" }), { status: 400 }),
    );
  assert.equal(await setCodexModel("gpt-unknown"), false);
  assert.equal(
    entry.data.model_controls[0].model_selection.model,
    "gpt-6.2-sol",
  );
  assert.equal(actionErrors["codex-model"], "模型不可用");
});

test("desktop switch is persisted without allowing an older account response to undo it", async () => {
  const entry = entryFor("strategies");
  entry.data = { desktop_auto_orders_control: { enabled: true } };
  entry.at = 0;
  entry.etag = "";
  let finish;
  let reads = 0;
  globalThis.fetch = (_url, opts) => {
    if (opts.method === "POST") {
      assert.deepEqual(JSON.parse(opts.body), { enabled: false });
      return Promise.resolve(
        response({ enabled: false, generation: 2, applied: false }),
      );
    }
    if (++reads === 1)
      return new Promise((resolve) => {
        finish = resolve;
      });
    return Promise.resolve(
      response({
        desktop_auto_orders_control: { enabled: false, generation: 2 },
      }),
    );
  };
  const loading = loadPage("strategies", { force: true });
  const saving = toggleDesktopAutoOrders(false);
  await new Promise((resolve) => setTimeout(resolve, 0));
  finish(
    response({ desktop_auto_orders_control: { enabled: true, generation: 1 } }),
  );
  await Promise.all([loading, saving]);
  assert.equal(entry.data.desktop_auto_orders_control.enabled, false);
  assert.equal(entry.data.desktop_auto_orders_control.generation, 2);
});

test("failed desktop switch leaves the saved state unchanged and exposes the error", async () => {
  const entry = entryFor("strategies");
  entry.data = {
    desktop_auto_orders_control: { enabled: false, generation: 0 },
  };
  globalThis.fetch = () =>
    Promise.resolve(
      new Response(JSON.stringify({ error: "save failed" }), {
        status: 503,
        headers: { "Content-Type": "application/json" },
      }),
    );
  await toggleDesktopAutoOrders(true);
  assert.equal(entry.data.desktop_auto_orders_control.enabled, false);
  assert.equal(actionErrors["desktop-auto-orders"], "save failed");
});

test("an older page response cannot undo a successfully saved notification switch", async () => {
  const entry = entryFor("notifications");
  entry.data = {
    notifications: { subscriptions: [{ key: "codex:low", enabled: false }] },
  };
  entry.etag = "";
  entry.at = 0;
  let finish;
  globalThis.fetch = (_url, opts) =>
    opts.method === "POST"
      ? Promise.resolve(response({ key: "codex:low", enabled: true }))
      : new Promise((resolve) => (finish = resolve));
  const loading = loadPage("notifications", { force: true });
  await toggleNotification("codex:low", true);
  assert.equal(entry.data.notifications.subscriptions[0].enabled, true);
  finish(
    response({
      notifications: { subscriptions: [{ key: "codex:low", enabled: false }] },
    }),
  );
  await loading;
  assert.equal(entry.data.notifications.subscriptions[0].enabled, true);
});

test("disabling a model evicts cached data for other pages before revisiting them", async () => {
  const entry = entryFor("strategies");
  entry.data = { leaderboard: [{ key: "claude:low_full" }] };
  currentPage.value = "ai";
  globalThis.fetch = (url, opts) =>
    Promise.resolve(
      response(
        opts.method === "POST"
          ? { enabled: false }
          : {
              page: "ai",
              model_controls: [
                { key: "claude", enabled: false },
                { key: "codex", enabled: true },
              ],
            },
      ),
    );
  await toggleModel("claude", false);
  assert.equal(entry.data, null);
  assert.equal(entryFor("ai").data.model_controls[0].enabled, false);
});

test("failed refresh keeps the previous account data and exposes a retryable error", async () => {
  const entry = entryFor("strategies");
  const original = {
    account_view: "live",
    live_readonly: [{ bank: "zheshang", total_grams: 12.5 }],
  };
  entry.data = original;
  globalThis.fetch = () => Promise.reject(new Error("network unavailable"));
  await loadPage("strategies", { force: true });
  assert.equal(entry.data, original);
  assert.equal(entry.error, "network unavailable");
  assert.equal(entry.loading, false);
});

test("concurrent refreshes share one network request", async () => {
  let count = 0,
    finish;
  globalThis.fetch = () => {
    count++;
    return new Promise((resolve) => (finish = resolve));
  };
  const first = loadPage("market"),
    second = loadPage("market", { force: true });
  finish(response({ page: "market" }));
  await Promise.all([first, second]);
  assert.equal(count, 1);
});

test("revisiting a page waits for an invalidated read and fetches the new model state", async () => {
  currentPage.value = "ai";
  let finishOld,
    reads = 0;
  globalThis.fetch = (url, opts) => {
    if (opts.method === "POST")
      return Promise.resolve(response({ enabled: false }));
    if (url.includes("/strategies")) {
      reads++;
      if (reads === 1) return new Promise((resolve) => (finishOld = resolve));
      return Promise.resolve(
        response({ leaderboard: [{ key: "codex:low_full" }] }),
      );
    }
    return Promise.resolve(
      response({
        page: "ai",
        model_controls: [{ key: "claude", enabled: false }],
      }),
    );
  };
  const oldRead = loadPage("strategies", { force: true });
  await toggleModel("claude", false);
  const revisit = loadPage("strategies");
  finishOld(response({ leaderboard: [{ key: "claude:low_full" }] }));
  await Promise.all([oldRead, revisit]);
  assert.equal(reads, 2);
  assert.equal(
    entryFor("strategies").data.leaderboard[0].key,
    "codex:low_full",
  );
});

test("market subpages cache independently and a late news response cannot replace the active price header", async () => {
  currentPage.value = "market";
  marketView.value = "news";
  let finish;
  const urls = [];
  globalThis.fetch = (url) => {
    urls.push(url);
    return url.endsWith("view=news")
      ? new Promise((resolve) => (finish = resolve))
      : Promise.resolve(
          response({ market_view: "prices", snapshot: { ts: "price-time" } }),
        );
  };
  const news = loadPage("market", { force: true });
  marketView.value = "prices";
  await loadPage("market", { force: true });
  finish(response({ market_view: "news", snapshot: { ts: "news-time" } }));
  await news;
  assert.equal(header.value.market_view, "prices");
  assert.equal(entryFor("market", "news").data.market_view, "news");
  marketView.value = "news";
  await loadPage("market");
  assert.equal(urls.length, 2);
  assert.deepEqual(urls, [
    "/api/pages/market?view=news",
    "/api/pages/market?view=prices",
  ]);
});

test("market navigation retains a separate scroll position for each view", () => {
  currentPage.value = "market";
  marketView.value = "news";
  globalThis.window.scrollY = 420;
  const hashes = [];
  globalThis.history.pushState = (_s, _t, h) => hashes.push(h);
  selectMarketView("calendar");
  assert.equal(marketScroll.get("news"), 420);
  globalThis.window.scrollY = 260;
  navigate("ai");
  assert.equal(marketScroll.get("calendar"), 260);
  navigate("market");
  assert.equal(hashes.at(-1), "#market/calendar");
  selectMarketView("invalid");
  assert.equal(marketView.value, "prices");
  globalThis.window.scrollY = 0;
});

test("retired simulation routes return to live accounts and comparisons have no entry", async () => {
  const { selectView, accountView, pageNames } =
    await import("../src/composables/dashboard.js");
  globalThis.fetch = () =>
    Promise.resolve(
      response({
        page: "strategies",
        trading_mode: "live_only",
        account_view: "live",
      }),
    );
  selectView("strategies", "simulation/codex:high_empty");
  assert.equal(accountView.value, "auto");
  assert.equal(Object.hasOwn(pageNames, "compare"), false);
});
