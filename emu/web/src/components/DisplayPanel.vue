<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NIcon, NSelect, NSwitch } from 'naive-ui'
import { DesktopOutline, DownloadOutline } from '@vicons/ionicons5'
import { fmt, useConsole } from '../console'

const { state, autoRefresh, refreshInterval, drawFps } = useConsole()
const intervalOptions = [16, 33, 50, 100, 120, 250, 500, 1000].map(value => ({
  label: `${value} ms`,
  value,
}))
const checkRate = computed(() => Number((1000 / refreshInterval.value).toFixed(2)))
const windowText = computed(() => {
  const w = state.value?.devices.lcd.window
  if (!w || w.length < 4) return '—'
  return `(${w[0]}, ${w[1]}) → (${w[2]}, ${w[3]})`
})
</script>

<template>
  <div class="setting">
    <div class="setting-head">
      <n-icon :size="17"><DesktopOutline /></n-icon>
      自动刷新
      <n-switch v-model:value="autoRefresh" size="small" aria-label="自动刷新" />
    </div>
    <label>检查间隔
      <n-select v-model:value="refreshInterval" :options="intervalOptions" :disabled="!autoRefresh" size="small" />
    </label>
  </div>
  <div class="frame-stats tabular">
    <span>检查频率 <b>{{ autoRefresh ? checkRate : '—' }}</b> Hz</span>
    <span>实际绘制 <b>{{ drawFps == null ? '—' : drawFps.toFixed(1) }}</b> FPS</span>
    <span class="frame-help">画面稳定后更新，静止时为 0 FPS</span>
  </div>
  <dl v-if="state" class="details">
    <div><dt>面板显示</dt><dd class="mono-val">{{ state.display_on ? '开启' : '关闭' }}</dd></div>
    <div><dt>背光 DAC</dt><dd class="mono-val">{{ fmt(state.backlight_dac ?? 0) }}</dd></div>
    <div><dt>累计帧</dt><dd class="mono-val">{{ fmt(state.devices.lcd.total_frames) }}</dd></div>
    <div><dt>命令数</dt><dd class="mono-val">{{ fmt(state.devices.lcd.command_count) }}</dd></div>
    <div><dt>绘制窗口</dt><dd class="mono-val">{{ windowText }}</dd></div>
    <div><dt>无效写入</dt><dd class="mono-val">{{ fmt(state.devices.lcd.invalid_writes) }}</dd></div>
  </dl>
  <div class="toolbar">
    <n-button tag="a" size="small" secondary href="/api/frame.png" download="id52.png">
      <template #icon><n-icon><DownloadOutline /></n-icon></template>
      保存 LCD 原始截图
    </n-button>
  </div>
</template>
