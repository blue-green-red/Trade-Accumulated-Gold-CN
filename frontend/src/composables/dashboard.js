// Compatibility facade: navigation, page caching and domain actions share one state.
import { markRaw, reactive } from "vue";
import { currentPage } from "./navigation.js";
import {
  entries,
  entryFor,
  header,
  loadPage,
  clearPages,
} from "./pageCache.js";
import { requestJSON } from "../shared/api/request.js";
export * from "./navigation.js";
export {
  header,
  dataEpoch,
  refreshSignal,
  entryFor,
  activeEntry,
  loadPage,
  refreshCurrent,
} from "./pageCache.js";
export { requestJSON } from "../shared/api/request.js";
export const pending = reactive({}),
  actionErrors = reactive({});
export async function runAction(key, action) {
  if (pending[key]) return false;
  pending[key] = true;
  actionErrors[key] = "";
  try {
    await action();
    return true;
  } catch (error) {
    actionErrors[key] = error.message;
    return false;
  } finally {
    pending[key] = false;
  }
}
export async function toggleNotification(topic, enabled) {
  const entry = entryFor("notifications", "settings");
  entry.version++;
  return runAction("notify:" + topic, async () => {
    const { value } = await requestJSON("/api/notifications", {
      method: "POST",
      body: { topic, enabled },
    });
    if (value.key !== topic || typeof value.enabled !== "boolean")
      throw new Error("通知设置返回异常，请重试");
    entry.version++;
    entry.etag = "";
    if (entry.data)
      entry.data = markRaw({
        ...entry.data,
        notifications: {
          ...entry.data.notifications,
          subscriptions: entry.data.notifications.subscriptions.map((s) =>
            s.key === topic ? { ...s, enabled: value.enabled } : s,
          ),
        },
      });
  });
}
export async function toggleModel(model, enabled) {
  return runAction("model:" + model, async () => {
    await requestJSON("/api/models/" + model, {
      method: "POST",
      body: { enabled },
    });
    clearPages();
    header.value = null;
    await loadPage(currentPage.value, { force: true });
  });
}
export async function setCodexModel(model) {
  return runAction("codex-model", async () => {
    const { value } = await requestJSON("/api/models/codex/model", {
      method: "POST",
      body: { model },
    });
    for (const entry of entries.values()) {
      if (entry.page !== "ai") continue;
      entry.version++;
      entry.at = 0;
      entry.etag = "";
      if (entry.data)
        entry.data = markRaw({
          ...entry.data,
          model_controls: (entry.data.model_controls || []).map((c) =>
            c.key === "codex" ? { ...c, model_selection: value } : c,
          ),
        });
    }
    await loadPage("ai", { view: "control", force: true });
  });
}
export async function toggleDesktopAutoOrders(enabled) {
  return runAction("desktop-auto-orders", async () => {
    const { value } = await requestJSON("/api/desktop-auto-orders", {
      method: "POST",
      body: { enabled },
    });
    for (const entry of entries.values()) {
      if (!["strategies", "overview", "me"].includes(entry.page)) continue;
      entry.version++;
      entry.at = 0;
      entry.etag = "";
      if (entry.data)
        entry.data = { ...entry.data, desktop_auto_orders_control: value };
    }
    await loadPage("strategies", { force: true });
  });
}

export async function manualAnalysis(model) {
  return runAction("manual:" + model, async () => {
    await requestJSON("/api/models/" + model + "/analyze", {
      method: "POST",
      body: {},
    });
    for (const entry of entries.values())
      if (entry.page === "ai") {
        entry.version++;
        entry.at = 0;
        entry.etag = "";
      }
    await loadPage("ai", { force: true });
  });
}
export async function refreshLive() {
  return runAction("live-refresh", async () => {
    await requestJSON("/api/live-readonly/refresh", {
      method: "POST",
      body: {},
    });
    for (const entry of entries.values())
      if (entry.page === "strategies") {
        entry.version++;
        entry.at = 0;
        entry.etag = "";
      }
    await loadPage("strategies", { force: true });
  });
}

export async function openDesktopReview(bank, action, details = {}) {
  let result;
  await runAction("desktop-review", async () => {
    const signal = AbortSignal.timeout(
      action.startsWith("confirm_") ? 60000 : 40000,
    );
    const { value } = await requestJSON("/api/desktop-review", {
      method: "POST",
      body: { bank, action, ...details },
      signal,
    });
    const url = "/api/desktop-review?id=" + encodeURIComponent(value.id);
    while (!signal.aborted) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const { value: status } = await requestJSON(url, { signal });
      if (
        ["opened", "prepared", "confirmation_requested"].includes(status.status)
      ) {
        result = status;
        return;
      }
      if (status.status === "unverified")
        throw new Error(
          status.message ||
            "未能确认页面已打开。请在京东返回对应银行的积存金首页后重试。",
        );
      if (status.status === "expired") break;
    }
    throw new Error("打开请求已超时，请检查京东客户端和本地连接层。");
  });
  return result;
}
