<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NSelect, NTag } from 'naive-ui'
import { hex, useConsole } from '../console'
import { GPIO_PIN_HINTS, ID50_PIN_HINTS } from '../hardwareHints'

const { state, apply } = useConsole()

// 主控封装存在的端口与引脚位（不含不存在的 PH 及未引出位）
const PORT_DEFS: { label: string; value: number; bits: number[] }[] = [
  { label: 'P0', value: 0, bits: [7, 5, 3, 2, 1, 0] },
  { label: 'P1', value: 1, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P2', value: 2, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P3', value: 3, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P4', value: 4, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P5', value: 5, bits: [3, 2, 1, 0] },
  { label: 'P6', value: 6, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P7', value: 7, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'P8', value: 8, bits: [7, 6, 3, 2, 1, 0] },
  { label: 'P9', value: 9, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PA', value: 10, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PB', value: 11, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PC', value: 12, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PD', value: 13, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PE', value: 14, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PF', value: 15, bits: [5, 4, 3, 2, 1, 0] },
  { label: 'PG', value: 16, bits: [7, 6, 5, 4, 3, 2, 1, 0] },
  { label: 'PJ', value: 18, bits: [5, 3] },
]
const ports = PORT_DEFS.map(({ label, value }) => ({ label, value }))
const portByValue = Object.fromEntries(PORT_DEFS.map(p => [p.value, p]))
const port = ref(3)
const pin = ref(1)

const currentPortDef = computed(() => portByValue[port.value] ?? PORT_DEFS[0])
const pins = computed(() => currentPortDef.value.bits.map(value => ({ label: `${currentPortDef.value.label}${value}`, value })))
const currentPort = computed(() => state.value?.devices.gpio[port.value])
const currentPinHint = computed(() => (state.value?.model === 'ID-50' ? ID50_PIN_HINTS : GPIO_PIN_HINTS)[`${port.value}:${pin.value}`])

watch(port, () => {
  const validBits = currentPortDef.value.bits
  if (!validBits.includes(pin.value)) {
    pin.value = validBits[0]
  }
})

function drive(level: number | null) {
  apply({ type: 'gpio', port: port.value, pin: pin.value, level })
}
</script>

<template>
  <div class="control-heading">
    <h2>GPIO 端口</h2>
    <span class="legend">点击行或引脚位快速切换</span>
  </div>
  <div class="toolbar">
    <n-select v-model:value="port" size="small" :options="ports" />
    <n-select v-model:value="pin" size="small" :options="pins" />
    <n-button size="small" @click="drive(0)">拉低 (0)</n-button>
    <n-button size="small" @click="drive(1)">拉高 (1)</n-button>
    <n-button size="small" secondary @click="drive(null)">释放</n-button>
  </div>

  <div v-if="currentPort" class="pin-strip">
    <button
      v-for="bit in currentPortDef.bits"
      :key="bit"
      type="button"
      class="pin-cell"
      :class="{ selected: bit === pin }"
      @click="pin = bit"
    >
      <span class="pin-bit">{{ currentPortDef.label }}{{ bit }}</span>
      <strong class="pin-val">{{ (currentPort.input >> bit) & 1 }}</strong>
      <small class="pin-dir">
        {{ (currentPort.direction >> bit) & 1 ? 'OUT' : 'IN' }}
        <template v-if="(currentPort.mask >> bit) & 1">
          · {{ (currentPort.drive >> bit) & 1 ? 'H' : 'L' }}
        </template>
      </small>
    </button>
  </div>

  <div v-if="currentPinHint" class="pin-hint-bar">
    <n-tag size="small" type="info" :bordered="false" class="mono-val">
      {{ currentPortDef.label }}{{ pin }} · {{ currentPinHint.label }}
    </n-tag>
    <span v-if="currentPinHint.desc" class="legend">{{ currentPinHint.desc }}</span>
  </div>

  <p class="legend">外部驱动可能与按键或总线共用引脚。释放后由设备和上拉决定电平。</p>
  <div class="scroll">
    <table>
      <thead>
        <tr>
          <th>端口</th>
          <th>PIDR</th>
          <th>PODR</th>
          <th>PDR</th>
          <th>掩码</th>
          <th>驱动</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="def in PORT_DEFS"
          :key="def.value"
          :class="{ selected: def.value === port }"
          style="cursor: pointer"
          @click="port = def.value"
        >
          <td>{{ def.label }}</td>
          <td
            v-for="(n, j) in [
              state?.devices.gpio[def.value]?.input ?? 0,
              state?.devices.gpio[def.value]?.output ?? 0,
              state?.devices.gpio[def.value]?.direction ?? 0,
              state?.devices.gpio[def.value]?.mask ?? 0,
              state?.devices.gpio[def.value]?.drive ?? 0,
            ]"
            :key="j"
            class="mono-val"
            style="text-align: left"
          >
            {{ hex(n, 2) }}
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.pin-strip {
  display: grid;
  grid-template-columns: repeat(8, minmax(0, 1fr));
  gap: 6px;
  margin-bottom: 10px;
}
.pin-cell {
  display: grid;
  justify-items: center;
  gap: 2px;
  padding: 6px 4px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
}
.pin-cell:hover {
  border-color: var(--accent);
}
.pin-bit,
.pin-dir {
  font-size: 10.5px;
  color: var(--muted);
}
.pin-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 14px;
}
.pin-hint-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
@container (max-width: 480px) {
  .pin-strip {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}
</style>
