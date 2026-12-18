<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton } from 'naive-ui'
import { useConsole } from '../console'

const { state, apply } = useConsole()
const time = ref('')

watch(
  () => state.value?.devices.rtc,
  rtc => {
    if (rtc && !time.value) {
      time.value = rtc.slice(0, 19)
    }
  },
  { immediate: true },
)

function syncHostTime() {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  const localIso = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`
  time.value = localIso
  apply({ type: 'rtc', time: localIso })
}
</script>

<template>
  <div class="control-heading">
    <h2>RTC 实时时钟</h2>
    <code class="mono-val">{{ state?.devices.rtc.replace('T', ' ') }}</code>
  </div>
  <form class="toolbar" @submit.prevent="apply({ type: 'rtc', time })">
    <input
      v-model="time"
      type="datetime-local"
      required
      step="1"
      min="2000-01-01T00:00"
      max="2099-12-31T23:59:59"
    />
    <n-button attr-type="submit" type="primary" size="small">设置时钟</n-button>
    <n-button size="small" secondary @click="syncHostTime">同步本机时间</n-button>
  </form>
  <p class="legend">时钟随仿真时间推进，暂停时保持当前读数。启用 GPS 自动校时时，固件会按设备的 UTC 偏移重新设置本地时间。</p>
</template>
