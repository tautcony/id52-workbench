<script setup lang="ts">
import { ref, onActivated } from 'vue'
import { NButton } from 'naive-ui'
import { useConsole } from '../console'
const { state, downloadSnapshot } = useConsole()
const rows = ref<Record<string, string>>({})
const warning = ref('')
async function refresh() {
  try {
    const response = await fetch('/api/diagnostics', {cache:'no-store'})
    const { image, dsp, firmware_warning } = await response.json()
    if (!response.ok) throw new Error(response.statusText)
    rows.value = {
      主固件: image.firmware ?? '未知',
      RX: image.rx ?? '未知',
      主固件大小: image.size + ' B',
      主固件校验: image.valid ? '通过' : '未通过',
      DSP: dsp?.version ?? '未加载',
      DSP校验: dsp?.valid ? '通过' : '未通过',
      DSP版本副本: dsp?.consistent ? '一致' : '未确认',
    }
    warning.value = [firmware_warning, ...image.issues, ...(dsp?.warnings ?? [])].filter(Boolean).join(' · ')
  } catch (e) { rows.value = {}; warning.value = String(e) }
}
onActivated(refresh)
</script>
<template>
  <div class="control-heading"><h2>固件与 DSP</h2>EEPROM 已写入 {{ state?.eeprom_writes }} B</div>
  <div class="toolbar">
    <n-button size="small" @click="refresh">刷新诊断</n-button>
    <n-button size="small" @click="downloadSnapshot">保存完整快照</n-button>
  </div>
  <dl class="details">
    <div v-for="(value, name) in rows" :key="name">
      <dt>{{ name }}</dt><dd class="mono-val">{{ value }}</dd>
    </div>
  </dl>
  <p v-if="warning">{{ warning }}</p>
</template>
