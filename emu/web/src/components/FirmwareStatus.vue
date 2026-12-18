<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NIcon, NTag } from 'naive-ui'
import { DownloadOutline, RefreshOutline } from '@vicons/ionicons5'
import { fmt, useConsole } from '../console'
import { fetchStorage, type Region } from '../storage'

interface Diagnostics {
  image: { firmware: string | null; rx: string | null; size: number; valid: boolean; issues: string[] }
  dsp?: { version: string | null; size: number; valid: boolean; consistent: boolean; warnings: string[] }
  firmware_warning?: string
}

const { state, downloadSnapshot } = useConsole()
const devices = computed(() => state.value?.devices)
const sd = computed(() => devices.value?.sd)
const sdStates = ['IDLE', 'READY', 'IDENT', 'STBY', 'TRAN', 'DATA', 'RCV', 'PRG']
const regions = ref<Record<string, Region>>({})
const diagnostics = ref<Diagnostics>()
const error = ref('')
const loading = ref(false)
const checked = ref('')
const warnings = computed(() => {
  const d = diagnostics.value
  return d ? [d.firmware_warning, ...d.image.issues, ...(d.dsp?.warnings ?? [])].filter(Boolean) : []
})
function source(id: string) {
  const r = regions.value[id]
  if (!r) return '—'
  if (!r.present) return '未挂载'
  const file = r.override ? r.override.file + ' · 只读覆盖' : r.output || r.source || '会话内'
  return id === 'sd' ? file : r.owner.split(' · ')[0] + ' · ' + file
}
function size(bytes: number) {
  if (bytes >= 1048576) return Number((bytes / 1048576).toFixed(2)) + ' MiB'
  return fmt(bytes / 1024) + ' KiB'
}
const versions = computed(() => {
  if (!diagnostics.value) return []
  const { image, dsp } = diagnostics.value
  return [
    { id: 'rx-code', title: '主控固件', version: image.firmware, detail: 'RX ' + (image.rx ?? '未知'),
      size: image.size, valid: image.valid, result: image.valid ? '版本头正常' : '检查异常' },
    { id: 'spi', title: 'DSP 固件', version: dsp?.version, detail: 'SPI NOR',
      size: dsp?.size, valid: dsp?.valid, result: !dsp ? '未加载' : !dsp.consistent ? '副本未确认' : dsp.valid ? '版本副本一致' : '检查异常' },
  ]
})
async function refresh() {
  if (loading.value) return
  loading.value = true
  try {
    const [response, inventory] = await Promise.all([
      fetch('/api/diagnostics', { cache: 'no-store' }), fetchStorage(),
    ])
    if (!response.ok) throw new Error(response.statusText)
    diagnostics.value = await response.json()
    regions.value = Object.fromEntries(inventory.map(r => [r.id, r]))
    checked.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
    error.value = ''
  } catch (e) {
    error.value = '无法刷新固件信息 · ' + String(e)
  } finally {
    loading.value = false
  }
}
let active = true
onMounted(refresh)
onActivated(() => { active = true; refresh() })
onDeactivated(() => { active = false })
watch(() => state.value?.ticks, (now, before) => {
  if (active && now != null && (before == null || now < before)) refresh()
})
</script>

