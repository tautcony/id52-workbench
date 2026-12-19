<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSlider, NSwitch, NTag, NText } from 'naive-ui'
import { useConsole } from '../console'
import type { RfSignal } from '../types'

interface SignalDraft {
  key: number
  freqMhz: number
  bwKhz: number
  strength: number
  enabled: boolean
}

const PRESETS: { label: string; signals: RfSignal[] }[] = [
  {
    label: '航空 120.575',
    signals: [{ frequency_hz: 120_575_000, bandwidth_hz: 25_000, strength: 100, enabled: true }],
  },
  {
    label: 'VHF 146.010',
    signals: [{ frequency_hz: 146_010_000, bandwidth_hz: 12_500, strength: 75, enabled: true }],
  },
  {
    label: 'UHF 440.000',
    signals: [{ frequency_hz: 440_000_000, bandwidth_hz: 12_500, strength: 100, enabled: true }],
  },
  {
    label: '多频段测试组',
    signals: [
      { frequency_hz: 145_970_000, bandwidth_hz: 20_000, strength: 30, enabled: true },
      { frequency_hz: 146_010_000, bandwidth_hz: 4_000, strength: 55, enabled: true },
      { frequency_hz: 146_035_000, bandwidth_hz: 10_000, strength: 100, enabled: true },
      { frequency_hz: 440_000_000, bandwidth_hz: 12_500, strength: 100, enabled: true },
    ],
  },
]

const { state, apply, notify } = useConsole()

const presets = computed(() => {
  if (state.value?.model !== 'ID-50') return PRESETS
  const signals = [145_000_000, 433_000_000].map(frequency_hz => ({
    frequency_hz, bandwidth_hz: 12_500, strength: 100, enabled: true,
  }))
  return [
    { label: 'VHF 145.000', signals: [signals[0]] },
    { label: 'UHF 433.000', signals: [signals[1]] },
    { label: '频谱 145.040', signals: [{ ...signals[0], frequency_hz: 145_040_000 }] },
    { label: '双守候测试组', signals },
  ]
})

let nextKey = 1
const rows = ref<SignalDraft[]>([])
const initialized = ref(false)
const dirty = ref(false)
const autoApply = ref(true)
let applyTimer: ReturnType<typeof setTimeout> | null = null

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
    frequency_hz: Math.round((row.freqMhz || 0) * 1_000_000),
    bandwidth_hz: Math.round((row.bwKhz || 0) * 1_000),
    strength: Math.round(row.strength || 0),
    enabled: row.enabled,
  }))
}

function syncFromState(showToast = false) {
  if (applyTimer) {
    clearTimeout(applyTimer)
    applyTimer = null
  }
  rows.value = fromSignals(rf.value?.signals ?? [])
  dirty.value = false
  initialized.value = true
  if (showToast) notify('已从模拟器同步射频信号', 'info')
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
  return `${(hz / 1_000_000).toFixed(6).replace(/(\.\d{3}\d*?)0+$/, '$1')} MHz`
}

function adcFloor(hz: number): number {
  if (hz < 137_000_000) {
    const mhz = Math.max(108, hz / 1_000_000)
    return Math.round(266 - (mhz - 118))
  }
  if (hz >= 175_000_000 && hz < 400_000_000) return 218
  return 241
}

function estimateAdc(row: SignalDraft): number {
  if (!row.enabled || row.strength <= 0) return 0
  const hz = Math.round((row.freqMhz || 0) * 1_000_000)
  return adcFloor(hz) + Math.floor(((Math.round(row.strength) - 1) * 87) / 99)
}

function estimateLevel(strength: number, enabled: boolean): number {
  if (!enabled || strength <= 0) return 0
  return Math.min(8, Math.max(1, Math.round((strength / 100) * 8)))
}

