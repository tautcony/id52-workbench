<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSlider, NTag } from 'naive-ui'
import { fmt, hex, useConsole } from '../console'
import { formatAdcChannel, getHardwareProfile, type AdcUnitDef } from '../hardwareHints'

const { state, apply } = useConsole()

const profile = computed(() => getHardwareProfile(state.value?.model))
const adcUnits = computed<AdcUnitDef[]>(() => {
  const fromState = state.value?.devices.adc.units
  if (fromState?.length) {
    return fromState.map(u => ({
      unit: u.unit,
      label: `S12AD${u.unit}`,
      channels: u.channels,
    }))
  }
  return profile.value.adcUnits
})

const unit = ref(profile.value.defaultAdc.unit)
const channel = ref(profile.value.defaultAdc.channel)
const value = ref(0)

const currentSample = computed(() => state.value?.devices.adc.channels[unit.value]?.[channel.value] ?? 0)
const currentHint = computed(() => profile.value.adcHints[`${unit.value}:${channel.value}`])
const powerLinked = computed(() => {
  const p = state.value?.devices.power_adc
  return Boolean(p && p.unit === unit.value && (p.dc === channel.value || p.sense === channel.value || p.battery === channel.value))
})

watch(
  adcUnits,
  (units) => {
    const found = units.find(u => u.unit === unit.value)
    if (!found) {
      unit.value = units[0]?.unit ?? profile.value.defaultAdc.unit
      channel.value = units[0]?.channels[0] ?? profile.value.defaultAdc.channel
      return
    }
    if (!found.channels.includes(channel.value)) {
      channel.value = found.channels[0] ?? 0
    }
  },
)

watch(
  [unit, channel, currentSample],
  ([, , sample]) => {
    value.value = sample
  },
  { immediate: true },
)

function channelSample(u: number, ch: number): number {
  return state.value?.devices.adc.channels[u]?.[ch] ?? 0
}

function unitConversions(u: number): number | null {
  const counts = state.value?.devices.adc.unit_conversions
  return counts && u < counts.length ? counts[u] : null
}

function applyValue(next = value.value) {
  const clamped = Math.max(0, Math.min(4095, Math.round(next ?? 0)))
  value.value = clamped
  apply({ type: 'adc', unit: unit.value, channel: channel.value, value: clamped })
}

function selectChannel(u: number, ch: number, sample: number) {
  unit.value = u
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
      <n-tag size="small" :type="currentHint ? 'info' : 'default'" :bordered="false" class="mono-val">
        S12AD{{ unit }} · {{ formatAdcChannel(unit, channel) }}{{ currentHint ? ` · ${currentHint.label}` : '' }}
      </n-tag>
      <n-tag v-if="powerLinked" size="small" type="warning" :bordered="false">
        电源联动
      </n-tag>
      <n-input-number
        v-model:value="value"
        size="small"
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

  <div class="adc-units">
    <section v-for="u in adcUnits" :key="u.unit" class="adc-unit-section">
      <div v-if="adcUnits.length > 1" class="adc-unit-heading">
        <strong class="mono-val">{{ u.label }}</strong>
        <span v-if="unitConversions(u.unit) !== null" class="legend">
          已转换 {{ fmt(unitConversions(u.unit) ?? 0) }} 次
        </span>
      </div>
      <div class="adc-grid">
        <button
          v-for="ch in u.channels"
          :key="`${u.unit}:${ch}`"
          type="button"
          class="adc-ch"
          :class="{ selected: u.unit === unit && ch === channel }"
          :title="profile.adcHints[`${u.unit}:${ch}`]?.desc"
          @click="selectChannel(u.unit, ch, channelSample(u.unit, ch))"
        >
          <span class="adc-ch-row">
            <span class="adc-ch-name">{{ formatAdcChannel(u.unit, ch) }}</span>
            <b>0x{{ hex(channelSample(u.unit, ch), 3) }}</b>
          </span>
          <span class="adc-ch-row adc-ch-sub">
            <span class="adc-ch-tag">{{ profile.adcHints[`${u.unit}:${ch}`]?.label ?? '' }}</span>
            <span class="legend">{{ channelSample(u.unit, ch) }}</span>
          </span>
          <span class="adc-bar" aria-hidden="true">
            <i :style="{ width: `${(channelSample(u.unit, ch) / 4095) * 100}%` }" />
          </span>
        </button>
      </div>
    </section>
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
.adc-units {
  display: grid;
  gap: 12px;
}
.adc-unit-section {
  display: grid;
  gap: 6px;
}
.adc-unit-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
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
.adc-ch-sub .legend {
  flex-shrink: 0;
  white-space: nowrap;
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
