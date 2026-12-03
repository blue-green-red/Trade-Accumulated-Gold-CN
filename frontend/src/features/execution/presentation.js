import { fmtTs, num, quantity } from "../../format.js";
export const orderNames = {
  limit_buy: "限价买入",
  limit_sell: "限价卖出",
  take_profit: "止盈卖出",
  stop_loss: "止损卖出",
  take_profit_stop_loss: "止盈止损",
};
export const orderStates = {
  pending: "待成交",
  partially_filled: "部分成交",
  filled: "已成交",
  cancelled: "已撤单",
  expired: "已到期",
  failed: "失败",
  unknown: "待核实",
};
export const workerStates = {
  watching: "等待新建议",
  no_order: "本轮无新增单",
  waiting_desktop: "等待京东页面",
  queued: "已排队",
  plan_unverified: "方案校验未通过",
  order_capacity_reached: "条件单名额已满",
  cancellation_unverified: "撤单校验未通过",
  credential_unavailable: "支付凭据待配置",
  order_already_sent: "同参数提交记录拦截",
  awaiting_verification: "等待京东核实",
  awaiting_fresh_analysis: "等待账户复评",
  verified: "已核对",
  order_removed: "已移出待成交",
  unverified: "页面校验未通过",
  expired: "请求已过期",
  cancelled: "请求已取消",
  confirmation_requested: "已提交，待核实",
  opening: "正在处理京东页面",
};
export function automationState(control) {
  if (!control) return { label: "当前来源不支持自动挂撤", tone: "neutral" };
  if (!control.worker_available)
    return { label: "连接层未连接", tone: "warning" };
  if (!control.applied) return { label: "等待连接层应用", tone: "warning" };
  if (control.enabled && control.model_enabled === false)
    return { label: "模型已关闭", tone: "warning" };
  return { label: "连接层已应用", tone: "success" };
}
export function orderTerms(order) {
  const kind = order.kind;
  const parts = [
    {
      label: kind === "limit_buy" || order.action === "buy" ? "买入" : "卖出",
      value: quantity(order.grams),
    },
  ];
  parts.push({
    label:
      {
        limit_buy: "买入价 ≤",
        limit_sell: "卖出价 ≥",
        take_profit: "止盈 ≥",
        stop_loss: "止损 ≤",
        take_profit_stop_loss: "止盈 ≥",
      }[kind] || "价格",
    value: num(order.price_cny),
  });
  if (kind === "take_profit_stop_loss")
    parts.push({ label: "止损 ≤", value: num(order.loss_price_cny) });
  return parts;
}
export function observationResult(execution) {
  const request = execution?.request,
    observation = execution?.observation;
  if (!request || !observation?.verified_at || request.id !== observation.id)
    return null;
  return (
    {
      observed_in_waiting_list: "京东已核实 · 待成交",
      removed_from_waiting_list: "京东已核实 · 已移出待成交",
      absent_from_waiting_list: "京东未查到该新单",
      still_in_waiting_list: "京东原单仍在待成交",
    }[observation.verification_result] || null
  );
}
export function proposalProgress(
  order,
  { adviceId, index, execution, active = true } = {},
) {
  const request = execution?.request;
  const matched =
    request &&
    request.advice_id === adviceId &&
    request.order_index === index &&
    request.plan?.kind === order.kind &&
    request.action !== "cancel_limit_order";
  if (matched) {
    const result = observationResult(execution);
    if (result)
      return {
        label: result,
        tone:
          execution.observation.verification_result ===
          "observed_in_waiting_list"
            ? "success"
            : "warning",
        at: execution.observation.verified_at,
        inferred: false,
        verified:
          execution.observation.verification_result ===
          "observed_in_waiting_list",
      };
    return {
      label: workerStates[request.status] || "执行结果待核实",
      tone: "warning",
      at: request.finished_at || request.started_at || request.requested_at,
      inferred: false,
    };
  }
  const automatic = execution?.automatic;
  if (
    automatic?.advice_id === adviceId &&
    [
      "order_already_sent",
      "plan_unverified",
      "credential_unavailable",
      "order_capacity_reached",
      "unverified",
    ].includes(automatic.status)
  )
    return {
      label: "本轮处理受阻 · " + workerStates[automatic.status],
      tone: "warning",
      at: automatic.at,
    };
  const progress = order.execution_progress;
  if (progress?.orders?.length)
    return {
      label: (orderStates[progress.status] || "发现相近委托") + " · 关联推断",
      tone: "neutral",
      inferred: true,
    };
  if (!active) return { label: "旧建议 · 等待复评", tone: "neutral" };
  if (order.checks?.length) return { label: "参数需核对", tone: "warning" };
  return { label: "AI 建议方案 · 尚未核实执行", tone: "neutral" };
}
export function observedOrderState(order, fresh, now = Date.now()) {
  if (!fresh) return { label: "上次记录 · 状态待核实", tone: "warning" };
  if (
    order.status === "pending" &&
    order.expires_at &&
    new Date(order.expires_at).getTime() <= now
  )
    return { label: "有效期已过 · 待同步", tone: "warning" };
  return {
    label: "京东已核实 · " + (orderStates[order.status] || "待核实"),
    tone: ["pending", "filled"].includes(order.status) ? "success" : "neutral",
  };
}
export function executionHeading(execution) {
  if (
    execution?.automatic?.advice_id > (execution?.request?.advice_id || 0) &&
    [
      "order_already_sent",
      "plan_unverified",
      "credential_unavailable",
      "order_capacity_reached",
      "unverified",
    ].includes(execution.automatic.status)
  )
    return workerStates[execution.automatic.status];
  return (
    observationResult(execution) ||
    workerStates[execution?.request?.status] ||
    workerStates[execution?.automatic?.status] ||
    "尚无执行记录"
  );
}
export function observationTime(execution) {
  if (execution?.automatic?.advice_id > (execution?.request?.advice_id || 0))
    return fmtTs(execution.automatic.at);
  return fmtTs(
    execution?.observation?.verified_at ||
      execution?.request?.finished_at ||
      execution?.automatic?.at,
  );
}