function coverageRange(row: SignalDraft): string {
  const halfMhz = (row.bwKhz || 0) / 2000
  const lo = Math.max(0, (row.freqMhz || 0) - halfMhz)
  const hi = (row.freqMhz || 0) + halfMhz
  return `${lo.toFixed(6).replace(/(\.\d{3}\d*?)0+$/, '$1')} – ${hi.toFixed(6).replace(/(\.\d{3}\d*?)0+$/, '$1')} MHz`
}

function scheduleApply(immediate = false) {
  dirty.value = true
  if (!autoApply.value) return
  if (applyTimer) clearTimeout(applyTimer)
  if (immediate) {
    applyTimer = null
    applySignals(true)
    return
  }
  applyTimer = setTimeout(() => {
    applyTimer = null
    applySignals(true)
  }, 180)
}

const activityLabel = {
  off: '关闭', tuning: '调谐中', monitoring: '守候', receiving: '收听中', scanning: '扫描中',
}

function addSignal(preset?: RfSignal) {
  const receiver = rf.value
  const tunedHz = receiver?.tuned_hz.find((_, i) => ['monitoring', 'receiving'].includes(receiver.activity[i]))
  if (preset) {
    rows.value.push({
      key: nextKey++,
      freqMhz: preset.frequency_hz / 1_000_000,
      bwKhz: preset.bandwidth_hz / 1_000,
      strength: preset.strength,
      enabled: preset.enabled,
    })
  } else {
    rows.value.push({
      key: nextKey++,
      freqMhz: tunedHz ? tunedHz / 1_000_000 : state.value?.model === 'ID-50' ? 145 : 146.01,
      bwKhz: 12.5,
      strength: 80,
      enabled: true,
    })
  }
  scheduleApply(true)
}

function loadPreset(preset: { label: string; signals: RfSignal[] }, replace = false) {
  if (replace) {
    rows.value = fromSignals(preset.signals)
  } else {
    rows.value.push(...fromSignals(preset.signals))
  }
  scheduleApply(true)
}

function removeSignal(key: number) {
  rows.value = rows.value.filter(r => r.key !== key)
  scheduleApply(true)
}

function clearSignals() {
  if (!rows.value.length) return
  rows.value = []
  scheduleApply(true)
}

function applySignals(silent = false) {
  if (!rf.value) return
  const signals = toSignals(rows.value)
  for (const s of signals) {
    if (!Number.isInteger(s.frequency_hz) || s.frequency_hz < 1 || s.frequency_hz > 0xFFFFFFFF) {
      if (!silent) notify('频率须为正整数 Hz（不超过 4294.967 MHz）', 'error')
      return
    }
    if (!Number.isInteger(s.bandwidth_hz) || s.bandwidth_hz < 1 || s.bandwidth_hz > 0xFFFFFFFF) {
      if (!silent) notify('带宽须为正整数 Hz', 'error')
      return
    }
    if (!Number.isInteger(s.strength) || s.strength < 0 || s.strength > 100) {
      if (!silent) notify('信号强度须在 0–100 之间', 'error')
      return
    }
  }
  apply({ type: 'rf', signals }).then((ok) => {
    if (!ok) return
    dirty.value = false
    if (!silent) notify(`已应用 ${signals.length} 条射频信号`, 'info')
  })
}
</script>

