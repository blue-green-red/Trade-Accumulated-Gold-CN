<script setup>
import { computed } from "vue";
import OrderSummary from "./OrderSummary.vue";
const props = defineProps({ account: Object });
const pending = computed(() => props.account.pending_orders);
const fresh = computed(
  () =>
    props.account.connected &&
    pending.value?.status === "fresh" &&
    pending.value?.complete === true,
);
</script>
<template>
  <section class="pending-orders" aria-label="京东已挂条件单">
    <div class="section-title">
      <h3>
        京东已挂条件单
        <span class="count-pill">{{
          fresh ? pending.records.length : "待核实"
        }}</span>
      </h3>
      <span class="sub">{{ fresh ? "完整待成交明细" : "保留上次记录" }}</span>
    </div>
    <OrderSummary
      v-for="order in pending?.records || []"
      :key="order.order_key"
      :order="order"
      :fresh="fresh"
      :verified-at="account.component_times?.pending_orders"
      ><details class="quiet-details">
        <summary>查看订单身份</summary>
        <div class="sub break-word">{{ order.order_key }}</div>
      </details></OrderSummary
    >
    <div v-if="!pending?.records?.length" class="empty-state">
      <strong>{{ fresh ? "暂无待成交条件单" : "待成交明细尚未核实" }}</strong>
      <p class="sub">
        {{
          fresh
            ? "最新完整明细返回 0 笔。AI 建议方案显示在下方。"
            : "请刷新账户；未取得完整数据不代表没有挂单。"
        }}
      </p>
    </div>
  </section>
</template>
