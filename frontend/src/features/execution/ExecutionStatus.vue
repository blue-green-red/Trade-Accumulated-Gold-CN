<script setup>
import { computed } from "vue";
import {
  executionHeading,
  observationResult,
  observationTime,
  workerStates,
} from "./presentation.js";
import { fmtTs } from "../../format.js";
import StatusBadge from "../../shared/ui/StatusBadge.vue";
const props = defineProps({ execution: Object });
const request = computed(() => props.execution?.request);
const heading = computed(() => executionHeading(props.execution));
</script>
<template>
  <details v-if="execution" class="execution-status" aria-label="最近执行结果">
    <summary class="section-title">
      <h3>最近执行结果</h3>
      <StatusBadge
        :tone="
          execution.observation?.verified_at &&
          execution.observation.id === request?.id &&
          heading === observationResult(execution)
            ? 'neutral'
            : 'warning'
        "
        >{{ heading }}</StatusBadge
      >
    </summary>
    <div class="sub">
      更新 {{ observationTime(execution)
      }}<span v-if="execution.automatic?.status">
        · {{ workerStates[execution.automatic.status] || "等待核实" }}</span
      >
    </div>
    <p v-if="request?.message" class="inline-error">{{ request.message }}</p>
    <details class="quiet-details">
      <summary>
        查看处理记录<span v-if="request?.advice_id">
          · 分析 #{{ request.advice_id }}</span
        >
      </summary>
      <dl class="execution-timeline">
        <template v-if="request"
          ><dt>请求</dt>
          <dd>
            {{
              request.action === "cancel_limit_order"
                ? "撤销条件单"
                : "提交条件单"
            }}
            · {{ fmtTs(request.requested_at) }}
          </dd>
          <dt>处理</dt>
          <dd>
            {{ workerStates[request.status] || request.status }} ·
            {{ fmtTs(request.finished_at || request.started_at)
            }}<span v-if="request.returned_home"> · 已返回主页</span>
          </dd></template
        >
        <dt>核实</dt>
        <dd>
          {{
            execution.observation?.verified_at &&
            execution.observation.id === request?.id
              ? observationResult(execution)
              : "尚未取得对应回执"
          }}
          ·
          {{
            fmtTs(
              execution.observation?.id === request?.id
                ? execution.observation?.verified_at
                : null,
            )
          }}
        </dd>
      </dl>
      <div v-if="request?.id" class="sub break-word">
        请求编号 {{ request.id }}
      </div>
    </details>
  </details>
</template>