<template>
  <div class="control-heading">
    <h2>射频信号</h2>
    <div class="rf-heading-meta">
      <n-tag v-if="dirty && !autoApply" size="small" type="warning" :bordered="false">未应用</n-tag>
      <span v-if="rf" class="legend">
        {{ !rf.supported ? '当前固件不支持' : `${activeCount} / ${rf.signals.length} 条启用` }}
      </span>
    </div>
  </div>

  <template v-if="rf">
    <section v-if="rf.supported" class="rf-summary" aria-label="接收机状态">
      <article v-for="(mode, i) in rf.activity" :key="i" class="rf-receiver" :data-mode="mode">
        <header>
          <strong>{{ i ? 'B 路 · IC205' : 'A 路 · IC206' }}</strong>
          <span class="rf-mode">{{ activityLabel[mode] }}</span>
        </header>
        <div v-if="mode === 'scanning'">逐点测量 {{ i ? 'BRSSI' : 'ARSSI' }}</div>
        <div v-else-if="mode === 'off'">PLL 已关闭</div>
        <div v-else-if="mode === 'tuning'">正在切换频点</div>
        <div v-else class="rf-frequency">
          <strong class="mono-val">{{ formatMhz(rf.tuned_hz[i]) }}</strong>
          <span>{{ i ? 'BRSSI' : 'ARSSI' }} {{ (i ? brssi : arssi) ?? '—' }}</span>
        </div>
      </article>
    </section>

    <details v-if="rf.supported" class="rf-debug">
      <summary>硬件读数 · {{ rf.source }}</summary>
      <div v-for="(hz, i) in rf.tuned_hz" :key="i" class="mono-val">
        {{ i ? 'IC205' : 'IC206' }} · {{ formatMhz(hz) }} · AN00{{ 6 + i }} {{ (i ? brssi : arssi) ?? '—' }}
      </div>
    </details>

    <div class="rf-actions">
      <div class="rf-actions-left">
        <n-button size="tiny" type="primary" secondary :disabled="!rf.supported" @click="addSignal()">
          + 添加信号
        </n-button>
        <label class="rf-auto-toggle">
          <n-switch v-model:value="autoApply" size="small" aria-label="自动应用" />
          <span>即时应用</span>
        </label>
      </div>
      <div class="rf-actions-right">
        <n-button size="tiny" quaternary @click="syncFromState(true)">同步</n-button>
        <n-button size="tiny" quaternary type="error" :disabled="!rows.length" @click="clearSignals">
          清空
        </n-button>
        <n-button
          v-if="!autoApply || dirty"
          size="tiny"
          type="primary"
          :disabled="!rf.supported && rows.length > 0"
          @click="applySignals(false)"
        >
          应用更改
        </n-button>
      </div>
    </div>

    <div v-if="rows.length" class="rf-table">
      <div class="rf-table-head legend">
        <span></span>
        <span>频率 (MHz)</span>
        <span>带宽 (kHz)</span>
        <span>强度</span>
        <span class="rf-col-right">档位 / ADC</span>
        <span></span>
      </div>
      <div
        v-for="row in rows"
        :key="row.key"
        class="rf-row"
        :class="{ 'is-disabled': !row.enabled }"
        :title="`覆盖 ${coverageRange(row)}`"
      >
        <n-switch
          v-model:value="row.enabled"
          size="small"
          aria-label="启用信号"
          @update:value="scheduleApply(true)"
        />
        <n-input-number
          v-model:value="row.freqMhz"
          size="tiny"
          :min="0.000001"
          :max="4294.967"
          :step="0.005"
          :show-button="false"
          @update:value="scheduleApply()"
        />
        <n-input-number
          v-model:value="row.bwKhz"
          size="tiny"
          :min="0.001"
          :max="4294967"
          :step="0.5"
          :show-button="false"
          @update:value="scheduleApply()"
        />
        <div class="rf-strength-cell">
          <n-slider
            v-model:value="row.strength"
            :min="0"
            :max="100"
            :step="1"
            :tooltip="false"
            @update:value="scheduleApply()"
          />
          <n-input-number
            v-model:value="row.strength"
            size="tiny"
            class="rf-strength-num"
            :min="0"
            :max="100"
            :step="5"
            :precision="0"
            :show-button="false"
            @update:value="scheduleApply()"
          />
        </div>
        <span class="rf-est mono-val">
          {{ estimateLevel(row.strength, row.enabled) }}/8<template v-if="row.enabled && row.strength > 0"> · {{ estimateAdc(row) }}</template>
        </span>
        <n-button
          size="tiny"
          quaternary
          type="error"
          class="rf-del-btn"
          title="删除信号"
          aria-label="删除信号"
          @click="removeSignal(row.key)"
        >
          ×
        </n-button>
      </div>
    </div>

    <div v-else class="rf-empty">
      <n-text depth="3">尚未配置模拟射频信号，可手动添加或一键载入常用测试预设：</n-text>
      <div class="rf-presets">
        <n-button
          v-for="preset in presets"
          :key="preset.label"
          size="tiny"
          secondary
          :disabled="!rf.supported"
          @click="loadPreset(preset, true)"
        >
          {{ preset.label }}
        </n-button>
      </div>
    </div>

    <div v-if="rows.length" class="rf-presets-bar">
      <span class="legend">追加：</span>
      <n-button
        v-for="preset in presets.slice(0, 3)"
        :key="preset.label"
        size="tiny"
        secondary
        :disabled="!rf.supported"
        @click="loadPreset(preset, false)"
      >
        + {{ preset.label }}
      </n-button>
    </div>

    <p class="legend rf-footnote">
      按 |f − f₀| ≤ BW / 2 取最强启用信号（悬停行可看覆盖范围），覆写 AN006 (ARSSI) / AN007 (BRSSI)。
    </p>
  </template>
  <n-text v-else depth="3">等待模拟器状态…</n-text>
