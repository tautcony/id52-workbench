<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref } from 'vue'
import { NAlert, NButton, NTable, NTag } from 'naive-ui'
import { fmt, useConsole } from '../console'

interface Region {
  id: string
  owner: string
  name: string
  size: number
  mapping: string
  access: string
  payload?: string
  offset?: number
  override?: { file: string; start: number; end: number }
  present: boolean
  source?: string
  output?: string
  written?: number
}
const { state } = useConsole()
const nor = computed(() => state.value?.devices.nor)
const bankLabels = ['界面图像与频率字形', '图像、数字掩码与菜单字库', '索引资源', '用途待确认']
const parts = ref<Region[]>([])
const groups = computed(() => {
  const byOwner = new Map<string, Region[]>()
  for (const part of parts.value) {
    const rows = byOwner.get(part.owner) ?? []
    rows.push(part)
    byOwner.set(part.owner, rows)
  }
  return Array.from(byOwner)
})
function address(value: number) {
  return '0x' + value.toString(16).toUpperCase().padStart(6, '0')
}
const error = ref('')
let timer: number | undefined
let busy = false
async function refresh() {
  if (busy) return
  busy = true
  try {
    const response = await fetch('/api/storage', { cache: 'no-store' })
    if (!response.ok) throw new Error(response.statusText)
    parts.value = await response.json()
    error.value = ''
  } catch (e) {
    error.value = String(e)
  } finally {
    busy = false
  }
}
function start() {
  if (timer !== undefined) return
  refresh()
  timer = window.setInterval(refresh, 2500)
}
function stop() {
  window.clearInterval(timer)
  timer = undefined
}
onMounted(start)
onActivated(start)
onDeactivated(stop)
onUnmounted(stop)

function size(n: number) {
  return n >= 1048576 ? n / 1048576 + ' MiB' : n / 1024 + ' KiB'
}
function mode(row: Region) {
  if (!row.present) return row.access === '未执行' ? '协议模拟' : '未挂载'
  if (row.override) return '部分只读'
  if (row.output) return '文件写回'
  if (row.access === '仅镜像' || row.access === '未执行') return '仅镜像'
  return row.access === 'RAM' ? '易失' : '会话内'
}
</script>

<template>
  <div class="control-heading">
    <h2>存储拓扑</h2>
    <n-button size="small" @click="refresh">刷新</n-button>
  </div>
  <n-alert v-if="error" type="error">{{ error }}</n-alert>
  <p class="legend">高亮区表示固件或资源在芯片中的位置，左低右高。副控与 DSP 仅模拟通信协议。</p>
  <section v-for="[owner, rows] in groups" :key="owner">
    <h3>{{ owner }}</h3>
    <article v-for="r in rows" :key="r.id">
      <div class="title-row">
        <strong>{{ r.name }}</strong>
        <span class="mono-val">{{ r.size ? size(r.size) : '—' }}</span>
        <n-tag size="small" :bordered="false" :type="r.output ? 'success' : r.present ? 'info' : 'default'">{{ mode(r) }}</n-tag>
        <n-button v-if="r.present && r.id !== 'sd'" text type="primary" size="small" tag="a" :href="'/api/storage/' + r.id">导出</n-button>
      </div>
      <div class="legend">{{ r.mapping }}</div>
      <div v-if="r.payload" class="segments" aria-label="固件与资源在芯片内的位置">
        <span v-for="(label, index) in ['低地址', '高地址']" :key="label"
          :class="{ covered: index * r.size / 2 === r.offset }">
          {{ index * r.size / 2 === r.offset ? r.payload : label }} · {{ size(r.size / 2) }}
        </span>
      </div>
      <details v-if="r.override" class="route">
        <summary>只读覆盖 · {{ r.payload }} · {{ address(r.override.start) }}–{{ address(r.override.end) }}</summary>
        覆盖文件 <code>{{ r.override.file }}</code>
      </details>
      <div v-if="r.source || r.output || r.written" class="route">
        <span>文件：</span>
        <span v-if="r.source && r.source !== r.output"><code>{{ r.source }}</code> → </span>
        <code>{{ r.output || r.source || r.name }}</code>
        <span v-if="r.written"> · 已写 {{ fmt(r.written) }} B</span>
      </div>
      <div v-if="r.id === 'rx-code'" class="legend">主控固件起点 0xFFE00000 · FACI 擦写</div>
      <div v-if="r.id === 'parallel'" class="legend">每页 16 MiB · 第 0 页含资源 Bank 0–3 与 256 KiB 开机图区</div>
      <details v-if="r.id === 'parallel' && nor" class="route nor-details">
        <summary>
          开机图区（256 KiB）· {{ nor.marker ? '已检测到标记' : '未检测到标记' }} · 擦除 {{ fmt(nor.erases) }} 扇区 · 写入 {{ fmt(nor.programmed) }} B
        </summary>
        <div class="nor-body">
          <div class="nor-actions">
            <n-button tag="a" href="/api/nor" size="small" secondary>下载开机图区</n-button>
            <span class="legend">在电台 SD Card → Opening Picture 中确认图片后写入 NOR，下次开机无需插卡。</span>
          </div>
          <n-table size="small" :bordered="false">
            <thead><tr><th>Bank</th><th>用途</th><th>版本标记</th></tr></thead>
            <tbody>
              <tr v-for="(bank, i) in nor.banks" :key="i">
                <td>{{ i }}</td><td>{{ bankLabels[i] }}</td><td class="mono-val">{{ bank }}</td>
              </tr>
            </tbody>
          </n-table>
        </div>
      </details>
    </article>
  </section>
</template>

<style scoped>
section { margin: 15px 0; }
h3 { font-size: 13px; margin: 0 0 4px; color: var(--accent); }
article { padding: 9px 12px; border-left: 2px solid var(--line); background: var(--surface-soft); margin: 2px 0; }
.title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; }
strong { margin-right: auto; }
.legend, .route { font-size: 12px; line-height: 1.6; margin-top: 3px; white-space: normal; overflow-wrap: anywhere; }
summary { cursor: pointer; }
.nor-body { margin-top: 8px; display: flex; flex-direction: column; gap: 8px; }
.nor-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
code { color: var(--accent); }
.segments { display: grid; grid-template-columns: 1fr 1fr; gap: 2px; font-size: 11px; margin-top: 6px; }
.segments span { padding: 5px 2px; text-align: center; background: var(--line); border-radius: 3px; }
.segments .covered { color: var(--accent); background: color-mix(in srgb, var(--accent) 15%, transparent); }
</style>
