<script setup>
import { computed } from "vue";
import { fmtTs } from "../../format.js";
import {
  orderTerms,
  orderNames,
  observedOrderState,
  proposalProgress,
} from "./presentation.js";
import { clock } from "../../clock.js";
import StatusBadge from "../../shared/ui/StatusBadge.vue";
const props = defineProps({
  order: { type: Object, required: true },
  source: { type: String, default: "observed" },
  fresh: Boolean,
  verifiedAt: String,
  adviceId: Number,
  index: Number,
  execution: Object,
  active: { type: Boolean, default: true },
});
const terms = computed(() => orderTerms(props.order));
const state = computed(() =>
  props.source === "observed"
    ? observedOrderState(props.order, props.fresh, clock.value)
    : proposalProgress(props.order, props),
);
</script>
<template>
  <article class="order-summary" :class="'order-source-' + source">
    <div class="order-summary-head">
      <span class="eyebrow"
        >{{ source === "observed" ? "京东订单" : "AI 建议方案" }} ·
        {{ orderNames[order.kind] || "条件单" }}</span
      ><slot name="heading" />
    </div>
    <div class="order-terms">
      <div v-for="term in terms" :key="term.label">
        <span>{{ term.label }}</span
        ><strong>{{ term.value }}</strong>
      </div>
      <small>元/克</small>
    </div>
    <div class="order-summary-status">
      <StatusBadge :tone="state.tone">{{ state.label }}</StatusBadge
      ><span v-if="state.at || verifiedAt" class="sub"
        >{{ source === "observed" || state.at ? "核对／更新" : "同步" }}
        {{ fmtTs(state.at || verifiedAt) }}</span
      >
    </div>
    <div class="sub">
      截止 {{ fmtTs(order.expires_at)
      }}<span v-if="state.inferred"> · 参数与时间关联，需核对回执</span>
    </div>
    <slot />
  </article>
</template>
