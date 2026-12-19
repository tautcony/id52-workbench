<script setup lang="ts">
import { rxHighMapping } from '../rxMemory'
import { ref } from 'vue'
import { NButton, NEmpty, NInput, NInputNumber } from 'naive-ui'
import { hex, useConsole } from '../console'

const { state } = useConsole()
const address = ref(state.value?.model === 'ID-50' ? '0xE9E9' : '0x4B21A')
const length = ref(53)
const result = ref('')
const loading = ref(false)

async function read() {
  loading.value = true
  const query = new URLSearchParams({ address: address.value.trim(), length: String(length.value) })
  try {
    const response = await fetch('/api/memory?' + query, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error)
    const bytes = data.hex.split(' ')
    const lines = [`@ ${data.ticks} ms · ${bytes.length} B`]
    for (let i = 0; i < bytes.length; i += 16) {
      lines.push(hex(Number(data.address) + i) + '  ' + bytes.slice(i, i + 16).join(' '))
    }
    result.value = lines.join('\n')
  } catch (e) {
    result.value = String(e)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="control-heading">
    <h2>RAM 查看</h2>
    <span class="legend">仅读取普通 RAM，跳过 MMIO</span>
  </div>
  <form class="toolbar" @submit.prevent="read">
    <n-input
      v-model:value="address"
      size="small"
      placeholder="起始地址 (如 0x4B21A)"
      aria-label="起始地址"
      style="width: 160px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace"
    />
    <n-input-number v-model:value="length" size="small" :min="1" :max="4096" :precision="0" />
    <n-button attr-type="submit" type="primary" size="small" :loading="loading">读取 RAM</n-button>
  </form>
  <p class="legend">主 RAM 00000000–0007FFFF · {{ rxHighMapping }}<template v-if="state?.model !== 'ID-50'"> · IC28 外部 PSRAM 07000000–071FFFFF</template></p>
  <pre v-if="result" class="scroll mem-dump">{{ result }}</pre>
  <n-empty v-else size="small" description="输入地址并点击「读取 RAM」" style="margin: 18px 0" />
</template>

<style scoped>
.mem-dump {
  margin: 10px 0 0;
  padding: 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface-soft);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  line-height: 1.5;
}
</style>
