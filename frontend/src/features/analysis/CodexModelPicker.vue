<script setup>
import { computed, ref, watch } from "vue";
import {
  pending,
  actionErrors,
  setCodexModel,
} from "../../composables/dashboard.js";
import { fmtTs } from "../../format.js";
const props = defineProps({ selection: Object, preview: Boolean });
const draft = ref(null),
  saved = ref(false);
const chosen = computed(() => draft.value ?? props.selection?.model ?? "");
const dirty = computed(() => chosen.value !== props.selection?.model);
const label = (model) =>
  !model || model === "default" ? "CLI 默认模型" : model;
watch(
  () => props.selection?.revision,
  () => {
    draft.value = null;
  },
);
async function save() {
  saved.value = false;
  if (await setCodexModel(chosen.value)) {
    draft.value = null;
    saved.value = true;
  }
}
</script>
<template>
  <section
    v-if="selection"
    class="codex-model-picker"
    aria-label="Codex 模型选择"
  >
    <form @submit.prevent="save">
      <label for="codex-analysis-model">后续分析模型</label>
      <div class="model-picker-row">
        <select
          id="codex-analysis-model"
          :value="chosen"
          :disabled="preview || pending['codex-model']"
          @change="
            draft = $event.target.value;
            saved = false;
          "
        >
          <option value="">使用 CLI 默认模型</option>
          <option
            v-for="model in selection.choices || []"
            :key="model.id"
            :value="model.id"
          >
            {{ model.name }}
          </option>
        </select>
        <button
          class="btn-secondary"
          type="submit"
          :disabled="preview || !dirty || pending['codex-model']"
        >
          {{ pending["codex-model"] ? "保存中…" : "保存模型" }}
        </button>
      </div>
    </form>
    <p class="sub">
      已保存：{{ label(selection.model) }} ·
      {{
        selection.source === "dashboard" ? "网页设置，重启后保留" : "启动配置"
      }}
    </p>
    <p v-if="selection.running" class="sub">
      本轮正在使用：{{ label(selection.running.model) }}；本轮不会中途切换。
    </p>
    <p v-if="selection.last_completed" class="sub">
      最近完成：{{ label(selection.last_completed.model) }} ·
      {{ fmtTs(selection.last_completed.at) }}
    </p>
    <p v-if="actionErrors['codex-model']" class="inline-error" role="alert">
      {{ actionErrors["codex-model"] }}
    </p>
    <p v-else-if="saved" class="sub" role="status">
      模型已保存，从下一轮分析开始使用。
    </p>
    <p class="sub">保存不会立即触发分析，也不改变已有建议和条件单。</p>
  </section>
</template>
