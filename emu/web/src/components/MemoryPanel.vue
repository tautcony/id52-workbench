<script setup lang="ts">
import { ref } from 'vue'
import { NInputNumber, NButton } from 'naive-ui'
import { hex } from '../console'
const address = ref('0x4B21A')
const length = ref(53)
const result = ref('')
async function read() {
  const query = new URLSearchParams({ address: address.value.trim(), length: String(length.value) })
  try {
    const response = await fetch('/api/memory?' + query, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error)
    const bytes = data.hex.split(' ')
    const lines = [data.ticks + ' ms']
    for (let i=0; i<bytes.length; i+=16) lines.push(hex(Number(data.address)+i) + '  ' + bytes.slice(i,i+16).join(' '))
    result.value = lines.join('\n')
  } catch (e) { result.value = String(e) }
}
</script>
<template>
  <form class="toolbar" @submit.prevent="read">
    <input aria-label="起始地址" v-model="address" size="12" required>
    <n-input-number size="small" v-model:value="length" :min="1" :max="4096" :precision="0" />
    <n-button attr-type="submit" type="primary" size="small">读取 RAM</n-button>
  </form>
  <p class="legend">片内 0x00000000–0x0007FFFF · 外部 0x07000000–0x077FFFFF</p>
  <pre class="scroll">{{ result }}</pre>
</template>
