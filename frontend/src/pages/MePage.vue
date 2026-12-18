<script setup>
import { automationState } from "../features/execution/presentation.js";
import Card from "../components/Card.vue";
import {
  navigate,
  openAccount,
  selectView,
  theme,
  setTheme,
} from "../composables/dashboard";
defineProps({ data: Object });
</script>
<template>
  <section id="panel-me" class="page-stack" data-page-ready="true">
    <div class="page-heading">
      <div>
        <div class="eyebrow">偏好与运行</div>
        <h1>设置</h1>
      </div>
    </div>
    <Card title="运行设置"
      ><div class="menu-list">
        <button
          v-if="data.desktop_auto_orders_control"
          @click="openAccount('orders')"
        >
          <span
            >自动挂撤设置<span class="sub"
              >{{
                data.desktop_auto_orders_control.enabled ? "已开启" : "已关闭"
              }}
              · {{ automationState(data.desktop_auto_orders_control).label }} ·
              在条件单页管理</span
            ></span
          ><span>›</span>
        </button>
        <button @click="selectView('notifications', 'settings')">
          <span
            >微信通知<span class="sub"
              >{{
                data.preferences?.notification_configured
                  ? "已配置 " + data.preferences.channel
                  : "尚未配置推送渠道"
              }}
              · 选择订阅</span
            ></span
          ><span>›</span>
        </button>
        <button @click="selectView('notifications', 'history')">
          <span>发送记录<span class="sub">实际消息、重试与受理状态</span></span
          ><span>›</span>
        </button>
        <button @click="navigate('diagnostics')">
          <span
            >系统状态与接口诊断<span class="sub"
              >京东参考额度、缓存和请求状态</span
            ></span
          ><span>›</span>
        </button>
        <button @click="selectView('ai', 'control')">
          <span>模型控制<span class="sub">开关、手动分析与调度规则</span></span
          ><span>›</span>
        </button>
        <button @click="navigate('records')">
          <span>分析记录<span class="sub">历次模型分析与系统事件</span></span
          ><span>›</span>
        </button>
      </div></Card
    >
    <Card title="显示偏好"
      ><div class="chips">
        <button
          v-for="[key, label] in [
            ['auto', '跟随系统'],
            ['light', '浅色'],
            ['dark', '深色'],
          ]"
          :key="key"
          class="filter-btn"
          :aria-pressed="theme === key"
          @click="setTheme(key)"
        >
          {{ label }}
        </button>
      </div></Card
    >
  </section>
</template>
