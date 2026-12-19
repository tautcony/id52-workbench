<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NSelect, NTag } from 'naive-ui'
import { hex, useConsole } from '../console'
import { getHardwareProfile } from '../hardwareHints'

const { state, apply } = useConsole()

const profile = computed(() => getHardwareProfile(state.value?.model))
const portDefs = computed(() => profile.value.gpioPorts)
const portByValue = computed(() => Object.fromEntries(portDefs.value.map(p => [p.value, p])))
const ports = computed(() => portDefs.value.map(({ label, value }) => ({ label, value })))

const port = ref(profile.value.defaultGpio.port)
const pin = ref(profile.value.defaultGpio.pin)

const currentPortDef = computed(() => portByValue.value[port.value] ?? portDefs.value[0])
const pins = computed(() => currentPortDef.value.bits.map(value => ({ label: `${currentPortDef.value.label}${value}`, value })))
const currentPort = computed(() => state.value?.devices.gpio[port.value])
const currentPinHint = computed(() => profile.value.gpioHints[`${port.value}:${pin.value}`])
const currentPinPeripheral = computed(() => Boolean(((currentPort.value?.pmr ?? 0) >> pin.value) & 1))

function pinHint(bit: number) {
  return profile.value.gpioHints[`${port.value}:${bit}`]
}

watch(
  [profile, port],
  () => {
    if (!portByValue.value[port.value]) {
      port.value = profile.value.defaultGpio.port
      pin.value = profile.value.defaultGpio.pin
      return
    }
    const validBits = currentPortDef.value.bits
    if (!validBits.includes(pin.value)) {
      pin.value = validBits[0]
    }
  },
)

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
      :title="pinHint(bit) ? `${pinHint(bit)!.label}${pinHint(bit)!.desc ? ` · ${pinHint(bit)!.desc}` : ''}` : undefined"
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
      <small v-if="pinHint(bit)" class="pin-tag">{{ pinHint(bit)!.label }}</small>
    </button>
  </div>

  <div v-if="currentPinHint || currentPinPeripheral" class="pin-hint-bar">
    <n-tag v-if="currentPinHint" size="small" type="info" :bordered="false" class="mono-val">
      {{ currentPortDef.label }}{{ pin }} · {{ currentPinHint.label }}
    </n-tag>
    <n-tag v-if="currentPinPeripheral" size="small" type="warning" :bordered="false">
      外设复用 (PMR)
    </n-tag>
    <span v-if="currentPinHint?.desc" class="legend">{{ currentPinHint.desc }}</span>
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
          v-for="def in portDefs"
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
  min-width: 0;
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
.pin-tag {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10px;
  color: var(--accent);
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
