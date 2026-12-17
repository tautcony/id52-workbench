<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSelect, NSlider, NTag } from 'naive-ui'
import { fmt, hex, useConsole } from '../console'
import { ADC_CHANNEL_HINTS } from '../hardwareHints'

const { state, apply } = useConsole()
const unit = ref(0)
const channel = ref(6)
const value = ref(0)

const currentHint = computed(() => ADC_CHANNEL_HINTS[`${unit.value}:${channel.value}`])

watch(
  [unit, channel],
  () => {
    value.value = state.value?.devices.adc.channels[unit.value]?.[channel.value] ?? 0
  },
  { immediate: true },
)

function applyValue(next = value.value) {
  const clamped = Math.max(0, Math.min(4095, Math.round(next ?? 0)))
  value.value = clamped
  apply({ type: 'adc', unit: unit.value, channel: channel.value, value: clamped })
}

function selectChannel(ch: number, sample: number) {
  channel.value = ch
  value.value = sample
}
</script>

<template>
  <div class="control-heading">
    <h2>ADC 采样</h2>
    <span class="legend">已转换 {{ fmt(state?.devices.adc.conversions ?? 0) }} 次</span>
  </div>

  <div class="adc-editor">
    <div class="adc-row">
      <n-select
        size="small"
        v-model:value="unit"
        :options="[0, 1].map(v => ({ value: v, label: 'S12AD' + v }))"
        style="width: 112px"
      />
      <n-tag size="small" :type="currentHint ? 'info' : 'default'" :bordered="false" class="mono-val">
        CH{{ channel }}{{ currentHint ? ` · ${currentHint.label}` : '' }}
      </n-tag>
      <n-input-number
        size="small"
        v-model:value="value"
        :min="0"
        :max="4095"
        :precision="0"
        style="width: 112px; margin-left: auto"
      />
      <n-button size="small" type="primary" @click="applyValue()">应用</n-button>
    </div>

    <div class="adc-slider-row">
      <n-slider
        v-model:value="value"
        :min="0"
        :max="4095"
        :step="16"
        @update:value="v => applyValue(v)"
      />
      <div class="adc-presets">
        <n-button size="tiny" secondary @click="applyValue(0)">0</n-button>
        <n-button size="tiny" secondary @click="applyValue(0x600)">0x600</n-button>
        <n-button size="tiny" secondary @click="applyValue(0xfff)">0xFFF</n-button>
        <span v-if="currentHint?.desc" class="legend" style="margin-left: auto">
          {{ currentHint.desc }}
        </span>
      </div>
    </div>
  </div>

  <div class="adc-grid">
    <button
      v-for="(sample, i) in state?.devices.adc.channels[unit]"
      :key="i"
      type="button"
      class="adc-ch"
      :class="{ selected: i === channel }"
      @click="selectChannel(i, sample)"
    >
      <span class="adc-ch-row">
        <span class="adc-ch-name">CH{{ i }}</span>
        <b>0x{{ hex(sample, 3) }}</b>
      </span>
      <span class="adc-ch-row adc-ch-sub">
        <span class="adc-ch-tag">{{ ADC_CHANNEL_HINTS[`${unit}:${i}`]?.label ?? '' }}</span>
        <span class="legend">{{ sample }}</span>
      </span>
      <span class="adc-bar" aria-hidden="true">
        <i :style="{ width: `${(sample / 4095) * 100}%` }" />
      </span>
    </button>
  </div>
</template>

<style scoped>
.adc-editor {
  margin: 12px 0;
  padding: 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--surface-soft);
  display: grid;
  gap: 10px;
}
.adc-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.adc-slider-row {
  display: grid;
  gap: 8px;
}
.adc-presets {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.adc-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}
@container (max-width: 520px) {
  .adc-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.adc-ch {
  display: grid;
  gap: 4px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  cursor: pointer;
  text-align: left;
}
.adc-ch:hover {
  border-color: var(--accent);
}
.adc-ch-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.adc-ch-sub {
  min-height: 16px;
}
.adc-ch-name {
  font-weight: 500;
}
.adc-ch-tag {
  color: var(--accent);
  font-family: sans-serif;
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.adc-bar {
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: var(--line);
  overflow: hidden;
  margin-top: 2px;
}
.adc-bar i {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.15s;
}
</style>
