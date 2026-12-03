<script setup>
import { computed } from "vue";
import {
  pending,
  actionErrors,
  toggleDesktopAutoOrders,
} from "../../composables/dashboard.js";
import { automationState } from "./presentation.js";
import StatusBadge from "../../shared/ui/StatusBadge.vue";
const props = defineProps({ control: Object });
const state = computed(() => automationState(props.control));
</script>
<template>
  <section
    v-if="control"
    id="automation-control"
    class="automation-control"
    aria-label="自动挂撤控制"
  >
    <div class="automation-main">
      <div>
        <div class="eyebrow">执行控制 · 本机全部银行</div>
        <h2>AI 自动挂撤单</h2>
      </div>
      <button
        type="button"
        class="toggle-switch"
        role="switch"
        aria-label="AI 自动挂撤单"
        :aria-checked="!!control.enabled"
        :disabled="control.preview || pending['desktop-auto-orders']"
        @click="toggleDesktopAutoOrders(!control.enabled)"
      >
        <span class="toggle-track"><span></span></span
        ><strong>{{
          pending["desktop-auto-orders"]
            ? "保存中…"
            : control.enabled
              ? "已开启"
              : "已关闭"
        }}</strong>
      </button>
    </div>
    <div class="automation-feedback" role="status">
      <StatusBadge :tone="state.tone">{{ state.label }}</StatusBadge
      ><span class="sub"
        >模型
        {{
          control.model_enabled === false
            ? "已关闭"
            : control.model_enabled === true
              ? "已开启"
              : "状态待核实"
        }}</span
      >
    </div>
    <p
      v-if="actionErrors['desktop-auto-orders'] || control.worker_message"
      class="inline-error"
      role="alert"
    >
      {{ actionErrors["desktop-auto-orders"] || control.worker_message }}
    </p>
    <details class="quiet-details">
      <summary>生效范围与规则</summary>
      <p class="sub">
        仅处理开启后的新建议。关闭后继续采集账户，不会撤销京东已有条件单；已开始的操作继续核实。设置已保存与连接层已应用分别显示。
      </p>
    </details>
  </section>
</template>
