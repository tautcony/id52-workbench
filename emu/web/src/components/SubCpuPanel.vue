<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSelect, NTag } from 'naive-ui'
import { fmt, useConsole } from '../console'

const { state, apply, busy } = useConsole()
const sub = computed(() => state.value?.devices.subcpu)
const key = ref('SQL')
const ticks = ref(100)

watch(
  () => sub.value?.keys,
  keys => {
    if (keys?.length && !keys.includes(key.value)) {
      key.value = keys[0]
    }
  },
  { immediate: true },
)
</script>

<template>
  <div v-if="sub">
    <div class="control-heading">
      <h2>Sub-CPU</h2>
      <n-tag size="small" :type="sub.connected ? 'success' : 'default'" :bordered="false">
        {{ sub.connected ? '已连接' : '未连接' }}
      </n-tag>
    </div>
    <dl class="details" style="margin-top: 8px">
      <div><dt>发送 / 接收帧</dt><dd class="mono-val">{{ fmt(sub.tx) }} / {{ fmt(sub.rx) }}</dd></div>
      <div><dt>DIAL / VOL</dt><dd class="mono-val">{{ sub.encoders.join(' / ') }}</dd></div>
      <div><dt>当前按键</dt><dd class="mono-val">{{ sub.pressed.join(' + ') || '无' }}</dd></div>
    </dl>
    <div class="toolbar">
      <n-select size="small" v-model:value="key" :options="sub.keys.map(value => ({ label: value, value }))" />
      <n-input-number size="small" v-model:value="ticks" :min="1" :max="3000" :precision="0" />
      <span class="legend">ms</span>
      <n-button size="small" type="primary" :disabled="busy" @click="apply({ type: 'key', key, ticks })">
        按下并释放
      </n-button>
    </div>
    <p class="legend">状态帧 · 53 字节</p>
    <pre class="payload-box">{{ sub.payload }}</pre>
  </div>
</template>

<style scoped>
.payload-box {
  margin: 6px 0 0;
  padding: 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface-soft);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
