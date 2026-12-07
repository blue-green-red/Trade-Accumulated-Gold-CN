import { pendingSnapshot, pendingLabel } from "./presentation.js";

export function accountTotals(rows = []) {
  const sum = (key) =>
    rows.length &&
    rows.every((a) => typeof a[key] === "number" && Number.isFinite(a[key]))
      ? rows.reduce((n, a) => n + a[key], 0)
      : null;
  const bases = new Set(
    rows.map((a) =>
      a.source === "desktop"
        ? "desktop"
        : a.holding_pnl_basis || "estimated_gross",
    ),
  );
  const pending = rows.map((a) => pendingSnapshot(a));
  const verified = pending.length > 0 && pending.every((p) => p.count != null);
  const known = pending.length > 0 && pending.every((p) => p.last != null);
  const count = verified ? pending.reduce((n, p) => n + p.count, 0) : null;
  const last = known ? pending.reduce((n, p) => n + p.last, 0) : null;
  return {
    grams: sum("total_grams"),
    sellable: sum("sellable_grams"),
    cash: sum("cash_cny"),
    pnl: bases.size <= 1 ? sum("holding_pnl_cny") : null,
    pending: count,
    pendingLabel: pendingLabel({ count, last }),
    pnlLabel:
      bases.size > 1
        ? "盈亏口径不同，分账户查看"
        : bases.has("desktop")
          ? "京东显示持仓收益"
          : "浮动盈亏估算 · 未扣卖费",
    fresh: !!rows.length && rows.every((a) => a.connected),
  };
}
export function latestAdvice(rows = []) {
  return rows
    .flatMap((account) =>
      (account.advice_summary || []).map((advice) => ({
        ...advice,
        bank: account.bank,
        bankName: account.name,
        connected: account.connected,
      })),
    )
    .sort(
      (a, b) =>
        (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0),
    )[0];
}
