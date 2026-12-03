<script setup>
import { computed } from "vue";
import AdviceResearch from "../features/analysis/AdviceResearch.vue";
import ProposedOrders from "../features/execution/ProposedOrders.vue";
import {
  actions,
  modelNames,
  quantity,
  num,
  signed,
  fmtTs,
  pastDeadline,
} from "../format";
const props = defineProps({
  account: Object,
  advice: Object,
  quoteFresh: Boolean,
  desktop: Boolean,
  execution: Object,
  automatic: Boolean,
  section: { type: String, default: "advice" },
});
const states = {
  current: "当前建议",
  review_required: "建议需核对",
  expired: "建议已到期",
  superseded: "已由新分析替换",
  account_changed: "账户已变化 · 需重分析",
  data_unavailable: "账户数据待更新",
};
const orderStates = {
  pending: "已挂单 · 等待成交",
  partially_filled: "部分成交",
  filled: "已成交",
  cancelled: "已撤单",
  expired: "条件单已到期",
  failed: "挂单失败",
  unknown: "状态待核对",
};
const monitorStates = {
  monitoring: "监控中",
  queued: "已触发 · 待复评",
  reviewed: "已触发 · 已纳入复评",
  plan_reviewed: "本计划已复评",
  latched: "持续满足 · 不重复触发",
  price_limit_exceeded: "已超过买价上限 · 本轮放弃",
  pullback_lost: "已跌穿回踩区间 · 本轮放弃",
  market_closed: "休市暂停",
  expired: "已到期",
  superseded: "已由新分析替换",
  account_changed: "账户或委托变化 · 已失效",
  data_unavailable: "等待新鲜报价或挂单明细",
  order_inactive: "目标挂单已结束或待更新",
  review_required: "需核对",
};
const confirmationStages = {
  touched: "已触价 · 等待回升或回踩",
  retest: "已回踩 · 等待收复观察价",
  holding: "已达到观察价 · 正在计时",
  breakout_failed: "突破失守 · 等待再次突破",
};
const state = computed(() =>
  pastDeadline(props.advice)
    ? "expired"
    : ["current", "review_required"].includes(props.advice.status) &&
        !props.account.connected
      ? "data_unavailable"
      : props.advice.status,
);
const partState = computed(() =>
  state.value === "review_required"
    ? props.advice.action_status || state.value
    : state.value,
);
const stateLabel = computed(() =>
  state.value === "review_required" && partState.value === "current"
    ? "部分建议需核对"
    : states[state.value] || "状态待核对",
);
const symbol = {
  at_or_above: "≥",
  at_or_below: "≤",
  reference: "参考价",
  none: "未设价格条件",
};
const original = (item) =>
  item.input_order ||
  (props.account.pending_orders?.records || []).find(
    (o) => o.order_key === item.order_key,
  ) ||
  {};
const terms = (o) => {
  const prices =
    o.kind === "take_profit_stop_loss"
      ? `止盈 ≥ ${o.price_cny == null ? "待确认" : num(o.price_cny)} / 止损 ≤ ${o.loss_price_cny == null ? "待确认" : num(o.loss_price_cny)} 元/克`
      : `${symbol[o.price_condition] || "参考"} ${o.price_cny == null ? "价格待确认" : num(o.price_cny) + " 元/克"}`;
  return `${actions[o.action] || ""}${quantity(o.grams)} · ${prices}`;
};
const itemState = (item) =>
  partState.value !== "current"
    ? partState.value
    : item.state || "review_required";
const conditionState = (c) =>
  partState.value !== "current" && !c.monitoring?.expires_at
    ? partState.value
    : !props.quoteFresh
      ? "data_unavailable"
      : c.monitoring?.status;
const conditionHeading = (c) => {
  if (c.bank_breakout?.earlier_high)
    return `更早高位 ${num(c.price_cny)} 元/克`;
  if (c.bank_breakout) return `突破 ${num(c.price_cny)} 元/克后观察`;
  const floor = c.buy_review?.zone?.floor_cny;
  if (floor != null) {
    const label =
      { deep: "深回调区间", shallow: "浅回调区间" }[c.pullback_depth] ||
      "回调区间";
    return c.condition === "at_or_above"
      ? `突破 ${num(c.price_cny)} 元/克后等回踩`
      : `${label} ${num(floor)}–${num(c.price_cny)} 元/克`;
  }
  return `${props.account.name}金价 ${symbol[c.condition]} ${num(c.price_cny)} 元/克`;
};
const associated = (c) =>
  (props.account.pending_orders?.records || []).find(
    (o) => o.order_key === c.order_key,
  );
