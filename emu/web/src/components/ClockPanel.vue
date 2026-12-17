<script setup lang="ts">
import { ref } from 'vue'
import { NButton } from 'naive-ui'
import { useConsole } from '../console'
const { state, apply } = useConsole()
const time = ref(state.value?.devices.rtc ?? '')
</script>
<template>
  <div class="control-heading"><h2>RTC</h2><code>{{ state?.devices.rtc.replace('T',' ') }}</code></div>
  <form class="toolbar" @submit.prevent="apply({type:'rtc', time})">
    <input v-model="time" type="datetime-local" required step="1" min="2000-01-01T00:00" max="2099-12-31T23:59:59">
    <n-button attr-type="submit" type="primary" size="small">设置时钟</n-button>
  </form>
  <p class="legend">时钟随仿真时间推进，暂停时保持当前读数。</p>
</template>
