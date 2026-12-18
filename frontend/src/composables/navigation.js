import { computed, reactive, ref, shallowRef } from "vue";
export const tabs = [
  ["overview", "总览"],
  ["market", "行情"],
  ["strategies", "账户"],
  ["ai", "分析"],
  ["me", "设置"],
];
export const pageNames = Object.fromEntries([
  ...tabs,
  ["records", "操作记录"],
  ["notifications", "通知"],
  ["diagnostics", "系统状态"],
]);
const preference = {
  get(k) {
    try {
      return localStorage.getItem(k);
    } catch {
      return null;
    }
  },
  set(k, v) {
    try {
      localStorage.setItem(k, v);
    } catch {}
  },
};
const validPage = (v) => (Object.hasOwn(pageNames, v) ? v : "overview");
export const marketViews = [
  ["prices", "金价走势"],
  ["news", "黄金快讯"],
  ["calendar", "经济日历"],
  ["reference", "市场参考"],
];
export const accountViews = [
  ["holdings", "持仓"],
  ["advice", "AI 建议"],
  ["orders", "条件单"],
  ["records", "交易记录"],
];
export const aiViews = [
  ["research", "最新研究"],
  ["control", "模型控制"],
  ["evaluation", "评估与运行"],
];
export const notificationViews = [
  ["settings", "订阅设置"],
  ["history", "发送记录"],
];
const pick = (choices, value, fallback) =>
  choices.some(([key]) => key === value) ? value : fallback;
const validAccountView = (v) =>
  ["auto", "live"].includes(v) ||
  /^live\/(?:(zheshang|minsheng)\/)?(holdings|advice|orders|records)$/.test(
    v || "",
  )
    ? v
    : "auto";