const thesisStates = {
  new: "首次判断",
  valid: "原假设仍成立",
  weakened: "原假设已削弱",
  invalidated: "原假设已失效",
};
</script>
<template>
  <article
    class="live-advice"
    :class="{
      inactive: [
        'expired',
        'superseded',
        'account_changed',
        'data_unavailable',
      ].includes(state),
      'needs-review': state === 'review_required',
    }"
  >
    <div class="live-advice-heading">
      <strong
        >{{ modelNames[advice.analyst] || advice.analyst }} ·
        {{
          section === "orders"
            ? "挂单复评"
            : advice.position_path?.state === "boundary_reached" &&
                advice.action === "buy"
              ? "买入已暂停 · 待复评"
              : (actions[advice.action] || "待核对") + "建议"
        }}</strong
      ><span class="live-advice-status">{{ stateLabel }}</span>
    </div>
    <p class="brief-line">{{ advice.reason || "本轮挂撤方案见下方。" }}</p>
    <template v-if="section !== 'orders'">
      <AdviceResearch
        :advice="advice"
        :part-state="partState"
        :quote-fresh="quoteFresh"
      />
    </template>
    <ProposedOrders
      :account="account"
      :advice="advice"
      :desktop="desktop"
      :execution="execution"
      :automatic="automatic"
      :active="partState === 'current'"
    />
    <div
      v-if="
        advice.schema_version >= 2 || Array.isArray(advice.order_management)
      "
      class="live-structured"
    >
      <div class="live-section-heading" style="margin-top: 12px">
        <strong>挂单处理建议</strong
        ><span class="sub">{{
          automatic
            ? "自动挂撤已开启，实际结果见执行记录"
            : "按账户执行设置处理"
        }}</span>
      </div>
      <div v-if="!advice.order_management?.length" class="sub">
        本轮没有挂单处理建议
      </div>
      <div
        v-for="item in advice.order_management || []"
        :key="item.order_key"
        class="live-quote"
      >
        <div class="live-section-heading">
          <strong>{{
            { keep: "保留原单", cancel: "建议撤单", replace: "建议改单" }[
              item.action
            ] || "处理建议待核对"
          }}</strong
          ><span class="sub">{{
            itemState(item) === "current"
              ? item.action === "keep"
                ? "建议保留，尚待成交"
                : automatic
                  ? "等待连接层核实处理"
                  : "等待确认处理"
              : states[itemState(item)] ||
                monitorStates[itemState(item)] ||
                "状态待更新"
          }}</span>
        </div>
        <div class="sub">原单：{{ terms(original(item)) }}</div>
        <div v-if="original(item).status === 'partially_filled'" class="sub">
          原单已有部分成交 · 已成交
          {{ quantity(original(item).filled_grams) }} · 未成交
          {{
            original(item).grams != null && original(item).filled_grams != null
              ? quantity(
                  Math.max(
                    0,
                    original(item).grams - original(item).filled_grams,
                  ),
                )
              : "待核对"
          }}
        </div>
        <div class="sub">
          京东原单有效至 {{ fmtTs(original(item).expires_at) }}
        </div>
        <div v-if="item.action === 'replace'" class="live-advice-check">
          修改后：{{
            terms({
              ...item.effective_replacement,
              action: original(item).action,
            })
          }}
          · 有效至 {{ fmtTs(item.effective_replacement?.expires_at) }}
        </div>
        <div class="live-advice-reason">{{ item.reason }}</div>
        <div
          v-for="check in item.checks || []"
          :key="check"
          class="live-advice-check"
        >
          需核对：{{ check }}
        </div>
      </div>
      <details class="quiet-details">
        <summary>价格触发复评条件</summary>
        <div class="live-section-heading" style="margin-top: 14px">
          <strong>价格触发复评</strong>
        </div>
        <div v-if="!advice.review_conditions?.length" class="sub">
          本轮未设置价格复评条件，沿用其他事件和周期调度。
        </div>
        <div v-else class="sub">达到观察条件会排队重新分析。</div>
        <div
          v-for="(c, i) in advice.review_conditions || []"
          :key="i"
          class="live-quote"
        >
          <div class="live-section-heading">
            <strong>{{ conditionHeading(c) }}</strong
            ><span class="sub">{{
              (conditionState(c) === "monitoring"
                ? confirmationStages[c.monitoring?.confirmation_stage]
                : null) ||
              monitorStates[conditionState(c)] ||
              states[conditionState(c)] ||
              "等待监控同步"
            }}</span>
          </div>
          <div v-if="c.order_key" class="sub">
            {{
              associated(c)
                ? "关联原单：" + terms(associated(c))
                : "关联挂单已不在当前待成交明细中"
            }}
          </div>
          <div class="live-advice-reason">{{ c.reason }}</div>
          <div v-if="c.monitoring?.renewed_pullback" class="sub">
            本行近期回补报价已提高，触价后重新评估。
          </div>
          <div v-if="c.bank_breakout" class="sub">
            突破后至少
            {{ c.monitoring?.continuation_min_quotes ?? 3 }} 笔买价在高位上方，
            跨满
            {{ c.monitoring?.continuation_minutes ?? 3 }}
            分钟且刷新突破后的高点时复评。
            <template v-if="!c.bank_breakout.earlier_high">
              突破后回踩 {{ num(c.price_cny) }}–{{
                num(c.bank_breakout.retest_ceiling_cny)
              }}
              元/克，守住 {{ num(c.price_cny) }} 元/克满
              {{ c.bank_breakout.hold_minutes }} 分钟后复评。
            </template>
          </div>
          <div v-if="c.buy_review?.zone && !c.checks?.length" class="sub">
            <template v-if="c.condition === 'at_or_above'">
              回踩观察区 {{ num(c.buy_review.zone.floor_cny) }}–{{
                num(c.price_cny)
              }}
              元/克。
            </template>
            买价守住 {{ num(c.buy_review.recovery_price_cny) }} 元/克满
            {{ c.buy_review.hold_minutes }} 分钟<template
              v-if="c.condition === 'at_or_above'"
              >、且不超过
              {{ num(c.buy_review.max_buy_price_cny) }} 元/克</template
            >，再评估{{
              c.buy_review.grams == null
                ? "是否加仓及数量"
                : "是否买入 " + quantity(c.buy_review.grams)
            }}。跌穿区间下缘则放弃。
            <template v-if="c.condition === 'at_or_below'">
              超过原买价上限
              {{ num(c.buy_review.max_buy_price_cny) }}
              元/克时，守稳后按新报价重新估价。
            </template>
            {{ c.buy_review.zone.basis }}
          </div>
          <div v-if="c.monitoring?.above_original_buy_cap" class="sub">
            最新报价已超过原买价上限，按新报价复评。
          </div>
          <div v-else-if="c.buy_review && !c.checks?.length" class="sub">
            {{
              c.condition === "at_or_above"
                ? "突破后等回踩"
                : "回调触价后等回升"
            }}， 买价守住 {{ num(c.buy_review.recovery_price_cny) }} 元/克满
            {{ c.buy_review.hold_minutes }} 分钟，再评估{{
              c.buy_review.grams == null
                ? "是否加仓及数量"
                : "是否买入 " + quantity(c.buy_review.grams)
            }}。触价后若超过
            {{ num(c.buy_review.max_buy_price_cny) }} 元/克，本轮放弃。
          </div>
          <div v-if="c.monitoring?.last_quote_at" class="live-quote-time">
            最近监测 {{ num(c.monitoring.last_price_cny) }} 元/克 ·
            {{ fmtTs(c.monitoring.last_quote_at) }}
          </div>
          <div v-if="c.monitoring?.triggered_at" class="live-quote-time">
            {{
              c.monitoring.confirmation_mode === "continuation"
                ? "持续走高触发"
                : "触发时间"
            }}
            {{ fmtTs(c.monitoring.triggered_at) }}
          </div>
          <div v-if="c.monitoring?.expires_at || advice.expires_at" class="sub">
            观察截止 {{ fmtTs(c.monitoring?.expires_at || advice.expires_at) }}
          </div>
        </div>
      </details>
    </div>
    <div v-else class="live-advice-check">
      本条旧分析未提供结构化挂单处理或价格复评条件，待下一轮更新。
    </div>
    <div
      v-if="advice.execution_progress?.orders?.length"
      class="live-advice-check"
    >
      {{ orderStates[advice.execution_progress.status] || "执行进度待核对" }} ·
      {{
        advice.execution_progress.match === "similar_parameters"
          ? "发现相近挂单，参数有调整"
          : "按参数与时间匹配，仅为关联推断"
      }}
      · {{ quantity(advice.execution_progress.orders[0].grams) }} ·
      {{ num(advice.execution_progress.orders[0].price_cny) }} 元/克
    </div>
    <div v-if="state === 'expired'" class="live-advice-check">
      {{
        ["pending", "partially_filled"].includes(
          advice.execution_progress?.status,
        )
          ? "原建议已到期；京东条件单仍待成交，以条件单自身有效期为准。"
          : "建议有效期已结束；买卖建议会按数据与调度条件排队复评。"
      }}
    </div>
    <div v-if="state === 'account_changed'" class="live-advice-check">
      持仓、资金或条件单已变化，请结合执行进度等待重新评估。
    </div>
    <div v-if="state === 'data_unavailable'" class="live-advice-check">
      账户数据待刷新，暂勿沿用此建议。
    </div>
    <div
      v-for="check in advice.checks || []"
      :key="check"
      class="live-advice-check"
    >
      需核对：{{ check }}
    </div>
  </article>
</template>
