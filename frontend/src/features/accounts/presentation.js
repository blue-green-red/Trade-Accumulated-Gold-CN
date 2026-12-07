import { clock } from "../../clock.js";
import { actions, fmtTs, money } from "../../format.js";

export function pendingSnapshot(account, now = clock.value) {
  const part = account.pending_order_summary || account.pending_orders || {};
  const at = part.observed_at || account.component_times?.pending_orders;
  const age = now - Date.parse(at);
  const verified =
    account.connected &&
    part.status === "fresh" &&
    part.complete === true &&
    age >= 0 &&
    age <= 900000;
  const last = Number.isFinite(account.pending_order_count)
    ? account.pending_order_count
    : null;
  return { count: verified ? last : null, last, observedAt: at };
}

export function cashNote(account) {
  const observed = account.cash_observation;
  const at = observed?.observed_at || account.component_times?.cash_balance;
  if (account.cash_cny == null) {
    if (account.cash_source === "user_declaration_invalidated")
      return "账户变化，原现金声明已失效；电子户余额待重新核实。";
    if (observed?.status === "stale" || (account.source === "desktop" && at))
      return `余额待核实 · 上次核实 ${fmtTs(at)}${observed?.amount_cny != null ? " · 当时余额 " + money(observed.amount_cny) : ""}；历史余额不计入当前可用资金。`;
    return "尚未核实电子户余额，不代表余额为零。";
  }
  const label =
    {
      jd_desktop_gold_account: "京东金融桌面版 · 买金专户",
      jd_electronic_account_api: "银行黄金电子户 · 不含绑定银行卡",
      user_declared_full_position: "用户声明",
    }[account.cash_source] || "已核实余额";
  return label + (at ? " · 核实 " + fmtTs(at) : "");
}

export function pendingLabel({ count, last }) {
  return count != null
    ? `已挂 ${count} 笔`
    : last != null
      ? `上次 ${last} 笔 · 待核实`
      : "订单数量待核实";
}

export function recentTrade(trade) {
  if (!trade) return null;
  return {
    at: trade.executed_at ?? trade.transactionTime,
    label: trade.trade_label || actions[trade.action] || "类型待核对",
    grams: trade.grams ?? trade.orderGram,
    amount: trade.display_amount_cny ?? trade.orderAmount,
  };
}
