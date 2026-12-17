<script setup lang="ts">
import { ref } from 'vue'
import { NSwitch } from 'naive-ui'
import { useConsole } from '../console'
const { state } = useConsole()
const enabledOnly = ref(true)
</script>
<template>
  <div v-if="state">
    <div class="control-heading"><h2>中断与定时器</h2>
      <label>仅已使能 <n-switch size="small" v-model:value="enabledOnly" /></label>
    </div>
    <div class="scroll">
      <table>
        <thead><tr><th>向量</th><th>优先级</th><th>使能</th><th>挂起</th><th>已投递</th></tr></thead>
        <tbody>
          <tr v-for="irq in state.devices.irq.filter(i => !enabledOnly || i.enabled)" :key="irq.vector">
            <td>{{ irq.vector }}</td><td>{{ irq.priority }}</td><td>{{ +irq.enabled }}</td>
            <td>{{ +irq.pending }}</td><td>{{ irq.delivered }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="legend">TMR0/1 · {{ state.devices.timers.tmr01 }}</p>
    <dl class="details">
      <template v-for="unit in (['tpu', 'cmt'] as const)" :key="unit">
        <div v-for="(timer, i) in state.devices.timers[unit]" :key="i">
          <dt>{{ unit.toUpperCase() }}{{ i }}</dt>
          <dd>{{ timer.running ? '运行' : '停止' }} · {{ timer.counter }} / {{ timer.compare }}</dd>
        </div>
      </template>
    </dl>
  </div>
</template>
