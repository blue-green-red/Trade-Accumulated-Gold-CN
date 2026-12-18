<script setup>
import { computed } from "vue";
import Card from "../components/Card.vue";
import StatusBadge from "../shared/ui/StatusBadge.vue";
import {
  openBank,
  openAccount,
  selectView,
  navigate,
} from "../composables/dashboard.js";
import { accountTotals, latestAdvice } from "../features/accounts/summary.js";
import {
  executionHeading,
  observationTime,
  automationState,
} from "../features/execution/presentation.js";
import {
  num,
  money,
  quantity,
  fmtTime,
  fmtTs,
  actions,
  pastDeadline,
} from "../format.js";
const props = defineProps({ data: Object });
const rows = computed(() => props.data.live_readonly || []);
const totals = computed(() => accountTotals(rows.value));
const latest = computed(() => latestAdvice(rows.value));
const active = computed(
  () =>
    latest.value &&
    latest.value.connected &&
    !pastDeadline(latest.value) &&
    (latest.value.action_status || latest.value.status) === "current",
);
const state = computed(() =>
  automationState(props.data.desktop_auto_orders_control),
);
const executions = computed(() =>
  Object.entries(props.data.desktop_execution || {}),
);
const bank = computed(() => latest.value?.bank || rows.value[0]?.bank);
const executionBank = computed(() => executions.value[0]?.[0] || bank.value);
const quoteAccount = computed(() =>
  rows.value.find((a) => a.connected && a.quote?.status === "fresh"),
);
const quote = computed(() => quoteAccount.value?.quote);
</script>
<template>
  <section
    id="panel-overview"
    class="page-stack overview-page"
    data-page-ready="true"
  >
    <div class="page-heading">
      <div>
        <div class="eyebrow">账户与执行</div>
        <h1>总览</h1>
      </div>
      <button class="btn-secondary" @click="openAccount()">查看账户 →</button>
    </div>
    <div class="quote-strip">
      <span class="status-dot"></span
      ><span>{{ quote ? quoteAccount.name + "金价" : "京东公共参考价" }}</span
      ><strong
        >{{
          num(
            quote?.sell_price_cny ??
              data.execution?.quote?.price ??
              data.execution?.valuation_quote?.price,
          )
        }}
        <small>元/克</small></strong
      ><span class="sub"
        >{{
          fmtTime(
            quote?.quoted_at ||
              data.execution?.quote?.quote_at ||
              data.execution?.valuation_quote?.quote_at,
          )
        }}{{ quote ? "" : " · 参考报价" }}</span
      ><button class="link-btn" @click="selectView('market', 'prices')">
        走势 →
      </button>
    </div>
    <div class="overview-focus-grid">
      <Card title="账户盈亏" class="focus-card"
        ><template #action
          ><button class="link-btn" @click="openAccount()">
            持仓明细 →
          </button></template
        >
        <div
          class="focus-value"
          :class="
            totals.pnl < 0
              ? 'value-negative'
              : totals.pnl > 0
                ? 'value-positive'
                : ''
          "
        >
          {{ totals.pnl == null ? "待核实" : money(totals.pnl, true) }}
        </div>
        <div class="sub">
          {{ totals.pnlLabel }}<span v-if="!totals.fresh"> · 上次快照</span>
        </div></Card
      >
      <Card title="当前持仓" class="focus-card"
        ><template #action
          ><button class="link-btn" @click="openAccount()">
            持仓明细 →
          </button></template
        >
        <div class="focus-value">{{ quantity(totals.grams) }}</div>
        <div class="sub">
          可卖 {{ quantity(totals.sellable) }} · {{ totals.pendingLabel }}
        </div></Card
      >
      <Card title="最新 AI 结论" class="focus-card"
        ><template #action
          ><button
            v-if="bank"
            class="link-btn"
            @click="openBank(bank, 'advice')"
          >
            详情 →
          </button></template
        >
        <div class="focus-conclusion">
          {{ latest ? actions[latest.action] || "待核对" : "等待分析"
          }}<StatusBadge v-if="latest" :tone="active ? 'neutral' : 'warning'">{{
            active ? "当前建议" : "需复评"
          }}</StatusBadge>
        </div>
        <p class="brief-line">
          {{ latest?.summary || "完成账户同步后，在分析页查看最新判断。" }}
        </p>
        <div class="sub">
          {{
            latest
              ? fmtTs(latest.created_at) +
                " · 新增方案 " +
                (latest.suggested_order_count ?? "未知") +
                " 笔"
              : "尚无建议"
          }}
        </div></Card
      >
      <Card title="挂撤执行结果" class="focus-card"
        ><template #action
          ><button
            v-if="executionBank"
            class="link-btn"
            @click="openBank(executionBank, 'orders')"
          >
            查看 →
          </button></template
        >
        <div class="focus-conclusion execution-headline">
          {{
            executions.length
              ? executionHeading(executions[0][1])
              : totals.pendingLabel
          }}
        </div>
        <div class="sub">
          {{
            executions.length
              ? "更新 " + observationTime(executions[0][1])
              : "实际订单以账户完整明细为准"
          }}
        </div>
      </Card>
    </div>
    <details class="card quiet-details overview-more">
      <summary>账户明细与运行动态</summary>
      <div class="grid-2">
        <div v-for="a in rows" :key="a.bank" class="overview-bank">
          <div class="section-title">
            <strong>{{ a.name }}</strong
            ><StatusBadge :tone="a.connected ? 'success' : 'warning'">{{
              a.connected ? "已同步" : "待更新"
            }}</StatusBadge>
          </div>
          <p class="sub">
            现金 {{ money(a.cash_cny) }} · 采集 {{ fmtTs(a.fetched_at) }}
          </p>
          <button class="link-btn" @click="openBank(a.bank)">持仓明细 →</button>
        </div>
        <div>
          <h3>模型与事件</h3>
          <p v-for="m in data.model_controls || []" :key="m.key" class="sub">
            {{ m.name }} ·
            {{
              !m.enabled
                ? "关闭"
                : m.runtime?.running
                  ? "分析中"
                  : m.runtime?.queued
                    ? "排队中"
                    : "待命"
            }}
          </p>
          <p v-for="e in data.hard_events_24h || []" :key="e.title" class="sub">
            {{ e.time_bj }} {{ e.title }}
          </p>
          <button class="link-btn" @click="navigate('records')">
            分析记录 →
          </button>
        </div>
      </div>
    </details>
  </section>
</template>
<style scoped>
.focus-card {
  position: relative;
}
.focus-card .link-btn::after {
  content: "";
  position: absolute;
  inset: 0;
}
@media (max-width: 700px) {
  .focus-card :deep(.card-head) {
    position: static;
    padding-right: 0;
  }
  .focus-card :deep(.card-head > .link-btn) {
    position: static;
    margin: -10px 0 -10px auto;
  }
}
</style>
