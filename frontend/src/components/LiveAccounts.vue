<script setup>
import { computed, defineAsyncComponent } from "vue";
import Card from "./Card.vue";
import HoldingsDetail from "../features/accounts/HoldingsDetail.vue";
import AccountHistory from "../features/accounts/AccountHistory.vue";
import DesktopActions from "../features/execution/DesktopActions.vue";
import ExecutionStatus from "../features/execution/ExecutionStatus.vue";
import PendingOrders from "../features/execution/PendingOrders.vue";
import { fmtTs, actions, safeUrl, modelNames } from "../format.js";
import { clock } from "../clock.js";
const BankAdvice = defineAsyncComponent(() => import("./BankAdvice.vue"));
const props = defineProps({
  data: Object,
  section: { type: String, default: "holdings" },
});
const rows = computed(() => props.data.live_readonly || []);
const autoControl = computed(() => props.data.desktop_auto_orders_control);
const fresh = computed(() => rows.value.filter((a) => a.connected).length);
const needsLogin = computed(() =>
  rows.value.some((a) => a.status === "login_required"),
);
const quoteCurrent = (a) =>
  a.connected &&
  a.quote?.status !== "historical" &&
  a.quote?.quoted_at &&
  clock.value - new Date(a.quote.quoted_at).getTime() >= -30000 &&
  clock.value - new Date(a.quote.quoted_at).getTime() <= 180000;
const states = {
  fresh: "已同步",
  stale: "数据待更新",
  login_required: "需要登录",
  unavailable: "查询失败",
  not_checked: "待首次同步",
};
const prefillLabels = {
  watching: "等待新的即时买卖建议",
  no_trade: "本轮无需即时买卖",
  prepared: "已预填",
  advice_unavailable: "建议未通过预填校验",
  account_unavailable: "等待账户核实",
  waiting_desktop: "等待京东页面",
  preparing: "正在预填",
  unverified: "预填结果待核实",
};
const orderDataNote = (a) =>
  !a.pending_orders
    ? "尚未取得待成交明细，数量待核实。"
    : a.pending_orders.status !== "fresh" || !a.pending_orders.complete
      ? "待成交明细尚未完整核实，当前保留上次记录。"
      : "";
</script>
<template>
  <Card
    title="京东真实账户"
    :subtitle="`${fresh}/${rows.length} 户已同步 · ${autoControl ? (autoControl.enabled ? '自动条件单已开启' : '自动条件单已关闭') : '建议与账户核对'}`"
    class="live-panel"
  >
    <div class="live-bank-grid bank-detail-grid">
      <article
        v-for="a in rows"
        :key="a.bank"
        class="live-bank"
        :style="{
          '--live-accent':
            a.bank === 'minsheng' ? 'var(--series-1)' : 'var(--brand)',
        }"
      >
        <header class="live-bank-head">
          <span class="live-bank-mark" aria-hidden="true">{{
            a.bank === "minsheng" ? "民" : "浙"
          }}</span>
          <div class="live-bank-name">
            <h3>{{ a.name }}</h3>
            <div class="sub">独立银行账户</div>
          </div>
          <span class="live-state" :class="a.connected ? 'fresh' : 'warn'">{{
            states[a.status] || "待同步"
          }}</span>
        </header>
        <div class="live-bank-body">
          <ExecutionStatus
            v-if="section === 'orders'"
            :execution="data.desktop_execution?.[a.bank]"
          />
          <div
            v-if="
              data.desktop_prefill && ['holdings', 'advice'].includes(section)
            "
            class="notice"
            role="status"
          >
            <strong>AI 买卖预填</strong>
            <div v-if="data.desktop_prefill.status === 'prepared'">
              上次预填{{ actions[data.desktop_prefill.action] }}
              {{ data.desktop_prefill.grams }} 克 ·
              {{ fmtTs(data.desktop_prefill.at) }}。 请在京东核对并确认。
            </div>
            <div v-else>{{ prefillLabels[data.desktop_prefill.status] }}</div>
          </div>

          <div v-if="section !== 'orders'" class="live-snapshot">
            账户采集 {{ fmtTs(a.fetched_at) }} · 北京时间
          </div>
          <div v-if="!a.connected" class="live-stale-note">
            {{
              a.fetched_at
                ? "当前显示上次成功快照，刷新成功前请勿沿用旧建议。"
                : "账户尚未接通，持仓与资金保持未知。"
            }}
          </div>
          <div
            v-if="['advice', 'orders'].includes(section) && orderDataNote(a)"
            class="notice warn"
            role="status"
          >
            {{ orderDataNote(a) }}
            <div class="sub">
              上次成功查询 {{ fmtTs(a.component_times?.pending_orders) }}
            </div>
          </div>
          <template v-if="section === 'holdings'">
            <HoldingsDetail :a="a" /> </template
          ><template v-if="section === 'orders'">
            <PendingOrders :account="a" /> </template
          ><template v-if="['advice', 'orders'].includes(section)">
            <div
              v-for="r in a.review_status || []"
              :key="r.analyst"
              class="live-advice-check"
            >
              {{ modelNames[r.analyst] }} ·
              {{ r.status === "running" ? "正在重新分析" : "待重新评估" }}：{{
                r.reasons.join("；")
              }}
            </div>
            <section
              class="live-advice-section"
              :aria-label="a.name + ' 账户建议'"
            >
              <div class="live-section-heading">
                <h4 class="live-section-title">
                  {{
                    section === "orders" ? "挂单处理与价格复评" : "AI 账户建议"
                  }}
                </h4>
                <span class="sub">{{
                  autoControl ? "执行方式见自动挂撤设置" : "由你确认执行"
                }}</span>
              </div>
              <div v-if="!a.advice?.length" class="live-advice-empty">
                <strong>尚未生成真实账户建议</strong>
                <div class="sub">
                  {{
                    a.connected
                      ? "等待下一轮已开启模型的分析。未生成建议不代表持有或观望。"
                      : "先恢复账户数据，再等待已开启模型分析。"
                  }}
                </div>
              </div>
              <BankAdvice
                v-for="v in a.advice || []"
                :key="v.id"
                :account="a"
                :advice="v"
                :quote-fresh="!!quoteCurrent(a)"
                :desktop="data.live_readonly_sync?.source === 'desktop'"
                :section="section"
                :execution="data.desktop_execution?.[a.bank]"
                :automatic="!!autoControl?.enabled"
              />
            </section>
          </template>
          <AccountHistory
            v-if="['holdings', 'records'].includes(section)"
            :a="a"
            :section="section"
          />
          <DesktopActions
            :bank="a.bank"
            :section="section"
            :desktop="data.live_readonly_sync?.source === 'desktop'"
          />
          <div class="live-bank-footer">
            <span>账户快照 · 真实资产</span
            ><a
              :href="safeUrl(a.official_url)"
              target="_blank"
              rel="noopener noreferrer"
              class="link-btn"
              >打开京东官方页面 ↗</a
            >
          </div>
        </div>
      </article>
    </div>
    <div
      v-if="needsLogin"
      class="notice warn"
      role="status"
      style="margin-top: 16px"
    >
      <strong>需要重新登录京东</strong>
      <div class="sub">
        京东会话已失效或尚未建立。需要登录时再开启ECS临时远程浏览器，由你完成登录；登录后自动恢复已启用账户的采集。本看板不接收京东密码或验证码。
      </div>
    </div></Card
  >
</template>
