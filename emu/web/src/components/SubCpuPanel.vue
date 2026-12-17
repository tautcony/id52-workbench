<script setup lang="ts">
import { computed, ref } from 'vue'
import { NSelect, NButton, NInputNumber } from 'naive-ui'
import { useConsole } from '../console'
const { state, apply } = useConsole()
const sub = computed(() => state.value?.devices.subcpu)
const key = ref('SQL')
const ticks = ref(100)
</script>
<template>
  <div v-if="sub">
    <div class="control-heading"><h2>Sub-CPU</h2>{{ sub.connected ? '已连接' : '未连接' }}</div>
    <dl class="details">
      <div><dt>发送 / 接收</dt><dd>{{ sub.tx }} / {{ sub.rx }}</dd></div>
      <div><dt>DIAL / VOL</dt><dd>{{ sub.encoders.join(' / ') }}</dd></div>
      <div><dt>当前按键</dt><dd>{{ sub.pressed.join(' + ') || '无' }}</dd></div>
    </dl>
    <div class="toolbar">
      <n-select size="small" v-model:value="key" :options="sub.keys.map(value => ({ label:value, value }))" />
      <n-input-number size="small" v-model:value="ticks" :min="1" :max="3000" :precision="0" />
      <span>ms</span><n-button size="small" @click="apply({type:'key', key, ticks})">按下并释放</n-button>
    </div>
    <p class="legend">状态帧 · 53 字节</p><code>{{ sub.payload }}</code>
  </div>
</template>
