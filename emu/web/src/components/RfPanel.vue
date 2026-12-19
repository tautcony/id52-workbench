<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSwitch, NText } from 'naive-ui'
import { useConsole } from '../console'
import type { RfSignal } from '../types'

interface SignalDraft {
  key: number
  freqMhz: number
  bwKhz: number
  strength: number
  enabled: boolean
}

const { state, apply, notify } = useConsole()

let nextKey = 1
const rows = ref<SignalDraft[]>([])
const initialized = ref(false)
const dirty = ref(false)

const rf = computed(() => state.value?.devices.rf ?? null)

const activeCount = computed(() => (rf.value?.signals ?? []).filter(s => s.enabled).length)

const arssi = computed(() => state.value?.devices.adc.channels[0]?.[6] ?? null)
const brssi = computed(() => state.value?.devices.adc.channels[0]?.[7] ?? null)

function fromSignals(signals: RfSignal[]): SignalDraft[] {
  return signals.map(s => ({
    key: nextKey++,
    freqMhz: s.frequency_hz / 1_000_000,
    bwKhz: s.bandwidth_hz / 1_000,
    strength: s.strength,
    enabled: s.enabled,
  }))
}

function toSignals(drafts: SignalDraft[]): RfSignal[] {
  return drafts.map(row => ({
    frequency_hz: Math.round(row.freqMhz * 1_000_000),
    bandwidth_hz: Math.round(row.bwKhz * 1_000),
    strength: Math.round(row.strength),
    enabled: row.enabled,
  }))
}

function syncFromState() {
  rows.value = fromSignals(rf.value?.signals ?? [])
  dirty.value = false
  initialized.value = true
}

watch(
  () => rf.value?.signals,
  (signals) => {
    if (!initialized.value && signals) syncFromState()
  },
  { immediate: true },
)

function formatMhz(hz: number | undefined): string {
  if (!hz) return '—'
  return `${(hz / 1_000_000).toFixed(4)} MHz`
}

function markDirty() {
  dirty.value = true
}

function addSignal() {
  const tunedA = rf.value?.tuned_hz[0]
  rows.value.push({
    key: nextKey++,
    freqMhz: tunedA ? tunedA / 1_000_000 : 146.01,
    bwKhz: 12.5,
    strength: 80,
    enabled: true,
  })
  dirty.value = true
}

function removeSignal(key: number) {
  rows.value = rows.value.filter(r => r.key !== key)
  dirty.value = true
}

function clearSignals() {
  if (!rows.value.length) return
  rows.value = []
  dirty.value = true
}

function applySignals() {
  if (!rf.value) return
  const signals = toSignals(rows.value)
  for (const s of signals) {
    if (!Number.isInteger(s.frequency_hz) || s.frequency_hz < 1 || s.frequency_hz > 0xFFFFFFFF) {
      notify('频率须为正整数 Hz（不超过 4294.967 MHz）', 'error')
      return
    }
    if (!Number.isInteger(s.bandwidth_hz) || s.bandwidth_hz < 1 || s.bandwidth_hz > 0xFFFFFFFF) {
      notify('带宽须为正整数 Hz', 'error')
      return
    }
    if (!Number.isInteger(s.strength) || s.strength < 0 || s.strength > 100) {
      notify('信号强度须在 0–100 之间', 'error')
      return
    }
  }
  apply({ type: 'rf', signals }).then((ok) => {
    if (!ok) return
    dirty.value = false
    notify(`已应用 ${signals.length} 条射频信号`, 'info')
  })
}
</script>

<template>
  <div class="control-heading">
    <h2>射频信号 (RF · ARSSI / BRSSI)</h2>
    <span v-if="rf" class="legend">
      {{ !rf.supported ? '当前固件未识别接收分发点' : `${activeCount} / ${rf.signals.length} 条已启用` }}
    </span>
  </div>

  <template v-if="rf">
    <dl class="details rf-summary">
      <div>
        <dt>分发点状态</dt>
        <dd class="mono-val">{{ rf.supported ? '已挂载 (0xFFF009DF)' : '不支持' }}</dd>
      </div>
      <div>
        <dt>A 频段调谐 / ARSSI</dt>
        <dd class="mono-val">{{ formatMhz(rf.tuned_hz[0]) }} · {{ arssi ?? '—' }}</dd>
      </div>
      <div>
        <dt>B 频段调谐 / BRSSI</dt>
        <dd class="mono-val">{{ formatMhz(rf.tuned_hz[1]) }} · {{ brssi ?? '—' }}</dd>
      </div>
    </dl>

    <div class="toolbar rf-toolbar">
      <n-button size="small" secondary :disabled="!rf.supported" @click="addSignal">
        添加信号
      </n-button>
      <n-button
        size="small"
        type="primary"
        :disabled="!rf.supported && rows.length > 0"
        @click="applySignals"
      >
        {{ dirty ? '应用更改 *' : '应用到模拟器' }}
      </n-button>
      <n-button size="small" quaternary @click="syncFromState">从模拟器同步</n-button>
      <n-button size="small" quaternary type="error" :disabled="!rows.length" @click="clearSignals">
        清空列表
      </n-button>
    </div>

    <div v-if="rows.length" class="rf-list">
      <div class="rf-row rf-head">
        <span>启用</span>
        <span>中心频率 (MHz)</span>
        <span>带宽 (kHz)</span>
        <span>强度 (0–100)</span>
        <span />
      </div>
      <div v-for="row in rows" :key="row.key" class="rf-row">
        <n-switch v-model:value="row.enabled" size="small" aria-label="启用信号" @update:value="markDirty" />
        <n-input-number
          v-model:value="row.freqMhz"
          size="small"
          :min="0.000001"
          :max="4294.967"
          :step="0.005"
          :show-button="false"
          @update:value="markDirty"
        />
        <n-input-number
          v-model:value="row.bwKhz"
          size="small"
          :min="0.001"
          :max="4294967"
          :step="0.5"
          :show-button="false"
          @update:value="markDirty"
        />
        <n-input-number
          v-model:value="row.strength"
          size="small"
          :min="0"
          :max="100"
          :step="5"
          :precision="0"
          @update:value="markDirty"
        />
        <n-button size="small" quaternary type="error" @click="removeSignal(row.key)">删除</n-button>
      </div>
    </div>
    <n-text v-else depth="3" class="rf-empty">
      尚未配置模拟射频信号。点击「添加信号」后，在目标频率和带宽内注入 RSSI 强度用于 Band Scope / Memory Scope 测试。
    </n-text>

    <p class="legend">
      在 ID-52E 1.27 接收参数分发点 0xFFF009DF 处，按 |f − f₀| ≤ BW / 2 取最强已启用信号，并覆写 S12AD0 AN006 (ARSSI) / AN007 (BRSSI)。
    </p>
  </template>
  <n-text v-else depth="3">等待模拟器状态…</n-text>
</template>

<style scoped>
.rf-summary {
  margin-bottom: 10px;
}
.rf-toolbar {
  margin-bottom: 10px;
}
.rf-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 10px;
}
.rf-row {
  display: grid;
  grid-template-columns: 44px minmax(110px, 1.4fr) minmax(88px, 1fr) minmax(88px, 1fr) auto;
  align-items: center;
  gap: 8px;
}
.rf-head {
  font-size: 12px;
  color: var(--muted);
  padding-bottom: 2px;
}
.rf-empty {
  display: block;
  margin: 8px 0 10px;
  font-size: 12.5px;
}
</style>