const parseHash = () => {
  try {
    return location.hash
      .replace(/^#\/?/, "")
      .split("/")
      .map(decodeURIComponent);
  } catch {
    return [];
  }
};
const initial = parseHash();
export const currentPage = ref(
  validPage(initial[0] || preference.get("gold-tab")),
);
export const accountView = ref(
  validAccountView(
    initial[0] === "strategies" ? initial.slice(1).join("/") || "auto" : "auto",
  ),
);
export const accountBank = computed(() => {
  const parts = accountView.value.split("/");
  return parts.length === 3 ? parts[1] : null;
});
export const accountSection = computed(() =>
  pick(accountViews, accountView.value.split("/").at(-1), "holdings"),
);
export const accountOrigin = shallowRef(history.state?.accountOrigin || null);
export const marketView = ref(
  pick(marketViews, initial[0] === "market" ? initial[1] : null, "prices"),
);
export const aiView = ref(
  pick(aiViews, initial[0] === "ai" ? initial[1] : null, "research"),
);
export const notificationView = ref(
  pick(
    notificationViews,
    initial[0] === "notifications" ? initial[1] : null,
    "settings",
  ),
);
export const navPage = computed(() =>
  ["compare", "records"].includes(currentPage.value)
    ? "strategies"
    : ["notifications", "diagnostics"].includes(currentPage.value)
      ? "me"
      : currentPage.value,
);
export const marketScroll = new Map();
const scrolls = new Map();
export const diagnosticsOpen = ref(false);
export const pageView = (page) =>
  page === "overview"
    ? "summary"
    : page === "strategies"
      ? accountView.value
      : page === "market"
        ? marketView.value
        : page === "ai"
          ? aiView.value
          : page === "notifications"
            ? notificationView.value
            : "auto";
export function apiView(page, view) {
  if (page !== "strategies") return view;
  if (view === "simulation") return "simulation-list";
  return view.split("/").length < 3 ? "live-list" : view;
}
export function scrollPosition(page, view = pageView(page)) {
  return page === "market"
    ? marketScroll.get(view) || 0
    : scrolls.get(page + ":" + view) || 0;
}
function saveScroll() {
  const page = currentPage.value,
    view = pageView(page),
    top = window.scrollY || 0;
  if (page === "market") marketScroll.set(view, top);
  else scrolls.set(page + ":" + view, top);
}
export function restoreScroll(page, view = pageView(page)) {
  if (currentPage.value === page && pageView(page) === view)
    window.scrollTo({ top: scrollPosition(page, view) });
}
function routeHash() {
  const page = currentPage.value,
    view = pageView(page);
  return (
    "#" +
    page +
    (["market", "strategies", "ai", "notifications"].includes(page) &&
    view !== "auto"
      ? "/" + view.split("/").map(encodeURIComponent).join("/")
      : "")
  );
}
if ("scrollRestoration" in history) history.scrollRestoration = "manual";
if (!location.hash) history.replaceState(null, "", routeHash());
function rememberRoute(previousPage) {
  preference.set("gold-tab", currentPage.value);
  const hash = routeHash();
  if (location.hash === hash) return;
  const origin =
    previousPage === "strategies"
      ? accountOrigin.value
      : { page: previousPage, steps: 0 };
  accountOrigin.value =
    currentPage.value === "strategies" && origin
      ? { page: origin.page, steps: origin.steps + 1 }
      : null;
  history.pushState({ accountOrigin: accountOrigin.value }, "", hash);
}
export function selectView(page, view) {
  saveScroll();
  if (page === "market") marketView.value = pick(marketViews, view, "prices");
  else if (page === "strategies") accountView.value = validAccountView(view);
  else if (page === "ai") aiView.value = pick(aiViews, view, "research");
  else if (page === "notifications")
    notificationView.value = pick(notificationViews, view, "settings");
  const previousPage = currentPage.value;
  currentPage.value = validPage(page);
  rememberRoute(previousPage);
  if (page === "strategies") scrolls.delete(page + ":" + accountView.value);
  if (previousPage !== page || page === "strategies")
    window.scrollTo({ top: 0 });
}
export const selectMarketView = (view) => selectView("market", view);
export const openBank = (bank, section = "holdings") =>
  selectView("strategies", "live/" + bank + "/" + section);
export function openAccount(section = "holdings") {
  if (accountBank.value) openBank(accountBank.value, section);
  else selectView("strategies", "live/" + section);
}
// Resolve an account shortcut without adding an intermediate entry to Back.
export function resolveAccount(bank) {
  if (currentPage.value !== "strategies" || accountBank.value) return;
  const view = validAccountView(`live/${bank}/${accountSection.value}`);
  if (view === "auto") return;
  accountView.value = view;
  history.replaceState(history.state, "", routeHash());
}
export function returnFromAccount() {
  if (accountOrigin.value) history.go(-accountOrigin.value.steps);
}
export const openPortfolio = (key) =>
  selectView("strategies", "simulation/" + key);
window.addEventListener("hashchange", () => {
  saveScroll();
  const route = parseHash(),
    page = validPage(route[0]);
  currentPage.value = page;
  preference.set("gold-tab", page);
  accountOrigin.value = history.state?.accountOrigin || null;
  if (page === "market")
    marketView.value = pick(marketViews, route[1], "prices");
  if (page === "strategies")
    accountView.value = validAccountView(route.slice(1).join("/") || "auto");
  if (page === "ai") aiView.value = pick(aiViews, route[1], "research");
  if (page === "notifications")
    notificationView.value = pick(notificationViews, route[1], "settings");
  window.scrollTo({ top: 0 });
});
export const theme = ref(
  ["auto", "light", "dark"].includes(preference.get("gold-theme"))
    ? preference.get("gold-theme")
    : "auto",
);
export function setTheme(value) {
  theme.value = value;
  preference.set("gold-theme", value);
}
export const historyFilters = reactive({
  kind: "analysis",
  model: "all",
  account: "all",
  days: "all",
});
export function navigate(page, filters) {
  if (page === "strategies") return openAccount();
  saveScroll();
  if (filters) Object.assign(historyFilters, filters);
  const previousPage = currentPage.value;
  currentPage.value = validPage(page);
  rememberRoute(previousPage);
  window.scrollTo({ top: 0 });
}
