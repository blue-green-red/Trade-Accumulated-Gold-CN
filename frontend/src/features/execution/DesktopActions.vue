<script setup>
import { ref, computed } from "vue";
import {
  pending,
  actionErrors,
  openDesktopReview,
} from "../../composables/dashboard.js";
const props = defineProps({ bank: String, section: String, desktop: Boolean });
const message = ref("");
const actions = computed(
  () =>
    ({
      holdings: [
        ["market_buy", "打开买入"],
        ["market_sell", "打开卖出"],
      ],
      orders: [
        ["limit_buy", "限价买入"],
        ["limit_sell", "限价卖出"],
        ["take_profit_stop_loss", "止盈止损"],
        ["pending_orders", "查看待成交"],
      ],
    })[props.section] || [],
);
async function open(action, label) {
  message.value = "正在打开京东页面…";
  const result = await openDesktopReview(props.bank, action);
  message.value = result
    ? `已打开${label}，请切换到京东核对。${result.unit === "grams" ? "当前单位为克重。" : ""}${result.coupon === "applied" ? "已勾选优惠。" : ""}`
    : "";
}
</script>
<template>
  <details
    v-if="desktop && actions.length"
    class="quiet-details desktop-actions"
  >
    <summary>京东客户端操作入口</summary>
    <div class="button-row">
      <button
        v-for="[action, label] in actions"
        :key="action"
        class="btn-secondary"
        :disabled="pending['desktop-review']"
        @click="open(action, label)"
      >
        {{ label }}
      </button>
    </div>
    <p
      v-if="message || actionErrors['desktop-review']"
      class="sub"
      role="status"
    >
      {{ actionErrors["desktop-review"] || message }}
    </p>
  </details>
</template>
