<script setup>
import { computed, watch, nextTick, onActivated } from "vue";
import {
  accountBank,
  accountOrigin,
  accountSection,
  accountView,
  accountViews,
  currentPage,
  entryFor,
  loadPage,
  openBank,
  pageNames,
  resolveAccount,
  restoreScroll,
  returnFromAccount,
} from "../composables/dashboard";
import AutomationControl from "../features/execution/AutomationControl.vue";
import { pendingSnapshot } from "../features/accounts/presentation.js";
import LiveAccounts from "../components/LiveAccounts.vue";
import LiveSync from "../components/LiveSync.vue";

const directory = entryFor("strategies", "live");
const banks = computed(() => directory.data?.live_readonly || []);
const entry = computed(() => entryFor("strategies", accountView.value));
const account = computed(() => entry.value.data?.live_account);
const orderCount = computed(
  () => account.value && pendingSnapshot(account.value).count,
);
const bankName = computed(
  () =>
    account.value?.name ||
    banks.value.find((b) => b.bank === accountBank.value)?.name,
);
const detail = computed(() => ({
  ...entry.value.data,
  live_readonly: account.value ? [account.value] : [],
}));
const ready = computed(
  () => !!entry.value.data && (!!accountBank.value || !banks.value.length),
);

// Bank-specific links work immediately. Only shortcuts need a bank lookup first.
watch(
  [currentPage, accountView, banks],
  () => {
    if (currentPage.value !== "strategies" || accountBank.value) return;
    if (banks.value.length) resolveAccount(banks.value[0].bank);
  },
  { immediate: true },
);
onActivated(() => {
  if (accountBank.value) loadPage("strategies", { view: "live" });
  if (ready.value) nextTick(() => restoreScroll("strategies"));
});
watch([accountView, ready], ([view, loaded]) => {
  if (loaded) nextTick(() => restoreScroll("strategies", view));
});
</script>
<template>
  <section id="panel-strategies" class="page-stack" :data-page-ready="ready">
    <div class="page-heading">
      <h1>{{ banks.length > 1 ? "我的账户" : bankName || "我的账户" }}</h1>
      <select
        v-if="banks.length > 1"
        aria-label="切换银行"
        :value="accountBank"
        @change="openBank($event.target.value, accountSection)"
      >
        <option v-for="bank in banks" :key="bank.bank" :value="bank.bank">
          {{ bank.name }}
        </option>
      </select>
      <button v-if="accountOrigin" class="link-btn" @click="returnFromAccount">
        ‹ 返回{{ pageNames[accountOrigin.page] }}
      </button>
    </div>
    <nav
      v-if="accountBank"
      class="market-subnav account-tabs"
      role="tablist"
      aria-label="账户栏目"
    >
      <button
        v-for="[key, label] in accountViews"
        :key="key"
        role="tab"
        :aria-label="label"
        :aria-selected="accountSection === key"
        @click="openBank(accountBank, key)"
      >
        {{ label
        }}<span
          v-if="key === 'orders' && orderCount"
          class="order-count"
          :title="`已挂 ${orderCount} 笔`"
          >{{ orderCount }}</span
        >
      </button>
    </nav>
    <div v-if="!ready" class="card page-loading" :aria-busy="entry.loading">
      {{ entry.error ? "暂未取得账户数据，请重试" : "正在加载账户…" }}
    </div>
    <template v-else>
      <AutomationControl
        v-if="accountSection === 'orders'"
        :control="detail.desktop_auto_orders_control"
      />
      <KeepAlive :max="8">
        <LiveAccounts
          v-if="account"
          :key="accountView"
          :data="detail"
          :section="accountSection"
        />
      </KeepAlive>
      <div v-if="!account" class="empty-state card">
        <strong>{{
          accountBank ? "此银行账户已停用或暂不可用" : "尚未取得银行账户"
        }}</strong>
        <button
          v-if="banks.length && !banks.some((b) => b.bank === accountBank)"
          class="link-btn"
          @click="openBank(banks[0].bank, accountSection)"
        >
          查看{{ banks[0].name }} →
        </button>
      </div>
      <LiveSync
        v-if="
          !account ||
          accountSection === 'holdings' ||
          accountSection === 'orders'
        "
        :data="detail"
      />
    </template>
  </section>
</template>
<style scoped>
.page-heading {
  flex-wrap: wrap;
}
.account-tabs {
  top: var(--app-header-height, 64px);
}
.account-tabs button {
  padding-inline: 2px;
  white-space: nowrap;
}
.order-count {
  margin-left: 4px;
  font-variant-numeric: tabular-nums;
  font-weight: 700;
}
</style>
