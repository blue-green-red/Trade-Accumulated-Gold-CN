import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "@vue/server-renderer";
import { clock } from "../src/clock.js";
import {
  cashNote,
  pendingSnapshot,
  recentTrade,
} from "../src/features/accounts/presentation.js";
import { accountTotals } from "../src/features/accounts/summary.js";
import { previewData } from "./fixtures/dashboard.js";

test("pending counts distinguish verified zero, stale records and unknown data", () => {
  const now = Date.now();
  clock.value = now;
  const account = {
    connected: true,
    pending_order_count: 0,
    component_times: { pending_orders: new Date(now).toISOString() },
    pending_order_summary: { status: "fresh", complete: true },
  };
  assert.equal(accountTotals([account]).pending, 0);
  assert.equal(accountTotals([account]).pendingLabel, "已挂 0 笔");
  const old = {
    ...account,
    pending_order_count: 1,
    pending_order_summary: { status: "stale", complete: false },
  };
  assert.equal(accountTotals([old]).pending, null);
  assert.equal(accountTotals([old]).pendingLabel, "上次 1 笔 · 待核实");
  assert.equal(
    accountTotals([account, { connected: true }]).pendingLabel,
    "订单数量待核实",
  );
  clock.value = now + 30 * 86400000;
  assert.equal(pendingSnapshot(account).count, 0);
  assert.equal(accountTotals([account]).pendingLabel, "已挂 0 笔");
  assert.equal(
    pendingSnapshot(account).observedAt,
    account.component_times.pending_orders,
  );
  assert.equal(pendingSnapshot({ ...account, connected: false }).count, null);
  assert.equal(
    pendingSnapshot({
      ...account,
      pending_order_summary: { status: "fresh", complete: false },
    }).count,
    null,
  );
  clock.value = now;
});

test("historical balances remain labeled and desktop and web trades keep zero values", () => {
  const at = "2026-12-01T09:30:00+08:00";
  const note = cashNote({
    source: "desktop",
    cash_cny: null,
    cash_observation: { status: "stale", amount_cny: 1200, observed_at: at },
  });
  assert.match(note, /上次核实.*09:30.*1,200.00.*历史余额不计入当前可用资金/);
  assert.doesNotMatch(
    cashNote({ cash_cny: 0, cash_source: "jd_desktop_gold_account" }),
    /待核实/,
  );
  assert.match(
    cashNote({ cash_cny: null, cash_source: "user_declaration_invalidated" }),
    /声明已失效/,
  );
  assert.deepEqual(
    recentTrade({
      action: "buy",
      executed_at: at,
      grams: 2,
      display_amount_cny: 1500,
    }),
    { at, label: "买入", grams: 2, amount: 1500 },
  );
  assert.deepEqual(
    recentTrade({
      transactionTime: at,
      trade_label: "卖出",
      orderGram: 0,
      orderAmount: 0,
    }),
    { at, label: "卖出", grams: 0, amount: 0 },
  );
});

test("complete advice, trade records and stale holdings render without runtime errors", async () => {
  globalThis.location = { hash: "#overview" };
  globalThis.localStorage = { getItem: () => null, setItem: () => {} };
  globalThis.history = { replaceState: () => {} };
  globalThis.window = { addEventListener: () => {}, scrollTo: () => {} };
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    appType: "custom",
  });
  try {
    const { default: Advice } = await server.ssrLoadModule(
      "/src/components/BankAdvice.vue",
    );
    const account = previewData().live_account;
    const warnings = [];
    for (const priceCondition of [
      "none",
      "at_or_above",
      "at_or_below",
      "reference",
    ]) {
      const advice = {
        ...account.advice[0],
        price_condition: priceCondition,
        price_cny: null,
      };
      const app = createSSRApp(Advice, {
        account,
        advice,
        quoteFresh: true,
        desktop: true,
        section: "advice",
      });
      app.config.warnHandler = (message) => warnings.push(message);
      const html = await renderToString(app);
      assert.match(html, /研究依据、仓位与风险测算/);
      assert.match(html, /分析.*随行情和账户变化复评/);
    }
    assert.deepEqual(warnings, []);
    const { default: History } = await server.ssrLoadModule(
      "/src/features/accounts/AccountHistory.vue",
    );
    const trade = {
      action: "buy",
      executed_at: "2026-12-01T09:30:00+08:00",
      grams: 2,
      display_amount_cny: 1500,
    };
    const history = await renderToString(
      createSSRApp(History, { a: { recent_trade: trade }, section: "records" }),
    );
    assert.match(history, /09:30.*买入.*2.0000 克.*1,500.00 元/);
    assert.doesNotMatch(history, /类型待核对/);
    const { default: Holdings } = await server.ssrLoadModule(
      "/src/features/accounts/HoldingsDetail.vue",
    );
    const html = await renderToString(
      createSSRApp(Holdings, {
        a: {
          ...account,
          cash_cny: null,
          average_cost_cny: null,
          holding_pnl_cny: null,
          frozen_grams: null,
          cash_observation: {
            status: "stale",
            amount_cny: 1200,
            observed_at: trade.executed_at,
          },
        },
      }),
    );
    assert.match(html, /当时余额.*1,200.00 元/);
    assert.match(html, /页面未提供/);
    assert.match(html, /不代表零收益/);
    assert.match(html, /账户净值与风险预算暂不计算/);
  } finally {
    await server.close();
  }
});
