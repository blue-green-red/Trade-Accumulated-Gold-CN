<script setup>
import {
  computed,
  ref,
  defineAsyncComponent,
  onMounted,
  onActivated,
} from "vue";
import { currentModelControls } from "../../features/analysis/models.js";
import CodexModelPicker from "../../features/analysis/CodexModelPicker.vue";
import Card from "../../components/Card.vue";
import {
  pending,
  actionErrors,
  toggleModel,
  manualAnalysis,
} from "../../composables/dashboard";
const props = defineProps({ data: Object });
const codexControls = computed(() =>
  currentModelControls(props.data.model_controls),
);
const manualPending = (c) => ["queued", "running"].includes(c.manual?.status);
const manualDisabled = (c) =>
  pending["manual:" + c.key] ||
  c.available !== true ||
  manualPending(c) ||
  (c.runs_today || 0) >= (c.daily_cap || 120) - (c.urgent_reserve || 0);
const emit = defineEmits(["ready"]);
onMounted(() => emit("ready"));
onActivated(() => emit("ready"));
</script>
<template>
  <div class="page-stack">
    <Card title="AI 分析控制" subtitle="Codex 分析与运行控制"
      ><div class="control-models">
        <div v-for="c in codexControls" :key="c.key">
          <div class="row">
            <strong class="grow">{{ c.name }}</strong
            ><span class="tag">{{ c.enabled ? "已开启" : "已关闭" }}</span
            ><button
              class="chip-btn"
              type="button"
              role="switch"
              :aria-label="c.name + ' 分析'"
              :aria-checked="!!c.enabled"
              :disabled="data.preview || pending['model:' + c.key]"
              @click="toggleModel(c.key, !c.enabled)"
            >
              {{ c.enabled ? "关闭模型" : "开启模型" }}
            </button>
          </div>
          <CodexModelPicker
            :selection="c.model_selection"
            :preview="!!data.preview"
          />
          <div v-if="c.enabled" class="row" style="margin-top: 10px">
            <button
              class="btn-primary"
              :aria-label="c.name + ' 立即分析'"
              :disabled="data.preview || manualDisabled(c)"
              @click="manualAnalysis(c.key)"
            >
              {{
                data.preview
                  ? "样稿不可执行"
                  : manualPending(c)
                    ? c.manual.status === "running"
                      ? "手动分析中"
                      : "手动请求已排队"
                    : c.runtime?.running || c.runtime?.queued
                      ? "排队分析"
                      : "立即分析"
              }}
            </button>
          </div>
          <div class="sub" role="status" style="margin-top: 8px">
            {{
              !c.enabled
                ? "模型已关闭，相关数据已隐藏；重新开启后恢复展示"
                : c.available === false
                  ? "分析后端暂不可用"
                  : c.runtime?.running
                    ? "正在分析 · 串行运行"
                    : c.runtime?.queued
                      ? "排队中 · 等待前一个模型完成"
                      : "已开启，按调度分析；重新开启后先获取新判断"
            }}
          </div>
          <div v-if="c.enabled" class="sub">
            今日调用 {{ c.runs_today || 0 }} / {{ c.daily_cap }} 轮 · 其中
            {{ c.urgent_reserve }} 轮预留重大事件<span v-if="c.pending_events">
              · 待覆盖 {{ c.pending_events }} 个新事件</span
            >
          </div>
          <div v-if="c.manual?.message" class="sub">
            {{ manualPending(c) ? "手动请求" : "上次手动" }}：{{
              c.manual.message
            }}
          </div>
          <div
            v-if="
              actionErrors['model:' + c.key] || actionErrors['manual:' + c.key]
            "
            class="notice warn"
            role="alert"
          >
            {{
              actionErrors["model:" + c.key] || actionErrors["manual:" + c.key]
            }}
          </div>
        </div>
      </div>
      <p class="sub">
        手动触发一次行情与真实账户分析；条件单按账户页挂撤开关处理，休市或无有效报价时等待，不改变自动分析频率。
      </p></Card
    >
    <details class="card quiet-details">
      <summary>分析节奏与执行规则</summary>
      <p class="sub">
        周期复查：{{
          data.cadence?.review_minutes > 0
            ? data.cadence.review_minutes + " 分钟后，"
            : "无最小时间间隔，"
        }}国际金价或任一真实账户银行价，较各自上次分析输入变化≥{{
          data.cadence?.min_move_pct
        }}%可触发同一轮复查；最长{{
          (data.cadence?.max_idle_minutes || 240) / 60
        }}小时兜底。重大事件另外排队，执行器每分钟检查。
      </p>
      <p class="sub">
        真实账户按数日至两周波段评估，建议在账户页查看。Windows
        条件单按账户详情页的自动挂撤开关处理，即时买卖由本人确认。
      </p>
      <details class="more" data-detail-key="trading-policy">
        <summary>风险预算与执行规则</summary>
        <p class="sub">
          真实账户采用高风险偏好，单次计划损失4%、阶段回撤20%为参考。预算不是必须用满的额度，也不保证损失上限。AI自主评估买卖数量与条件单，执行方式以账户页设置为准。新增买入后需更新账户并复核止盈止损数量。
        </p>
      </details>
    </details>
  </div>
</template>
