import { test } from "node:test";
import assert from "node:assert/strict";
import {
  automationState,
  observedOrderState,
  proposalProgress,
  executionHeading,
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
    automatic: { advice_id: 43, status: "order_already_sent" },
    request: { id: "old", advice_id: 42 },
    observation: {
      id: "old",
      verified_at: "2026-12-03",
      verification_result: "removed_from_waiting_list",
    },
  };
  assert.equal(executionHeading(execution), "同参数提交记录拦截");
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
