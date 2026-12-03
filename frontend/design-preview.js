import { previewData } from "./tests/fixtures/dashboard.js";
// Preview never reaches the backend. Mutations are rejected even if a control is clicked.
const scenario =
  new URLSearchParams(location.search).get("scenario") || "normal";
globalThis.fetch = async (input, options = {}) => {
  const url = new URL(String(input), location.origin);
  if (options.method && options.method !== "GET")
    return new Response(JSON.stringify({ error: "固定数据样稿：操作未执行" }), {
      status: 403,
      headers: { "Content-Type": "application/json" },
    });
  if (!url.pathname.startsWith("/api/")) throw new Error("样稿不访问外部数据");
  return new Response(
    JSON.stringify(previewData(url.searchParams.get("view") || "", scenario)),
    { headers: { "Content-Type": "application/json" } },
  );
};
const badge = document.createElement("div");
badge.className = "preview-banner";
badge.textContent = "固定数据样稿 · 操作不会执行";
document.body.append(badge);
await import("./src/main.js");
