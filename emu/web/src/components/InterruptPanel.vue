<script setup lang="ts">
import { computed, ref } from 'vue'
import { NEmpty, NSwitch, NTag } from 'naive-ui'
import { fmt, useConsole } from '../console'
import { getHardwareProfile } from '../hardwareHints'

const { state } = useConsole()
const enabledOnly = ref(true)

const irqHints = computed(() => getHardwareProfile(state.value?.model).irqHints)

const visibleIrqs = computed(() => {
  const irqs = state.value?.devices.irq ?? []
  return enabledOnly.value ? irqs.filter(i => i.enabled) : irqs
})
</script>

<template>
  <div v-if="state">
    <div class="control-heading">
      <h2>中断与定时器</h2>
      <label class="legend" style="display: flex; align-items: center; gap: 6px; cursor: pointer">
        仅已使能
        <n-switch v-model:value="enabledOnly" size="small" />
      </label>
    </div>
    <div v-if="visibleIrqs.length" class="scroll" style="margin-top: 10px">
      <table class="irq-table">
        <colgroup>
          <col style="width: 64px" />
          <col />
          <col style="width: 72px" />
          <col style="width: 64px" />
          <col style="width: 72px" />
          <col style="width: 100px" />
        </colgroup>
        <thead>
          <tr>
            <th>向量</th>
            <th>说明</th>
            <th class="mono-val">优先级</th>
            <th>使能</th>
            <th>挂起</th>
            <th class="mono-val">已投递</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="irq in visibleIrqs" :key="irq.vector">
            <td class="mono-val" style="text-align: left">V{{ irq.vector }}</td>
            <td class="legend" :title="irqHints[irq.vector]?.desc">{{ irqHints[irq.vector]?.label ?? '—' }}</td>
            <td class="mono-val">{{ irq.priority }}</td>
            <td>
              <n-tag size="tiny" :type="irq.enabled ? 'success' : 'default'" :bordered="false">
                {{ irq.enabled ? '是' : '否' }}
              </n-tag>
            </td>
            <td>
              <n-tag size="tiny" :type="irq.pending ? 'warning' : 'default'" :bordered="false">
                {{ irq.pending ? '挂起' : '—' }}
              </n-tag>
            </td>
            <td class="mono-val">{{ fmt(irq.delivered) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <n-empty v-else size="small" description="当前筛选下无中断向量" style="margin: 16px 0" />

    <p class="legend" style="margin-top: 14px">TMR0/1 · <code>{{ state.devices.timers.tmr01 }}</code></p>
    <dl class="details">
      <template v-for="unit in (['tpu', 'cmt'] as const)" :key="unit">
        <div v-for="(timer, i) in state.devices.timers[unit]" :key="i">
          <dt>{{ unit.toUpperCase() }}{{ i }}</dt>
          <dd class="mono-val">{{ timer.running ? '运行' : '停止' }} · {{ fmt(timer.counter) }} / {{ fmt(timer.compare) }}</dd>
        </div>
      </template>
    </dl>
  </div>
</template>

<style scoped>
.irq-table {
  width: 100%;
  table-layout: fixed;
}
.irq-table th,
.irq-table td {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.irq-table .mono-val {
  font-variant-numeric: tabular-nums;
}
</style>
