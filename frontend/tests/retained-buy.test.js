import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "@vue/server-renderer";

test("retained buy is displayed as an existing order, with validation taking priority", async () => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false } });
  try {
    const { default: Reviews } = await vite.ssrLoadModule(
      "/src/components/LimitBuyReviews.vue",
    );
    const item = {
      decision: "recommend",
      entry_price_cny: 805,
      grams: 300,
      expires_at: "2099-12-08T23:59:00+08:00",
      checks: [],
      retained_order_key: "a".repeat(24),
    };
    const html = await renderToString(createSSRApp(Reviews, { items: [item] }));
    assert.match(html, /保留已有买单/);
    assert.match(html, /待成交数量/);
    assert.doesNotMatch(html, /建议提前挂出/);
    const unchecked = await renderToString(
      createSSRApp(Reviews, { items: [{ ...item, checks: ["数据过期"] }] }),
    );
    assert.match(unchecked, /候选需核对/);
    assert.match(unchecked, /数据过期/);
    const draft = await renderToString(
      createSSRApp(Reviews, { items: [{ ...item, retained_order_key: null }] }),
    );
    assert.match(draft, /建议提前挂出/);
  } finally {
    await vite.close();
  }
});
