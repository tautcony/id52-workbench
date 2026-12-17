<script setup lang="ts">
import { computed } from 'vue'
import { NIcon, NSelect, NSwitch } from 'naive-ui'
import { DesktopOutline } from '@vicons/ionicons5'
import { useConsole } from '../console'

const { state, autoRefresh, refreshInterval, drawFps } = useConsole()
const intervalOptions = [50, 100, 120, 250, 500, 1000].map(value => ({
  label: `${value} ms`, value,
}))
const checkRate = computed(() => Number((1000 / refreshInterval.value).toFixed(2)))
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
    <div><dt>面板显示</dt><dd>{{ state.display_on ? '开启' : '关闭' }}</dd></div>
    <div><dt>背光 DAC</dt><dd>{{ state.backlight_dac }}</dd></div>
    <div><dt>累计帧</dt><dd>{{ state.devices.lcd.total_frames }}</dd></div>
    <div><dt>命令数</dt><dd>{{ state.devices.lcd.command_count }}</dd></div>
    <div><dt>绘制窗口</dt><dd>{{ state.devices.lcd.window.join(' · ') }}</dd></div>
    <div><dt>无效写入</dt><dd>{{ state.devices.lcd.invalid_writes }}</dd></div>
  </dl>
  <a href="/api/frame.png" download="id52.png">保存 LCD 原始截图</a>
</template>
