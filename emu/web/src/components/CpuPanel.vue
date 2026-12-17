<script setup lang="ts">
import { NButton } from 'naive-ui'
import { hex } from '../console'
import { useConsole } from '../console'

const { state, apply, running } = useConsole()
</script>

<template>
  <div class="control-heading"><h2>RX CPU</h2><code>INTB {{ hex(state?.devices.cpu.intb ?? 0) }}</code></div>
  <div class="toolbar">
    <n-button size="small" :disabled="running" @click="apply({ type: 'steps', count: 1 })">单步指令</n-button>
    <span>PC {{ state?.pc }} · PSW {{ hex(state?.devices.cpu.psw ?? 0) }}</span>
  </div>
  <div v-if="state" class="registers">
    <code v-for="(r, i) in state.devices.cpu.registers" :key="i">R{{ i }} <b>{{ hex(r) }}</b></code>
  </div>
</template>
