<script setup>
import { computed } from "vue";
import { executionSummary } from "./presentation.js";
import { fmtTs } from "../../format.js";
import StatusBadge from "../../shared/ui/StatusBadge.vue";
const props = defineProps({ execution: Object });
const summary = computed(() => executionSummary(props.execution));
</script>
<template>
  <section v-if="execution" class="execution-status" aria-label="本轮挂撤结果">
    <div class="section-title">
      <h3>本轮挂撤结果</h3>
      <StatusBadge :tone="summary.tone">{{ summary.label }}</StatusBadge>
    </div>
    <div v-if="summary.adviceId" class="sub">
      分析 #{{ summary.adviceId }} · 更新 {{ fmtTs(summary.at) }}
    </div>
    <p v-if="summary.detail" class="inline-error">{{ summary.detail }}</p>
  </section>
</template>
