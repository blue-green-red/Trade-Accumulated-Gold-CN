<script setup>
import LiveRiskSummary from "../../components/LiveRiskSummary.vue";
import { num, money, quantity, fmtTs } from "../../format.js";
import { clock } from "../../clock.js";
import { cashNote } from "./presentation.js";
defineProps({ a: Object });
const quoteCurrent = (a) =>
  a.connected &&
  a.quote?.status !== "historical" &&
  a.quote?.quoted_at &&
  clock.value - new Date(a.quote.quoted_at).getTime() >= -30000 &&
  clock.value - new Date(a.quote.quoted_at).getTime() <= 180000;
</script>
<template>
  <div class="live-gold-label">黄金持仓</div>
  <div class="live-gold-value">{{ quantity(a.total_grams) }}</div>
  <div class="live-holding-meta">
    <span>可卖 {{ quantity(a.sellable_grams) }}</span
    ><span
      >冻结
      {{
        a.frozen_grams == null ? "页面未提供" : quantity(a.frozen_grams)
      }}</span
    >
  </div>
  <div class="live-holding-meta">
    {{ a.average_cost_label || "成本均价" }}
    {{
      a.average_cost_cny == null
        ? "页面未提供"
        : num(a.average_cost_cny) + " 元/克"
    }}
  </div>
  <details v-if="a.tracked_tranches?.length" class="live-quote">
    <summary>新增持仓批次</summary>
    <p v-for="batch in a.tracked_tranches" :key="batch.observed_at" class="sub">
      {{ fmtTs(batch.observed_at) }} 观察到增加
      {{ quantity(batch.added_grams) }}，剩余
      {{
        batch.remaining_min_grams === batch.remaining_max_grams
          ? quantity(batch.remaining_min_grams)
          : `${num(batch.remaining_min_grams, 4)}–${num(batch.remaining_max_grams, 4)} 克`
      }}。
      <span v-if="batch.net_drawdown_cny_per_gram != null">
        较已观察峰值回撤
        {{ num(batch.net_drawdown_cny_per_gram) }} 元/克。
      </span>
      <span v-if="batch.risk_exit_cny != null">
        退出参考 {{ num(batch.risk_exit_cny) }} 元/克{{
          batch.exit_boundary_reached ? "，已触及" : ""
        }}。
      </span>
    </p>
  </details>
  <div class="live-balances">
    <div class="live-metric">
      <div class="live-metric-label">
        {{
          a.cash_source === "user_declared_full_position"
            ? "可用现金 · 用户声明"
            : "电子户可用现金"
        }}
      </div>
      <div class="live-metric-value">
        {{ a.cash_cny == null ? "待核实" : money(a.cash_cny) }}
      </div>
      <div class="live-metric-note">{{ cashNote(a) }}</div>
    </div>
    <div class="live-metric">
      <div class="live-metric-label">
        {{ a.source === "desktop" ? "持仓收益" : "浮动盈亏估算" }}
      </div>
      <div
        class="live-metric-value"
        :class="
          a.holding_pnl_cny > 0
            ? 'live-pnl-positive'
            : a.holding_pnl_cny < 0
              ? 'live-pnl-negative'
              : ''
        "
      >
        {{ money(a.holding_pnl_cny, true) }}
      </div>
      <div v-if="a.source === 'desktop'" class="live-metric-note">
        {{
          a.holding_pnl_cny == null
            ? "页面收益未读取到，不代表零收益"
            : "京东金融桌面版显示值"
        }}
      </div>
      <div v-else class="live-metric-note">
        未扣卖费 ·
        {{ quoteCurrent(a) ? "按银行金价" : "按历史金价估算或缺报价" }}
      </div>
    </div>
  </div>
  <div class="live-quote">
    <div class="live-section-heading">
      <span>银行金价 · 元/克</span
      ><span class="live-state" :class="quoteCurrent(a) ? 'fresh' : 'warn'">{{
        quoteCurrent(a)
          ? "3分钟内报价"
          : a.quote || a.display_price
            ? "历史报价"
            : "报价未知"
      }}</span>
    </div>
    <div class="live-quote-price">
      <strong>{{
        num(
          a.quote?.sell_price_cny ??
            a.quote?.buy_price_cny ??
            a.display_price?.price_cny,
        )
      }}</strong>
      <span class="sub">买卖同价</span>
    </div>
    <div class="live-quote-time">
      {{
        a.source === "desktop" && (a.quote || a.display_price)
          ? "桌面采集 " +
            fmtTs(a.quote?.quoted_at ?? a.display_price?.observed_at) +
            " · 北京时间"
          : a.quote
            ? "报价时刻 " + fmtTs(a.quote.quoted_at) + " · 北京时间"
            : "未取得该银行报价，不使用其他银行价格替代"
      }}
    </div>
  </div>
  <details class="quiet-details">
    <summary>账户估值与风险预算</summary>
    <p v-if="a.cash_cny == null" class="sub">
      电子户余额待核实，当前仓位比例、账户净值与风险预算暂不计算；黄金克重和报价单独更新。
    </p>
    <LiveRiskSummary
      :risk="a.account_risk"
      :profile="a.risk_profile"
      :position="a.position_pct"
    />
  </details>
</template>
