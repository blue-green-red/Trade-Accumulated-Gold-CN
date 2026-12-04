import { test } from "node:test";
import assert from "node:assert/strict";
import {
  automationState,
  observedOrderState,
  proposalProgress,
  executionHeading,
  executionSummary,
  observationTime,
  orderTerms,
} from "../src/features/execution/presentation.js";
import { accountTotals } from "../src/features/accounts/summary.js";

test("missing balances and mixed PnL bases never become a misleading total", () => {
  assert.equal(accountTotals([]).pnl, null);
  assert.equal(
    accountTotals([{ total_grams: 2 }, { total_grams: null }]).grams,
    null,
  );
  assert.equal(
    accountTotals([
      { source: "desktop", holding_pnl_cny: 10 },
      { source: "web", holding_pnl_cny: 20 },
    ]).pnl,
    null,
  );
  assert.equal(
    accountTotals([{ source: "desktop", holding_pnl_cny: 0 }]).pnl,
    0,
  );
});
test("saved automation switch remains distinct from worker and model state", () => {
  assert.equal(
    automationState({ enabled: true, worker_available: true, applied: false })
      .tone,
    "warning",
  );
  assert.equal(
    automationState({ enabled: true, worker_available: false, applied: true })
      .label,
    "连接层未连接",
  );
  assert.equal(
    automationState({
      enabled: true,
      worker_available: true,
      applied: true,
      model_enabled: false,
    }).label,
    "模型已关闭",
  );
});
test("stale observations and past deadlines cannot imply cancellation", () => {
  const order = { status: "pending", expires_at: "2000-01-01" };
  assert.match(observedOrderState(order, false).label, /待核实/);
  assert.match(observedOrderState(order, true).label, /待同步/);
});
test("two proposed orders cannot inherit one successful receipt", () => {
  const execution = {
    request: {
      id: "one",
      advice_id: 42,
      order_index: 0,
      action: "execute_limit_buy",
      plan: { kind: "limit_buy" },
    },
    observation: {
      id: "one",
      verified_at: "2026-12-03",
      verification_result: "observed_in_waiting_list",
    },
  };
  assert.match(
    proposalProgress(
      { kind: "limit_buy" },
      { execution, adviceId: 42, index: 0 },
    ).label,
    /京东已核实/,
  );
  assert.doesNotMatch(
    proposalProgress(
      { kind: "limit_buy" },
      { execution, adviceId: 42, index: 1 },
    ).label,
    /京东已核实/,
  );
  execution.observation.id = "older";
  assert.doesNotMatch(
    proposalProgress(
      { kind: "limit_buy" },
      { execution, adviceId: 42, index: 0 },
    ).label,
    /京东已核实/,
  );
});
test("new blocked analysis is visible despite an old successful operation", () => {
  const execution = {
    latest: {
      advice_id: 43,
      order_count: 1,
      cancel_count: 0,
      replace_count: 0,
    },
    automatic: { advice_id: 43, status: "order_already_sent" },
    request: { id: "old", advice_id: 42 },
    observation: {
      id: "old",
      verified_at: "2026-12-03",
      verification_result: "removed_from_waiting_list",
    },
  };
  assert.equal(executionHeading(execution), "本轮处理未完成");
  assert.equal(executionSummary(execution).detail, "同参数提交记录拦截");
  assert.match(
    proposalProgress(
      { kind: "limit_buy" },
      { execution, adviceId: 43, index: 0 },
    ).label,
    /本轮处理受阻/,
  );
});
test("order terms preserve grams and omit absent triggers", () => {
  assert.equal(
    orderTerms({ kind: "limit_buy", grams: 0.0001, price_cny: 700 }).length,
    2,
  );
  const terms = orderTerms({
    kind: "take_profit_stop_loss",
    grams: 0.0001,
    price_cny: 816,
    loss_price_cny: 795.09,
  });
  assert.equal(terms[0].value, "0.0001 克");
  assert.equal(terms[2].value, "795.09");
});

const latestRound = (changes = {}) => ({
  advice_id: 1287,
  created_at: "2026-12-04T03:03:42+00:00",
  order_count: 0,
  cancel_count: 0,
  cancel_indices: [],
  replace_count: 0,
  completed_order_indices: [],
  ...changes,
});
test("latest keep-only round ignores old failures and survives an empty worker state", () => {
  const execution = {
    latest: latestRound(),
    automatic: {},
    request: {
      advice_id: 1284,
      status: "unverified",
      message: "old failure",
      finished_at: "2026-12-04T02:43:50+00:00",
    },
  };
  const summary = executionSummary(execution);
  assert.equal(summary.label, "本轮无需挂撤");
  assert.equal(summary.tone, "neutral");
  assert.equal(summary.at, execution.latest.created_at);
  assert.equal(summary.detail, undefined);
  assert.doesNotMatch(observationTime(execution), /10:43/);
});
test("old receipts never complete a new round and current failures remain visible", () => {
  const execution = {
    latest: latestRound({ order_count: 1 }),
    request: {
      id: "old",
      advice_id: 1284,
      status: "confirmation_requested",
      order_index: 0,
      action: "execute_limit_buy",
    },
    observation: {
      id: "old",
      verified_at: "2026-12-04T02:43:50+00:00",
      verification_result: "observed_in_waiting_list",
    },
  };
  assert.equal(executionHeading(execution), "本轮尚未处理");
  execution.automatic = { advice_id: 1287, status: "queued" };
  assert.equal(executionHeading(execution), "本轮正在处理");
  execution.request = {
    id: "new",
    advice_id: 1287,
    status: "unverified",
    message: "current failure",
  };
  assert.equal(executionSummary(execution).detail, "current failure");
  assert.equal(executionHeading(execution), "本轮处理未完成");
});
test("two orders need two verified completions rather than the last single receipt", () => {
  const execution = {
    latest: latestRound({ order_count: 2, completed_order_indices: [0] }),
    request: {
      id: "first",
      advice_id: 1287,
      order_index: 0,
      action: "execute_stop_loss",
      status: "confirmation_requested",
    },
    observation: {
      id: "first",
      verified_at: "2026-12-04T03:04:00+00:00",
      verification_result: "observed_in_waiting_list",
    },
  };
  assert.equal(executionHeading(execution), "本轮部分完成（1/2）");
  execution.request = { ...execution.request, id: "second", order_index: 1 };
  assert.equal(executionHeading(execution), "本轮部分完成（1/2）");
  execution.observation.id = "second";
  assert.equal(executionHeading(execution), "本轮已处理完成");
  assert.equal(executionSummary(execution).tone, "success");
  execution.request = null;
  execution.latest.completed_order_indices = [0, 1];
  assert.equal(executionHeading(execution), "本轮已处理完成");
});
test("cancellation completes only with a receipt for the current cancellation request", () => {
  const execution = {
    latest: latestRound({ cancel_count: 1, cancel_indices: [1] }),
    request: {
      id: "cancel",
      advice_id: 1287,
      order_index: 1,
      action: "cancel_limit_order",
      status: "confirmation_requested",
    },
    observation: {
      id: "cancel",
      verified_at: "2026-12-04T03:04:00+00:00",
      verification_result: "still_in_waiting_list",
    },
  };
  assert.equal(executionHeading(execution), "本轮处理未完成");
  execution.observation.verification_result = "removed_from_waiting_list";
  assert.equal(executionHeading(execution), "本轮已处理完成");
  execution.request.order_index = 0;
  assert.notEqual(executionHeading(execution), "本轮已处理完成");
  assert.equal(
    executionHeading({ request: execution.request }),
    "尚无最新分析状态",
  );
});
