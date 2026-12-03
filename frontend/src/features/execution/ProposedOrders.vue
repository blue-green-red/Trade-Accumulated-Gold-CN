<script setup>
import { ref, computed } from "vue";
import OrderSummary from "./OrderSummary.vue";
import OrderImpact from "../../components/OrderImpact.vue";
import { orderNames, proposalProgress } from "./presentation.js";
import { fmtTs, pastDeadline } from "../../format.js";
import {
  pending,
  actionErrors,
  openDesktopReview,
} from "../../composables/dashboard.js";
const props = defineProps({
  account: Object,
  advice: Object,
  desktop: Boolean,
  execution: Object,
  automatic: Boolean,
  active: Boolean,
});
const batch = computed(() => {
  const orders = props.advice.suggested_orders || [];
  const states = orders.map((order, index) =>
    proposalProgress(order, {
      adviceId: props.advice.id,
      index,
      execution: props.execution,
      active: props.active,
    }),
  );
  const verified = states.filter((s) => s.verified).length;
  return { total: orders.length, verified, other: orders.length - verified };
});
const draft = ref(null),
  index = ref(null),
  message = ref("");
async function prepare(i, kind) {
  index.value = i;
  draft.value = null;
  message.value = "";
  draft.value = await openDesktopReview(props.account.bank, "prepare_" + kind, {
    advice_id: props.advice.id,
    order_index: i,
  });
}
async function confirm() {
  const current = draft.value;
  draft.value = null;
  const result = await openDesktopReview(
    props.account.bank,
    "confirm_" + current.plan.kind,
    { draft_id: current.id },
  );
  message.value = result
    ? result.order_submitted
      ? "已发起提交，实际结果见待成交明细。"
      : "请在京东窗口核对处理结果。"
    : "";
}
</script>
<template>
  <section class="live-proposals" aria-label="本轮条件单建议">
    <div class="section-title">
      <h3>本轮新增条件单方案</h3>
      <span class="sub"
        >{{ advice.suggested_orders?.length || 0 }} 笔 · 分析 #{{
          advice.id
        }}</span
      >
    </div>
    <p v-if="batch.total > 1" class="sub" role="status">
      {{ batch.verified }} 笔回执已核实，{{
        batch.other
      }}
      笔待核实／未完成；逐笔状态见下方。
    </p>
    <p v-if="!advice.suggested_orders?.length" class="sub">
      本轮没有新增方案。文字中的复评价位不等于已提交委托。
    </p>
    <OrderSummary
      v-for="(order, i) in advice.suggested_orders || []"
      :key="i"
      :order="order"
      source="proposal"
      :advice-id="advice.id"
      :index="i"
      :execution="execution"
      :active="active && !pastDeadline(order)"
    >
      <p v-for="check in order.checks || []" :key="check" class="inline-error">
        需核对：{{ check }}
      </p>
      <details class="quiet-details">
        <summary>方案依据与账户影响</summary>
        <p class="sub">{{ order.reason }}</p>
        <OrderImpact :effects="order.account_effects" :kind="order.kind" />
      </details>
      <template
        v-if="
          desktop &&
          !automatic &&
          active &&
          advice.lifecycle_status === 'current' &&
          !order.checks?.length &&
          !pastDeadline(order)
        "
      >
        <button
          class="btn-secondary"
          :disabled="pending['desktop-review']"
          @click="prepare(i, order.kind)"
        >
          预填京东{{ orderNames[order.kind] }}
        </button>
        <div v-if="index === i" class="sub" role="status">
          <template v-if="draft"
            >请核对 {{ draft.plan.grams }} 克 ·
            {{ draft.plan.price }} 元/克<span v-if="draft.plan.loss_price">
              · 止损 {{ draft.plan.loss_price }}</span
            >
            · 截止 {{ fmtTs(draft.plan.deadline)
            }}<button
              class="btn-secondary"
              :disabled="pending['desktop-review']"
              @click="confirm"
            >
              确认{{ orderNames[order.kind] }}
            </button></template
          >{{ actionErrors["desktop-review"] || message }}
        </div>
      </template>
    </OrderSummary>
  </section>
</template>
