import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "@vue/server-renderer";

test("private shell renders before header data arrives and Codex control excludes legacy models", async () => {
  globalThis.location = { hash: "#overview" };
  globalThis.localStorage = { getItem: () => null, setItem: () => {} };
  globalThis.history = { replaceState: () => {} };
  globalThis.window = { addEventListener: () => {}, scrollTo: () => {} };
  globalThis.matchMedia = () => ({ matches: false });
  globalThis.document = {
    documentElement: { dataset: {} },
    querySelector: () => ({ content: "" }),
  };
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ live_readonly: [], model_controls: [] }));
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    appType: "custom",
  });
  try {
    const { default: App } = await server.ssrLoadModule("/src/App.vue");
    const html = await renderToString(createSSRApp(App));
    assert.match(html, /积存金/);
    const { default: Control } = await server.ssrLoadModule(
      "/src/pages/ai/ControlPage.vue",
    );
    const controls = [
      { key: "codex", name: "Codex", enabled: true, available: true },
      { key: "claude", name: "Claude", enabled: true, available: true },
    ];
    const controlHtml = await renderToString(
      createSSRApp(Control, {
        data: { preview: true, model_controls: controls },
      }),
    );
    assert.match(controlHtml, /Codex/);
    assert.doesNotMatch(controlHtml, /Claude/);
    assert.match(controlHtml, /样稿不可执行/);
    const pickerHtml = await renderToString(
      createSSRApp(Control, {
        data: {
          model_controls: [
            {
              key: "codex",
              name: "Codex",
              enabled: false,
              model_selection: {
                model: "gpt-6.2-sol",
                source: "configuration",
                choices: [{ id: "gpt-6.2-astra", name: "GPT-6.2-Astra" }],
              },
            },
          ],
        },
      }),
    );
    assert.match(pickerHtml, /后续分析模型/);
    assert.match(pickerHtml, /GPT-6.2-Astra/);
    assert.match(pickerHtml, /保存模型/);
    const { default: ExecutionStatus } = await server.ssrLoadModule(
      "/src/features/execution/ExecutionStatus.vue",
    );
    const executionHtml = await renderToString(
      createSSRApp(ExecutionStatus, {
        execution: {
          latest: {
            advice_id: 1287,
            created_at: "2026-12-04T03:03:42+00:00",
            order_count: 0,
            cancel_count: 0,
            replace_count: 0,
          },
          request: {
            advice_id: 1284,
            status: "unverified",
            message: "old failure",
            finished_at: "2026-12-04T02:43:50+00:00",
          },
        },
      }),
    );
    assert.match(executionHtml, /本轮无需挂撤/);
    assert.match(executionHtml, /分析 #1287/);
    assert.doesNotMatch(executionHtml, /old failure|页面校验未通过|1284|10:43/);
    const { default: Research } = await server.ssrLoadModule(
      "/src/pages/ai/ResearchPage.vue",
    );
    const researchHtml = await renderToString(
      createSSRApp(Research, { data: { model_controls: controls } }),
    );
    assert.match(researchHtml, /尚未取得分析数据/);
    assert.doesNotMatch(researchHtml, /分析后端尚未就绪/);
  } finally {
    await server.close();
  }
});
