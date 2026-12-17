<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NSelect, NTag } from 'naive-ui'
import { hex, useConsole } from '../console'
import { GPIO_PIN_HINTS } from '../hardwareHints'

const { state, apply } = useConsole()
const ports = Array.from('0123456789ABCDEFGHJ', (letter, value) => ({ label: 'P' + letter, value }))
const pins = Array.from({ length: 8 }, (_, value) => ({ label: 'bit ' + value, value }))
const port = ref(3)
const pin = ref(1)

const currentPort = computed(() => state.value?.devices.gpio[port.value])
const currentPinHint = computed(() => GPIO_PIN_HINTS[`${port.value}:${pin.value}`])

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
    <n-select size="small" v-model:value="port" :options="ports" />
    <n-select size="small" v-model:value="pin" :options="pins" />
    <n-button size="small" @click="drive(0)">拉低 (0)</n-button>
    <n-button size="small" @click="drive(1)">拉高 (1)</n-button>
    <n-button size="small" secondary @click="drive(null)">释放</n-button>
  </div>

  <div v-if="currentPort" class="pin-strip">
    <button
      v-for="bit in [7, 6, 5, 4, 3, 2, 1, 0]"
      :key="bit"
      type="button"
      class="pin-cell"
      :class="{ selected: bit === pin }"
      @click="pin = bit"
    >
      <span class="pin-bit">b{{ bit }}</span>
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
      {{ ports[port].label }}.bit{{ pin }} · {{ currentPinHint.label }}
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
          v-for="(p, i) in state?.devices.gpio"
          :key="i"
          :class="{ selected: i === port }"
          style="cursor: pointer"
          @click="port = i"
        >
          <td>{{ ports[i].label }}</td>
          <td v-for="(n, j) in [p.input, p.output, p.direction, p.mask, p.drive]" :key="j" class="mono-val" style="text-align: left">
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