</template>

<style scoped>
.rf-heading-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rf-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 244px), 1fr));
  gap: 8px;
  margin: 10px 0;
}
.rf-receiver {
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface-soft);
  font-size: 13px;
}
.rf-receiver header,
.rf-frequency {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 10px;
}
.rf-receiver header {
  margin-bottom: 8px;
}
.rf-mode {
  padding: 1px 8px;
  border-radius: 10px;
  background: color-mix(in srgb, currentColor 10%, transparent);
  font-weight: 600;
}
[data-mode="receiving"] .rf-mode { color: var(--accent); }
[data-mode="scanning"] .rf-mode { color: #448fda; }
[data-mode="off"] { opacity: .7; }
.rf-frequency strong {
  font-size: 15px;
  white-space: nowrap;
}
.rf-debug {
  margin-bottom: 12px;
  font-size: 12px;
}
.rf-debug summary { cursor: pointer; }
.rf-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-bottom: 8px;
}
.rf-actions-left,
.rf-actions-right {
  display: flex;
  align-items: center;
  gap: 6px;
}
.rf-auto-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}
.rf-table {
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface-soft);
  overflow: hidden;
}
.rf-table-head,
.rf-row {
  display: grid;
  grid-template-columns: 38px minmax(104px, 1.15fr) minmax(62px, 0.65fr) minmax(110px, 1.5fr) 74px 24px;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
}
.rf-table-head {
  font-size: 11px;
  padding-top: 4px;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--line);
  background: rgba(127, 127, 127, 0.06);
}
.rf-row + .rf-row {
  border-top: 1px solid var(--line);
}
.rf-row.is-disabled {
  opacity: 0.52;
}
.rf-strength-cell {
  display: grid;
  grid-template-columns: minmax(48px, 1fr) 44px;
  align-items: center;
  gap: 6px;
}
.rf-strength-num {
  width: 44px;
}
.rf-col-right,
.rf-est {
  text-align: right;
  white-space: nowrap;
}
.rf-est {
  font-size: 11.5px;
  color: var(--muted);
}
.rf-del-btn {
  width: 24px;
  padding: 0;
  font-size: 14px;
  line-height: 1;
}
.rf-empty {
  border: 1px dashed var(--line);
  border-radius: 6px;
  background: var(--surface-soft);
  padding: 14px 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 8px;
  font-size: 12.5px;
}
.rf-presets {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px;
}
.rf-presets-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 8px;
}
.rf-footnote {
  margin: 8px 0 0;
  font-size: 11px;
  line-height: 1.4;
}
@container (max-width: 560px) {
  .rf-table-head {
    display: none;
  }
  .rf-row {
    grid-template-columns: 38px 1fr 72px 24px;
    gap: 5px 6px;
  }
  .rf-strength-cell {
    grid-column: 1 / 4;
  }
  .rf-est {
    grid-column: 4;
    font-size: 11px;
  }
}
</style>
