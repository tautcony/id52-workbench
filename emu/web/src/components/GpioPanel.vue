<script setup lang="ts">
import { ref } from 'vue'
import { NSelect, NButton } from 'naive-ui'
import { useConsole, hex } from '../console'
const { state, apply } = useConsole()
const ports = Array.from('0123456789ABCDEFGHJ', (letter, value) => ({ label: 'P' + letter, value }))
const pins = Array.from({ length: 8 }, (_, value) => ({ label: 'bit ' + value, value }))
const port = ref(3)
const pin = ref(1)
function drive(level: number | null) {
  apply({ type: 'gpio', port: port.value, pin: pin.value, level })
}
</script>
<template>
  <div class="toolbar">
    <n-select size="small" v-model:value="port" :options="ports" />
    <n-select size="small" v-model:value="pin" :options="pins" />
    <n-button size="small" @click="drive(0)">拉低</n-button>
    <n-button size="small" @click="drive(1)">拉高</n-button>
    <n-button size="small" @click="drive(null)">释放</n-button>
  </div>
  <p class="legend">外部驱动可能与按键或总线共用引脚。释放后由设备和上拉决定电平。</p>
  <div class="scroll">
    <table>
      <thead><tr><th>端口</th><th>PIDR</th><th>PODR</th><th>PDR</th><th>掩码</th><th>驱动</th></tr></thead>
      <tbody>
        <tr v-for="(p, i) in state?.devices.gpio" :key="i" :class="{ selected: i === port }">
          <td>{{ ports[i].label }}</td>
          <td v-for="(n, j) in [p.input,p.output,p.direction,p.mask,p.drive]" :key="j">{{ hex(n,2) }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
