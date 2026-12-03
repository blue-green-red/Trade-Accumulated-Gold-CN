// Synthetic presentation data. No credentials, account identifiers or live requests.
export function previewData(view = "", scenario = "normal") {
  const now = new Date().toISOString(),
    deadline = new Date(Date.now() + 86400000).toISOString();
  const stale = scenario === "stale",
    partial = scenario === "partial",
    offline = scenario === "offline";
  const at = stale ? new Date(Date.now() - 3600000).toISOString() : now;
  const order = {
    order_key: "demo-order",
    kind: "take_profit_stop_loss",
    action: "sell",
    status: "pending",
    grams: 100,
    price_cny: 816,
    loss_price_cny: 795.09,
    expires_at: deadline,
  };
  const advice = {
    id: 42,
    analyst: "codex",
    created_at: now,
    expires_at: null,
    status: "current",
    action_status: "current",
    lifecycle_status: "current",
    schema_version: 5,
    action: "hold",
    reason: "保留现仓参与行情，分批调整保护；关键依据和费用测算可展开查看。",
    suggested_orders: [
      { ...order, checks: [], reason: "演示条件单的排版与处理状态。" },
      ...(partial
        ? [
            {
              ...order,
              kind: "limit_buy",
              action: "buy",
              price_cny: 780,
              grams: 1,
              loss_price_cny: null,
            },
          ]
        : []),
    ],
    order_management: [],
    checks: [],
    review_conditions: [],
  };
  const account = {
    bank: "zheshang",
    name: "浙商积存金",
    source: "desktop",
    status: stale ? "stale" : "fresh",
    connected: !stale,
    fetched_at: at,
    total_grams: 360.0014,
    sellable_grams: 260.0014,
    frozen_grams: null,
    cash_cny: stale ? null : 620000,
    holding_pnl_cny: -1260.55,
    average_cost_cny: 807,
    pending_order_count: stale ? null : 1,
    quote: {
      status: stale ? "historical" : "fresh",
      buy_price_cny: 803.5,
      sell_price_cny: 803.5,
      quoted_at: at,
    },
    pending_orders: {
      status: stale ? "stale" : "fresh",
      complete: !stale,
      records: [order],
    },
    component_times: { pending_orders: at },
    advice: [advice],
    advice_summary: [
      {
        ...advice,
        summary: advice.reason,
        suggested_order_count: partial ? 1 : 0,
      },
    ],
    official_url: "https://jdjr.jd.com/",
  };
  const control = {
    preview: true,
    enabled: true,
    applied: !offline,
    worker_available: !offline,
    worker_mode: "auto_orders",
    model_enabled: true,
  };
  const request = {
    id: "demo-request",
    advice_id: 42,
    order_index: 0,
    action: "execute_take_profit_stop_loss",
    status: "confirmation_requested",
    requested_at: now,
    started_at: now,
    finished_at: now,
    returned_home: true,
    plan: {
      kind: "take_profit_stop_loss",
      price: "816.00",
      grams: "100",
      loss_price: "795.09",
      deadline,
    },
  };
  const execution = {
    request,
    observation: {
      id: "demo-request",
      verified_at: now,
      verification_result: "observed_in_waiting_list",
    },
    automatic: {
      advice_id: 42,
      status: partial ? "credential_unavailable" : "awaiting_fresh_analysis",
      at: now,
    },
  };
  return {
    page: "overview",
    preview: true,
    generated_at: now,
    trading_mode: "live_only",
    snapshot: { ts: now, market_open: true },
    live_readonly: [account],
    live_account: account,
    bank_view: view.split("/").at(-1) || "holdings",
    account_view: "live",
    desktop_auto_orders_control: control,
    desktop_execution: { zheshang: execution },
    live_readonly_sync: {
      source: "desktop",
      status: stale ? "unavailable" : "completed",
      at,
    },
    ai: {
      enabled: true,
      analysts: [
        {
          analyst: "codex",
          name: "Codex",
          ts: now,
          model: "固定数据演示",
          bias_short: "neutral",
          bias_long: "bullish",
          confidence: "medium",
          summary: "这是合成研究摘要，用于验证页面展示，不代表真实行情判断。",
          drivers: [],
          sources: [],
          upcoming_events: [],
          live_advice_count: 1,
          action_counts: {},
        },
      ],
    },
    model_controls: [
      {
        key: "codex",
        name: "Codex",
        enabled: true,
        available: true,
        daily_cap: 120,
        runs_today: 8,
        urgent_reserve: 10,
        runtime: { running: false },
        manual: {},
      },
    ],
    hard_events_24h: [],
    preferences: { notification_configured: false },
    execution: { quote: { price: 803.5, quote_at: now } },
    cadence: { review_minutes: 30, min_move_pct: 0.4, max_idle_minutes: 240 },
  };
}
