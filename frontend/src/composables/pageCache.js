import { computed, markRaw, ref, shallowReactive, shallowRef } from "vue";
import { currentPage, pageView, apiView } from "./navigation.js";
import { requestJSON } from "../shared/api/request.js";
export const dataEpoch = ref(0),
  refreshSignal = ref(0);
export const header = shallowRef(null);
export const entries = new Map();
let epoch = 0;
export function entryFor(page = currentPage.value, view = pageView(page)) {
  if (page === "strategies" && apiView(page, view) === "live-list")
    view = "live";
  const key = page + ":" + view;
  if (!entries.has(key))
    entries.set(
      key,
      shallowReactive({
        key,
        page,
        view,
        data: null,
        etag: "",
        at: 0,
        loading: false,
        error: "",
        request: null,
        requestVersion: 0,
        version: 0,
      }),
    );
  return entries.get(key);
}
export const activeEntry = computed(() => entryFor());
export async function loadPage(
  page = currentPage.value,
  { view = pageView(page), force = false } = {},
) {
  const entry = entryFor(page, view);
  if (entry.request) {
    if (entry.requestVersion !== entry.version) {
      await entry.request;
      return loadPage(page, { view, force: true });
    }
    return entry.request;
  }
  if (!force && entry.data && Date.now() - entry.at < 10000) {
    if (entry === entryFor()) header.value = entry.data;
    return entry.data;
  }
  const version = entry.version,
    requestEpoch = epoch,
    controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  entry.requestVersion = version;
  entry.loading = true;
  entry.error = "";
  const job = (async () => {
    try {
      const result = await requestJSON(
        `/api/pages/${page}` +
          (apiView(page, view) !== "auto"
            ? "?view=" + encodeURIComponent(apiView(page, view))
            : ""),
        {
          signal: controller.signal,
          headers:
            entry.data && entry.etag ? { "If-None-Match": entry.etag } : {},
        },
      );
      if (version !== entry.version || requestEpoch !== epoch)
        return entry.data;
      if (!result.unchanged) {
        entry.data = markRaw(result.value);
        entry.etag = result.etag;
      }
      entry.at = Date.now();
      if (entry.data && entry === entryFor()) header.value = entry.data;
      return entry.data;
    } catch (error) {
      if (version === entry.version && requestEpoch === epoch)
        entry.error =
          error.name === "AbortError" ? "加载超时，点击重试" : error.message;
      return entry.data;
    } finally {
      clearTimeout(timer);
      entry.loading = false;
      entry.request = null;
    }
  })();
  entry.request = job;
  return job;
}
export function clearPages() {
  epoch++;
  dataEpoch.value++;
  for (const entry of entries.values()) {
    entry.version++;
    entry.data = null;
    entry.etag = "";
    entry.at = 0;
  }
}
export function refreshCurrent() {
  refreshSignal.value++;
  return loadPage(currentPage.value, { force: true });
}
