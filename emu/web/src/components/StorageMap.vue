<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref } from 'vue'
import { NAlert, NButton, NTag } from 'naive-ui'

import { fetchStorage, type Region } from '../storage'

const parts = ref<Region[]>([])
function isInteractive(row: Region) {
  return row.present && row.access !== '仅镜像' && row.access !== '未执行'
}
const groups = computed(() => {
  const byOwner = new Map<string, Region[]>()
  for (const part of parts.value) {
    const rows = byOwner.get(part.owner) ?? []
    rows.push(part)
    byOwner.set(part.owner, rows)
  }
  return Array.from(byOwner).sort(([, a], [, b]) => {
    const aActive = a.some(isInteractive) ? 0 : 1
    const bActive = b.some(isInteractive) ? 0 : 1
    return aActive - bActive
  })
})
function address(value: number) {
  return '0x' + value.toString(16).toUpperCase().padStart(6, '0')
}
const error = ref('')
const activity = ref<Record<string, 'read' | 'write' | 'rw'>>({})
const prevStats = new Map<string, { read: number; written: number }>()
let timer: number | undefined
let busy = false
async function refresh() {
  if (busy) return
  busy = true
  try {
    const next = await fetchStorage()
    const nextActivity: Record<string, 'read' | 'write' | 'rw'> = {}
    for (const item of next) {
      const r = item.read ?? 0
      const w = item.written ?? 0
      const prev = prevStats.get(item.id)
      if (prev) {
        const rd = r > prev.read
        const wr = w > prev.written
        if (rd && wr) nextActivity[item.id] = 'rw'
        else if (wr) nextActivity[item.id] = 'write'
        else if (rd) nextActivity[item.id] = 'read'
      }
      prevStats.set(item.id, { read: r, written: w })
    }
    activity.value = nextActivity
    parts.value = next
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
  timer = window.setInterval(refresh, 1500)
}
function stop() {
  window.clearInterval(timer)
  timer = undefined
}
onMounted(start)
onActivated(start)
onDeactivated(stop)
onUnmounted(stop)

interface Segment {
  label: string
  size: number
  covered: boolean
}
function segments(row: Region): Segment[] {
  if (!row.payload || !row.size) return []
  const offset = row.offset ?? 0
  const payloadSize = row.payload_size && row.payload_size > 0 ? row.payload_size : row.size / 2
  const result: Segment[] = []
  if (offset > 0) {
    result.push({ label: '低地址', size: offset, covered: false })
  }
  result.push({ label: row.payload, size: payloadSize, covered: true })
  const tail = row.size - offset - payloadSize
  if (tail > 0) {
    result.push({ label: '高地址', size: tail, covered: false })
  }
  return result
}
function size(n: number) {
  if (n >= 1048576 && n % 1048576 === 0) return n / 1048576 + ' MiB'
  if (n >= 1024) return Number((n / 1024).toFixed(3)) + ' KiB'
  return n + ' B'
}
function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(2)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`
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
  <p class="legend">左低右高，高亮为固件或资源所在区间。</p>
  <div class="map-scroll">
    <section
      v-for="[owner, rows] in groups"
      :key="owner"
      :class="{ 'muted-group': !rows.some(isInteractive) }"
    >
      <h3>{{ owner }}</h3>
      <article
        v-for="r in rows"
        :key="r.id"
        :class="{ 'muted-part': !isInteractive(r) }"
      >
        <div class="title-row">
          <strong>{{ r.id === 'rx-high' ? '高地址模拟窗口' : r.name }}</strong>
          <span class="mono-val">{{ r.size ? size(r.size) : '—' }}</span>
          <n-tag size="small" :bordered="false" :type="r.output ? 'success' : r.present ? 'info' : 'default'">{{ mode(r) }}</n-tag>
          <n-tag
            v-if="activity[r.id]"
            size="small"
            :bordered="false"
            :type="activity[r.id] === 'read' ? 'info' : 'warning'"
          >
            {{ activity[r.id] === 'rw' ? '读写中' : activity[r.id] === 'write' ? '写入中' : '读取中' }}
          </n-tag>
          <n-button v-if="r.present && r.id !== 'sd'" text type="primary" size="small" tag="a" :href="'/api/storage/' + r.id">导出</n-button>
        </div>
        <div class="legend">{{ r.mapping }}</div>
        <div
          v-if="r.payload"
          class="segments"
          :style="{ gridTemplateColumns: segments(r).map(s => `${s.size}fr`).join(' ') }"
          aria-label="固件与资源在芯片内的位置"
        >
          <span
            v-for="seg in segments(r)"
            :key="seg.label"
            :class="{ covered: seg.covered }"
          >
            {{ seg.label }} · {{ size(seg.size) }}
          </span>
        </div>
        <details v-if="r.override" class="route">
          <summary>只读覆盖 · {{ r.payload }} · {{ address(r.override.start) }}–{{ address(r.override.end) }}</summary>
          覆盖文件 <code>{{ r.override.file }}</code>
        </details>
        <div v-if="r.source || r.output || (isInteractive(r) && r.access !== 'RAM')" class="route">
          <template v-if="r.source || r.output">
            <span>文件：</span>
            <span v-if="r.source && r.source !== r.output"><code>{{ r.source }}</code> → </span>
            <code>{{ r.output || r.source }}</code>
          </template>
          <span v-if="isInteractive(r) && r.access !== 'RAM'" class="mono-val">
            <template v-if="r.source || r.output"> · </template>
            <template v-if="r.read != null">已读 {{ formatBytes(r.read) }} · </template>
            已写 {{ formatBytes(r.written ?? 0) }}
          </span>
        </div>
      </article>
    </section>
  </div>
</template>

<style scoped>
.map-scroll {
  max-height: calc(100vh - 280px);
  min-height: 280px;
  overflow-y: auto;
  padding-right: 6px;
}
section { margin: 15px 0; }
section:first-child { margin-top: 6px; }
h3 { font-size: 13px; margin: 0 0 4px; color: var(--accent); }
.muted-group { opacity: 0.58; filter: grayscale(0.75); }
.muted-group h3 { color: var(--muted); }
.muted-part { opacity: 0.72; }
.muted-group .muted-part { opacity: 1; }
article { padding: 9px 12px; border-left: 2px solid var(--line); background: var(--surface-soft); margin: 2px 0; }
.title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; }
strong { margin-right: auto; }
.legend, .route { font-size: 12px; line-height: 1.6; margin-top: 3px; white-space: normal; overflow-wrap: anywhere; }
summary { cursor: pointer; }
code { color: var(--accent); }
.segments { display: grid; grid-template-columns: 1fr 1fr; gap: 2px; font-size: 11px; margin-top: 6px; }
.segments span { padding: 5px 2px; text-align: center; background: var(--line); border-radius: 3px; }
.segments .covered { color: var(--accent); background: color-mix(in srgb, var(--accent) 15%, transparent); }
</style>
