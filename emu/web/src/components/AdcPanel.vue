<script setup lang="ts">
import { ref, watch } from 'vue'
import { NInputNumber, NButton, NSelect } from 'naive-ui'
import { useConsole, hex } from '../console'
const { state, apply } = useConsole()
const unit = ref(0)
const channel = ref(6)
const value = ref(0)
watch(() => state.value?.devices.adc.channels[unit.value][channel.value], v => value.value = v ?? 0, { immediate: true })
</script>
<template>
  <div class="toolbar">
    <n-select size="small" v-model:value="unit" :options="[0,1].map(value => ({ value, label: 'S12AD' + value }))" />
    <span>CH{{ channel }}</span>
    <n-input-number size="small" v-model:value="value" :min="0" :max="4095" :precision="0" />
    <n-button size="small" type="primary" @click="apply({ type:'adc', unit, channel, value })">应用</n-button>
  </div>
  <p class="legend">选择通道并设置 12 位采样值 · 已转换 {{ state?.devices.adc.conversions }} 次</p>
  <div class="registers">
    <button v-for="(sample, i) in state?.devices.adc.channels[unit]" :key="i" :class="{ selected: i === channel }"
            @click="channel = i; value = sample">CH{{ i }} <b>{{ hex(sample, 3) }}</b></button>
  </div>
</template>