<template>
  <div class="firmware" :aria-busy="loading">
    <header class="control-heading">
      <h2>固件版本 <small v-if="checked">{{ checked }} 更新</small></h2>
      <div class="actions">
        <n-button size="small" :loading="loading" @click="refresh">
          <template #icon><n-icon :component="RefreshOutline" /></template>刷新诊断
        </n-button>
        <n-button size="small" secondary type="primary" @click="downloadSnapshot">
          <template #icon><n-icon :component="DownloadOutline" /></template>保存完整快照
        </n-button>
      </div>
    </header>
    <n-alert v-if="error" type="error">{{ error }}{{ checked ? '，保留上次诊断结果' : '' }}</n-alert>
    <n-alert v-if="warnings.length" type="warning">
      <div v-for="(message, i) in warnings" :key="i">{{ message }}</div>
    </n-alert>
    <div v-if="versions.length" class="versions">
      <section v-for="v in versions" :key="v.id">
        <div class="line">
          <strong>{{ v.title }}</strong>
          <n-tag size="small" :bordered="false" :type="v.valid ? 'success' : 'warning'">{{ v.result }}</n-tag>
        </div>
        <div class="version mono-val">{{ v.version || '未识别' }}</div>
        <div class="legend">{{ v.detail }} · {{ v.size ? size(v.size) : '—' }}</div>
        <div class="file">{{ source(v.id) }}</div>
      </section>
    </div>
    <div v-if="state?.model !== 'ID-50'" class="row">
      <div class="line"><strong>界面资源与字库</strong><span class="file">{{ source('parallel') }}</span></div>
      <div v-if="devices?.nor?.banks.length" class="banks">
        <div v-for="(bank, i) in devices.nor.banks" :key="i">
          <span class="legend">Bank {{ i }}</span>
          <span class="mono-val">{{ bank.replace(/^DX3867\s+/, '') || '—' }}</span>
        </div>
      </div>
      <span v-else class="legend">无资源版本标记</span>
    </div>
    <h2 class="status-title">实时状态</h2>
    <div v-if="devices && state?.model !== 'ID-50'" class="row">
      <div class="line"><strong>副控通信</strong><span class="file">{{ source('sub-code') }}</span></div>
      <div class="legend">
        <b :class="{ ok: devices.subcpu.connected }">{{ devices.subcpu.connected ? '已连接' : '未连接' }}</b>
        · 协议模拟，未执行镜像 · 发送 {{ fmt(devices.subcpu.tx) }} 帧 · 接收 {{ fmt(devices.subcpu.rx) }} 帧
      </div>
    </div>
    <div class="row">
      <div class="line"><strong>EEPROM</strong><span class="file">{{ source('eeprom') }}</span></div>
      <div v-if="regions.eeprom" class="legend">{{ regions.eeprom.output ? '文件写回' : '会话内修改' }} · 已写入 {{ fmt(state?.eeprom_writes) }} B</div>
    </div>
    <div class="row">
      <div class="line"><strong>SD 卡</strong><span class="file">{{ !devices ? '等待连接' : sd ? source('sd') : '未插入' }}</span></div>
      <div v-if="sd" class="legend">
        <b class="ok">{{ sdStates[sd.state] ?? sd.state }}</b> · {{ size(sd.size_bytes) }} · {{ fmt(sd.blocks) }} 扇区 ·
        {{ sd.bus4 ? 4 : 1 }}-bit · 已收 {{ fmt(sd.commands) }} 条命令
      </div>
    </div>
  </div>
</template>

<style scoped>
.firmware { container-type: inline-size; max-height: calc(100vh - 260px); min-height: 280px; overflow: auto; padding-right: 5px; }
.actions, .line { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 10px; }
.line { justify-content: space-between; }
small, .file { color: var(--muted); font-size: 12px; font-weight: 400; overflow-wrap: anywhere; }
small { margin-left: 6px; }
.versions, .banks { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 12px; }
.versions section { background: var(--surface-soft); border: 1px solid var(--line); border-radius: 9px; padding: 12px 14px; }
.version { text-align: left; font-size: 23px; font-weight: 600; margin: 6px 0 1px; line-height: 1.25; }
.versions .file { margin-top: 8px; padding-top: 7px; border-top: 1px solid var(--line); }
.row { padding: 11px 2px; border-bottom: 1px solid var(--line); }
.row > .legend { margin-top: 3px; }
.banks { grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0; background: var(--surface-soft); margin-top: 8px; border-radius: 6px; overflow: hidden; }
.banks div { display: flex; flex-wrap: wrap; justify-content: center; gap: 2px 8px; padding: 7px; overflow-wrap: anywhere; }
.banks div + div { border-left: 1px solid var(--line); }
.status-title { margin: 16px 0 0; font-size: 15px; }
.ok { color: var(--accent); font-weight: 600; }
.n-alert { margin-top: 10px; }
@container (max-width: 465px) {
  .versions { grid-template-columns: 1fr; }
  .banks { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .banks div:nth-child(odd) { border-left: none; }
}
</style>
