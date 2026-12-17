<script setup lang="ts">
import { ref } from 'vue'
import { NCard } from 'naive-ui'
import Overview from './Overview.vue'
import CpuPanel from './CpuPanel.vue'
import InterruptPanel from './InterruptPanel.vue'
import PowerPanel from './PowerPanel.vue'
import DisplayPanel from './DisplayPanel.vue'
import AudioPanel from './AudioPanel.vue'
import GpioPanel from './GpioPanel.vue'
import AdcPanel from './AdcPanel.vue'
import ClockPanel from './ClockPanel.vue'
import MemoryPanel from './MemoryPanel.vue'
import SubCpuPanel from './SubCpuPanel.vue'
import StoragePanel from './StoragePanel.vue'

const panels = {
  总览: Overview, 电源: PowerPanel, 显示: DisplayPanel, 音频: AudioPanel,
  CPU: CpuPanel, 中断定时: InterruptPanel, GPIO: GpioPanel, ADC: AdcPanel,
  副控: SubCpuPanel, 时钟: ClockPanel, 内存: MemoryPanel, 存储: StoragePanel,
}
const active = ref<keyof typeof panels>('总览')
</script>

<template>
  <n-card class="telemetry" size="small">
    <nav aria-label="子系统">
      <button v-for="(_, name) in panels" :key="name" :aria-pressed="name === active"
              @click="active = name">{{ name }}</button>
    </nav>
    <keep-alive><component :is="panels[active]" /></keep-alive>
  </n-card>
</template>

<style scoped>
nav { display: grid; grid-template-columns: repeat(6,minmax(0,1fr)); gap: 5px; margin: 3px 0 18px; }
button {
  color: var(--muted); background: color-mix(in srgb, currentColor 4%, transparent);
  padding: 7px 0; font: inherit; font-size: 13px; border: 0; border-radius: 6px; cursor: pointer;
}
button:hover { color: var(--accent) }
button[aria-pressed=true] {
  color: var(--accent); background: color-mix(in srgb, var(--accent) 13%, transparent); font-weight: 650;
}
@container (max-width: 460px) { nav { grid-template-columns: repeat(4, minmax(0, 1fr)) } }
</style>
