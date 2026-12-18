<script setup>
import {
  computed,
  ref,
  defineAsyncComponent,
  onMounted,
  onUnmounted,
  nextTick,
  watch,
} from "vue";
import {
  tabs,
  currentPage,
  accountView,
  marketView,
  aiView,
  notificationView,
  navPage,
  pageNames,
  refreshCurrent,
  header,
  activeEntry,
  loadPage,
  navigate,
  theme,
  setTheme,
  restoreScroll,
  openAccount,
} from "./composables/dashboard";
import { automationState } from "./features/execution/presentation.js";
import Icon from "./components/Icon.vue";
import LoadingPage from "./components/LoadingPage.vue";
import ChunkError from "./components/ChunkError.vue";
const lazy = (loader) =>
  defineAsyncComponent({
    loader,
    loadingComponent: LoadingPage,
    errorComponent: ChunkError,
    delay: 100,
    timeout: 15000,
  });
import { fmtTime } from "./format";
import { clock } from "./clock";
const pages = {
  overview: lazy(() => import("./pages/OverviewPage.vue")),
  strategies: lazy(() => import("./pages/AccountsPage.vue")),
  ai: lazy(() => import("./pages/AIPage.vue")),
  market: lazy(() => import("./pages/MarketPage.vue")),
  records: lazy(() => import("./pages/RecordsPage.vue")),
  notifications: lazy(() => import("./pages/NotificationsPage.vue")),
  me: lazy(() => import("./pages/MePage.vue")),
  diagnostics: lazy(() => import("./pages/DiagnosticsPage.vue")),
};
const entry = activeEntry;
const darkMedia = matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  const mode = theme.value;
  document.documentElement.dataset.theme =
    mode === "auto" ? (darkMedia.matches ? "dark" : "light") : mode;
  document.querySelector('meta[name="theme-color"]').content =
    document.documentElement.dataset.theme === "dark" ? "#101010" : "#f6f5f2";
}
watch(theme, applyTheme, { immediate: true });
watch(
  [currentPage, accountView, marketView, aiView, notificationView],
  () => loadPage(),
  {
    immediate: true,
  },
);
watch(currentPage, async () => {
  await nextTick();
  if (
    entry.value.data &&
    !["market", "strategies", "ai", "notifications", "records"].includes(
      currentPage.value,
    )
  )
    restoreScroll(currentPage.value);
});
const updated = computed(() =>
  entry.value.error
    ? entry.value.error
    : entry.value.loading
      ? "刷新中…"
      : header.value?.snapshot?.ts
        ? "行情 " + fmtTime(header.value.snapshot.ts)
        : "点击刷新",
);
const appHeader = ref(null);
let timer, clockTimer, headerSize;
function visible() {
  if (!document.hidden) loadPage(currentPage.value, { force: true });
}
onMounted(() => {
  headerSize = new ResizeObserver(() => {
    document.documentElement.style.setProperty(
      "--app-header-height",
      appHeader.value.offsetHeight + "px",
    );
  });
  headerSize.observe(appHeader.value);
  timer = setInterval(visible, 60000);
  clockTimer = setInterval(() => {
    if (!document.hidden) clock.value = Date.now();
  }, 1000);
  document.addEventListener("visibilitychange", visible);
  darkMedia.addEventListener("change", applyTheme);
});
onUnmounted(() => {
  headerSize.disconnect();
  clearInterval(timer);
  clearInterval(clockTimer);
  document.removeEventListener("visibilitychange", visible);
  darkMedia.removeEventListener("change", applyTheme);
});
</script>
<template>
  <aside class="app-sidebar" aria-label="主导航">
    <div class="sidebar-brand">
      <i class="logo-mark"></i>
      <div>积存金<span>账户与交易研究</span></div>
    </div>
    <nav>
      <button
        v-for="[key, label] in tabs"
        :key="key"
        class="sidebar-link"
        :aria-current="navPage === key ? 'page' : undefined"
        @click="navigate(key)"
      >
        <Icon :name="key" /><span>{{ label }}</span>
      </button>
    </nav>
    <div class="sidebar-bottom">
      <span v-if="header?.preview" class="tag">演示状态</span>
      <span class="status-dot"></span>真实账户 · 独立核实
    </div>
  </aside>
  <header ref="appHeader" class="app-header">
    <div class="header-inner">
      <div class="logo">
        <i class="logo-mark"></i
        ><span>{{ header?.preview ? "样稿 · 不执行" : "积存金看板" }}</span>
      </div>
      <span class="header-page-label">{{ pageNames[navPage] }}</span>
      <nav class="tabs-top" role="tablist" aria-label="页面">
        <button
          v-for="[key, label] in tabs"
          :key="key"
          class="tab"
          role="tab"
          :aria-selected="navPage === key"
          :aria-controls="'panel-' + key"
          @click="navigate(key)"
        >
          <Icon :name="key" />{{ label }}
        </button>
      </nav>
      <div class="header-meta">
        <span class="chip" id="market-chip"
          ><span
            class="dot"
            :style="{
              background: header?.snapshot?.market_open
                ? 'var(--good)'
                : 'var(--text-3)',
            }"
          ></span
          >{{
            header
              ? header.snapshot?.market_open
                ? "交易中"
                : "休市"
              : "加载中"
          }}</span
        ><button
          class="link-btn updated app-status"
          id="updated"
          type="button"
          aria-label="刷新数据"
          @click="refreshCurrent()"
        >
          {{ updated }}</button
        ><button
          class="icon-btn"
          type="button"
          :aria-label="`主题：${theme}，点击切换`"
          @click="
            setTheme({ auto: 'light', light: 'dark', dark: 'auto' }[theme])
          "
        >
          {{ { auto: "◐", light: "☀", dark: "☾" }[theme] }}
        </button>
      </div>
    </div>
    <div v-if="header?.desktop_auto_orders_control" class="header-execution">
      <span
        class="status-dot"
        :class="header.desktop_auto_orders_control.enabled ? 'is-on' : ''"
      ></span
      ><span
        >自动挂撤{{
          header.desktop_auto_orders_control.enabled ? "开启" : "关闭"
        }}</span
      ><span class="sub">{{
        automationState(header.desktop_auto_orders_control).label
      }}</span
      ><button class="link-btn" @click="openAccount('orders')">管理 →</button>
    </div>
  </header>
  <main>
    <div v-if="entry.error" class="notice warn page-error" role="status">
      {{ entry.error }}<span v-if="entry.data"> · 暂时保留上次数据</span
      ><button class="link-btn" @click="refreshCurrent()">重新获取 →</button>
    </div>
    <KeepAlive
      ><component
        v-if="
          entry.data ||
          ['market', 'strategies', 'ai', 'notifications'].includes(currentPage)
        "
        :is="pages[currentPage]"
        :key="currentPage"
        :data="entry.data || {}"
    /></KeepAlive>
    <div
      v-if="
        !entry.data &&
        !['market', 'strategies', 'ai', 'notifications'].includes(currentPage)
      "
      class="card page-loading"
      aria-busy="true"
    >
      {{
        entry.error
          ? "暂未取得数据，请重试"
          : "正在加载" + (pageNames[currentPage] || "页面") + "…"
      }}
    </div>
    <div class="foot">AI分析与账户建议 · 执行方式见账户页 · 每分钟更新</div>
  </main>
  <nav class="tabbar" role="tablist" aria-label="页面">
    <button
      v-for="[key, label] in tabs"
      :key="key"
      class="tab"
      role="tab"
      :aria-selected="navPage === key"
      @click="navigate(key)"
    >
      <Icon :name="key" /><span>{{ label }}</span>
    </button>
  </nav>
</template>
