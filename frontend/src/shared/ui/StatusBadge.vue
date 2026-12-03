<script setup>
defineProps({ tone: { type: String, default: "neutral" } });
</script>
<template>
  <span class="status-badge" :class="'status-' + tone"
    ><span class="status-dot" aria-hidden="true"></span><slot
  /></span>
</template>
