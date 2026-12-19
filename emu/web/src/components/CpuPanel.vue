<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NTag } from 'naive-ui'
import { fmt, hex, useConsole } from '../console'

const { state, apply, running, busy } = useConsole()

const pswSummary = computed(() => {
  const psw = state.value?.devices.cpu.psw ?? 0
  const ipl = (psw >>> 24) & 0xf
  const flags = [
    psw & (1 << 16) ? 'I' : '·',
    psw & (1 << 3) ? 'O' : '·',
    psw & (1 << 2) ? 'S' : '·',
    psw & (1 << 1) ? 'Z' : '·',
    psw & (1 << 0) ? 'C' : '·',
  ].join('')
  return `IPL=${ipl} [${flags}]`
})
</script>

<template>
  <div class="control-heading">
    <h2>RX CPU</h2>
    <div style="display: flex; align-items: center; gap: 8px">
      <n-tag v-if="state" size="small" :type="state.devices.cpu.waiting ? 'warning' : 'default'" :bordered="false">
        {{ state.devices.cpu.waiting ? 'WAIT 等待中断' : '执行态' }}
      </n-tag>
      <code class="mono-val">INTB 0x{{ hex(state?.devices.cpu.intb ?? 0) }}</code>
    </div>
  </div>
  <div class="toolbar">
    <n-button size="small" :disabled="running || busy || !state" @click="apply({ type: 'steps', count: 1 })">
      单步 (+1)
    </n-button>
    <n-button size="small" :disabled="running || busy || !state" @click="apply({ type: 'steps', count: 10 })">
      +10 步
    </n-button>
    <span class="mono-val">
      PC 0x{{ state?.pc ?? '00000000' }} · PSW {{ hex(state?.devices.cpu.psw ?? 0) }} ({{ pswSummary }})
    </span>
  </div>
  <p v-if="state" class="legend">累计指令 {{ fmt(state.steps) }} 步</p>
  <div v-if="state" class="registers">
    <code v-for="(r, i) in state.devices.cpu.registers" :key="i">R{{ i }} <b>{{ hex(r) }}</b></code>
  </div>
</template>
