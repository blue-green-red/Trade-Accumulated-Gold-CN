<script setup>
import { computed } from "vue";
import {
  num,
  quantity,
  money,
  fmtTs,
  actions,
  modelNames,
} from "../../format.js";
import { clock } from "../../clock.js";
import { orderStates } from "../execution/presentation.js";
import { recentTrade } from "./presentation.js";
const props = defineProps({ a: Object, section: String });
const trade = computed(() => recentTrade(props.a.recent_trade));
</script>
<template>
  <div
    v-if="section === 'records' || section === 'holdings'"
    class="live-history"
  >
    <details
      v-if="section === 'records' && a.advice_history?.length"
      class="more"
    >
      <summary>最近建议与执行进度</summary>
      <ul class="list">
        <li v-for="v in a.advice_history" :key="v.id">
          <strong
            >{{ modelNames[v.analyst] }} · {{ actions[v.action] }}建议 · #{{
              v.id
            }}</strong
          >
          <div class="sub">
            {{ fmtTs(v.created_at) }} ·
            {{ v.grams == null ? "无买卖数量" : quantity(v.grams) }} ·
            {{ v.price_cny == null ? "未设价格" : num(v.price_cny) + " 元/克" }}
          </div>
          <div v-if="!v.suggested_orders?.length" class="sub">
            {{
              orderStates[v.execution_progress?.status] ||
              (v.execution_progress?.status === "ambiguous"
                ? "多笔相近委托，待核对"
                : "未关联到条件单；不代表未手动成交")
            }}{{
              v.execution_progress?.match === "similar_parameters"
                ? " · 参数有调整"
                : ""
            }}
          </div>
          <div
            v-for="(order, i) in v.suggested_orders || []"
            :key="i"
            class="sub"
          >
            条件单方案：{{ order.kind === "limit_buy" ? "买入" : "卖出" }}
            {{ quantity(order.grams) }} · {{ num(order.price_cny) }} 元/克 ·
            {{
              orderStates[order.execution_progress?.status]
                ? orderStates[order.execution_progress.status] + "（关联推断）"
                : "未关联到已挂单"
            }}
          </div>
        </li>
      </ul>
    </details>
    <details
      v-if="
        section === 'records' &&
        a.order_history?.some((o) => o.status !== 'pending')
      "
      class="more"
    >
      <summary>条件单状态记录</summary>
      <ul class="list">
        <li
          v-for="o in a.order_history
            .filter((o) => o.status !== 'pending')
            .slice(0, 8)"
          :key="o.order_key"
        >
          <strong
            >{{
              o.status === "pending" &&
              o.expires_at &&
              new Date(o.expires_at).getTime() <= clock
                ? "有效期已过 · 状态待同步"
                : orderStates[o.status] || "状态待核对"
            }}
            · {{ quantity(o.grams) }}</strong
          >
          <div class="sub">
            {{ num(o.price_cny) }} 元/克 · 创建
            {{ fmtTs(o.created_at) }}
          </div>
        </li>
      </ul>
    </details>
    <details
      v-for="[kind, title, limit] in [
        ['holding_details', '持仓批次', 3],
        ...(section === 'records'
          ? [['closed_positions', '已清仓记录', 5]]
          : []),
      ]"
      :key="kind"
      class="more"
    >
      <summary>
        {{ title
        }}<span class="live-history-count">{{
          a[kind]
            ? "本页 " +
              a[kind].records.length +
              " / 共 " +
              (a[kind].total_count ?? "未知") +
              " 条"
            : "未取得"
        }}</span>
      </summary>
      <div class="live-history-note">
        {{
          a[kind]
            ? "仅展示首页最多20条；模型最多选取前" +
              limit +
              "条作为参考，不代表完整成交历史。"
            : "本次未取得记录，数量保持未知。"
        }}
      </div>
      <ul v-if="a[kind]?.records?.length" class="list">
        <li v-for="(r, i) in a[kind].records" :key="i">
          <div class="live-history-row">
            <span>{{ fmtTs(r.time) }}</span
            ><strong>{{ quantity(r.orderGram) }}</strong>
          </div>
          <div class="sub">
            买入 {{ num(r.buyPrice) }} 元/克<span v-if="r.sellAvgPrice != null">
              · 卖出 {{ num(r.sellAvgPrice) }} 元/克</span
            ><span v-if="r.totalGram != null">
              · 剩余 {{ quantity(r.totalGram) }}</span
            >
          </div>
        </li>
      </ul>
      <div v-else class="live-history-note">
        {{ a[kind] ? "接口本页未返回记录" : "刷新账户后重试" }}
      </div>
    </details>
    <div v-if="trade" class="live-history-note">
      最近一笔 · {{ fmtTs(trade.at) }} · {{ trade.label }} ·
      {{ quantity(trade.grams) }} ·
      {{ money(trade.amount) }}
    </div>
  </div>
</template>
