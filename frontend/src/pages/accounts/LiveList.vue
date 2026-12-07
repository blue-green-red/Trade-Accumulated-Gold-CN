<script setup>
import { onMounted, onActivated, computed } from "vue";
import Card from "../../components/Card.vue";
import LiveSync from "../../components/LiveSync.vue";
import StatusBadge from "../../shared/ui/StatusBadge.vue";
import { openBank } from "../../composables/dashboard.js";
import { automationState } from "../../features/execution/presentation.js";
import {
  cashNote,
  pendingSnapshot,
  pendingLabel,
} from "../../features/accounts/presentation.js";
import { money, quantity, fmtTs, actions, pastDeadline } from "../../format.js";
const props = defineProps({ data: Object });
const emit = defineEmits(["ready"]);
onMounted(() => emit("ready"));
onActivated(() => emit("ready"));
const control = computed(() => props.data.desktop_auto_orders_control);
const state = computed(() => automationState(control.value));
</script>
<template>
  <div class="page-stack">
    <div class="page-heading">
      <div>
        <div class="eyebrow">真实资产 · 分银行核对</div>
        <h1>我的账户</h1>
      </div>
    </div>
    <section v-if="control" class="automation-entry">
      <div>
        <strong
          >AI 自动挂撤单 · {{ control.enabled ? "已开启" : "已关闭" }}</strong
        >
        <div class="sub">{{ state.label }} · 本机全部银行</div>
      </div>
      <button
        v-if="data.live_readonly?.length"
        class="btn-secondary"
        @click="openBank(data.live_readonly[0].bank, 'orders')"
      >
        管理自动挂撤 →
      </button>
    </section>
    <div class="grid-2 account-grid">
      <Card
        v-for="a in data.live_readonly || []"
        :key="a.bank"
        :title="a.name"
        :subtitle="fmtTs(a.fetched_at)"
        ><template #action
          ><StatusBadge :tone="a.connected ? 'success' : 'warning'">{{
            a.connected
              ? "已同步"
              : a.status === "login_required"
                ? "需要登录"
                : "数据待更新"
          }}</StatusBadge></template
        >
        <div v-if="!a.connected" class="inline-error">
          {{
            a.fetched_at
              ? "保留上次快照，等待恢复采集。"
              : "账户未接通，持仓与余额未知。"
          }}
        </div>
        <div class="account-primary">
          <div class="eyebrow">黄金持仓</div>
          <strong>{{ quantity(a.total_grams) }}</strong
          ><span class="sub">可卖 {{ quantity(a.sellable_grams) }}</span>
        </div>
        <div class="account-metrics">
          <div>
            <span>持仓收益</span
            ><strong
              :class="
                a.holding_pnl_cny < 0
                  ? 'value-negative'
                  : a.holding_pnl_cny > 0
                    ? 'value-positive'
                    : ''
              "
              >{{ money(a.holding_pnl_cny, true) }}</strong
            >
          </div>
          <div>
            <span>可用现金</span><strong>{{ money(a.cash_cny) }}</strong>
          </div>
          <div>
            <span>京东已挂条件单</span
            ><strong>{{ pendingLabel(pendingSnapshot(a)) }}</strong>
          </div>
        </div>
        <p v-if="a.cash_cny == null" class="sub">{{ cashNote(a) }}</p>
        <div
          v-for="v in a.advice_summary || []"
          :key="v.id"
          class="advice-teaser"
        >
          <span class="eyebrow">最新 AI 建议 · {{ fmtTs(v.created_at) }}</span
          ><strong
            >{{ actions[v.action] || "待核实"
            }}<span
              v-if="
                pastDeadline(v) ||
                !a.connected ||
                (v.action_status || v.status) !== 'current'
              "
              class="sub"
            >
              · 需复评</span
            ></strong
          >
          <p class="brief-line">{{ v.summary || "进入详情查看判断依据。" }}</p>
        </div>
        <div class="account-actions">
          <button class="btn-secondary" @click="openBank(a.bank, 'orders')">
            条件单与执行 →</button
          ><button class="link-btn" @click="openBank(a.bank, 'advice')">
            查看建议</button
          ><button class="link-btn" @click="openBank(a.bank)">持仓明细</button
          ><button class="link-btn" @click="openBank(a.bank, 'records')">
            记录
          </button>
        </div>
      </Card>
    </div>
    <div v-if="!data.live_readonly?.length" class="empty-state card">
      <strong>尚未取得银行账户</strong>
      <p class="sub">账户数据暂不可用，持仓与余额保持未知。</p>
    </div>
    <LiveSync :data="data" />
  </div>
</template>
