<script setup lang="ts">
import { computed, onActivated, ref, watch } from 'vue'
import {
  NAlert,
  NBreadcrumb,
  NBreadcrumbItem,
  NButton,
  NEmpty,
  NIcon,
  NPopconfirm,
  NTabPane,
  NTable,
  NTabs,
  NTag,
} from 'naive-ui'
import {
  ArrowUpOutline,
  CloudUploadOutline,
  DocumentOutline,
  DownloadOutline,
  FolderOutline,
  RefreshOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { fmt, useConsole } from '../console'

interface SdEntry {
  name: string
  is_dir: boolean
  size: number
  path: string
}

const SD_STATES = ['IDLE', 'READY', 'IDENT', 'STBY', 'TRAN', 'DATA', 'RCV', 'PRG']

const { state, running, notify, downloadSnapshot } = useConsole()
const rows = ref<Record<string, string>>({})
const warning = ref('')
const loading = ref(false)

const sdPath = ref('/')
const sdFs = ref('')
const sdEntries = ref<SdEntry[]>([])
const sdError = ref('')
const sdLoading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const nor = computed(() => state.value?.devices.nor)
const bankLabels = ['界面图像与频率字形', '图像、数字掩码与菜单字库', '索引资源', '用途待确认']

const sdRows = computed<Record<string, string>>(() => {
  const sd = state.value?.devices.sd
  if (!sd) return { SD卡: '未插入' } as Record<string, string>
  const mib = (sd.size_bytes / (1024 * 1024)).toFixed(sd.size_bytes % (1024 * 1024) === 0 ? 0 : 1)
  return {
    SD卡: '已插入',
    容量: `${mib} MiB (${fmt(sd.blocks)} 扇区)`,
    卡状态: SD_STATES[sd.state] ?? `STATE(${sd.state})`,
    总线宽度: sd.bus4 ? '4-bit' : '1-bit',
    已收命令: fmt(sd.commands),
  }
})

const breadcrumbs = computed(() => {
  const parts = sdPath.value.split('/').filter(Boolean)
  const items = [{ label: '根目录', path: '/' }]
  let acc = ''
  for (const part of parts) {
    acc += `/${part}`
    items.push({ label: part, path: acc })
  }
  return items
})

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`
}

async function refresh() {
  loading.value = true
  try {
    const response = await fetch('/api/diagnostics', { cache: 'no-store' })
    const { image, dsp, firmware_warning } = await response.json()
    if (!response.ok) throw new Error(response.statusText)
    rows.value = {
      主固件: image.firmware ?? '未知',
      RX: image.rx ?? '未知',
      主固件大小: `${fmt(image.size)} B`,
      主固件校验: image.valid ? '通过' : '未通过',
      DSP: dsp?.version ?? '未加载',
      DSP校验: dsp?.valid ? '通过' : '未通过',
      DSP版本副本: dsp?.consistent ? '一致' : '未确认',
    }
    warning.value = [firmware_warning, ...image.issues, ...(dsp?.warnings ?? [])].filter(Boolean).join(' · ')
  } catch (e) {
    rows.value = {}
    warning.value = String(e)
  } finally {
    loading.value = false
  }
}

async function refreshSdFiles(target = sdPath.value) {
  if (!state.value?.devices.sd) {
    sdEntries.value = []
    sdFs.value = ''
    sdError.value = ''
    return
  }
  sdLoading.value = true
  sdError.value = ''
  try {
    const response = await fetch(`/api/sd/files?path=${encodeURIComponent(target)}`, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || response.statusText)
    sdPath.value = data.path
    sdFs.value = data.fs
    sdEntries.value = data.entries
  } catch (e) {
    sdEntries.value = []
    sdError.value = e instanceof Error ? e.message : String(e)
  } finally {
    sdLoading.value = false
  }
}

function goUp() {
  if (sdPath.value === '/') return
  const parts = sdPath.value.split('/').filter(Boolean)
  parts.pop()
  refreshSdFiles(parts.length ? `/${parts.join('/')}` : '/')
}

function downloadSdFile(entry: SdEntry) {
  const link = document.createElement('a')
  link.href = `/api/sd/file?path=${encodeURIComponent(entry.path)}`
  link.download = entry.name
  link.click()
}

async function deleteSdFile(entry: SdEntry) {
  try {
    const response = await fetch(`/api/sd/file?path=${encodeURIComponent(entry.path)}`, { method: 'DELETE' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || response.statusText)
    if (Array.isArray(data.entries)) {
      sdEntries.value = data.entries
    } else {
      await refreshSdFiles()
    }
    notify(`已删除 ${entry.name}`, 'info')
  } catch (e) {
    notify(e instanceof Error ? e.message : String(e), 'error')
  }
}

async function handleUpload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  const targetPath = sdPath.value === '/' ? `/${file.name}` : `${sdPath.value}/${file.name}`
  try {
    const response = await fetch(`/api/sd/file?path=${encodeURIComponent(targetPath)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: await file.arrayBuffer(),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || response.statusText)
    if (Array.isArray(data.entries)) {
      sdEntries.value = data.entries
    } else {
      await refreshSdFiles()
    }
    notify(`已上传 ${file.name}`, 'info')
  } catch (e) {
    notify(e instanceof Error ? e.message : String(e), 'error')
  }
}

watch(running, (isRunning) => {
  if (!isRunning && state.value?.devices.sd != null) refreshSdFiles()
})

watch(() => state.value?.devices.sd != null, (present) => {
  if (present) refreshSdFiles('/')
  else {
    sdEntries.value = []
    sdError.value = ''
  }
})

onActivated(() => {
  refresh()
  refreshSdFiles()
})
</script>

<template>
  <n-tabs type="line" size="small" animated>
    <n-tab-pane name="info" tab="固件与状态">
      <div class="control-heading">
        <h2>固件与存储</h2>
        <span class="legend mono-val">EEPROM 已写入 {{ fmt(state?.eeprom_writes ?? 0) }} B</span>
      </div>
      <div class="toolbar">
        <n-button size="small" :loading="loading" @click="refresh">刷新诊断</n-button>
        <n-button size="small" secondary @click="downloadSnapshot">保存完整快照</n-button>
      </div>
      <dl class="details">
        <div v-if="nor">
          <dt>并行 NOR</dt>
          <dd>{{ formatSize(nor.size_bytes) }} · {{ nor.file ?? '仅本次会话' }}</dd>
        </div>
        <div v-for="(value, name) in sdRows" :key="name">
          <dt>{{ name }}</dt>
          <dd class="mono-val">{{ value }}</dd>
        </div>
        <div v-for="(value, name) in rows" :key="name">
          <dt>{{ name }}</dt>
          <dd class="mono-val">{{ value }}</dd>
        </div>
      </dl>
      <n-alert v-if="warning" type="warning" style="margin-top: 12px">{{ warning }}</n-alert>
    </n-tab-pane>

    <n-tab-pane name="nor" tab="并行 NOR">
      <n-empty v-if="!nor" description="未加载 16 MiB NOR 镜像" />
      <template v-else>
        <div class="control-heading">
          <h2>IC27 · 并行 NOR</h2>
          <n-tag size="small" :type="nor.file ? 'success' : 'default'">
            {{ nor.file ? '写入文件' : '仅本次会话' }}
          </n-tag>
        </div>
        <dl class="details">
          <div><dt>映射容量</dt><dd>{{ formatSize(nor.size_bytes) }}</dd></div>
          <div><dt>可写尾区</dt><dd>256 KiB · {{ nor.file ?? '内存' }}</dd></div>
          <div><dt>开机图标记</dt><dd>{{ nor.marker ? '已检测到' : '未检测到' }}</dd></div>
          <div><dt>本次启动</dt><dd>擦除 {{ fmt(nor.erases) }} 个扇区 · 写入 {{ fmt(nor.programmed) }} B</dd></div>
        </dl>
        <div class="toolbar">
          <n-button tag="a" href="/api/nor" size="small" secondary>下载可写尾区</n-button>
        </div>
        <p class="legend">在电台 SD Card → Opening Picture 中确认图片后，固件将图片写入 NOR。下次开机无需插卡。</p>
        <n-table size="small" :bordered="false">
          <thead><tr><th>Bank</th><th>用途</th><th>版本标记</th></tr></thead>
          <tbody>
            <tr v-for="(bank, i) in nor.banks" :key="i">
              <td>{{ i }}</td><td>{{ bankLabels[i] }}</td><td class="mono-val">{{ bank }}</td>
            </tr>
          </tbody>
        </n-table>
      </template>
    </n-tab-pane>

    <n-tab-pane name="files" tab="SD 卡文件">
      <n-empty v-if="!state?.devices.sd" description="未插入 SD 卡" style="margin: 32px 0" />
      <template v-else>
        <div class="control-heading">
          <h2>SD 卡文件浏览</h2>
          <div style="display: flex; gap: 6px; align-items: center">
            <n-tag v-if="sdFs" size="small" :bordered="false" type="info">{{ sdFs }}</n-tag>
            <span class="legend mono-val">{{ sdEntries.length }} 项</span>
          </div>
        </div>

        <div class="sd-toolbar">
          <n-breadcrumb class="sd-breadcrumb">
            <n-breadcrumb-item v-for="crumb in breadcrumbs" :key="crumb.path" @click="refreshSdFiles(crumb.path)">
              {{ crumb.label }}
            </n-breadcrumb-item>
          </n-breadcrumb>
          <div class="sd-actions">
            <n-button size="small" :disabled="sdPath === '/'" @click="goUp">
              <template #icon><n-icon :component="ArrowUpOutline" /></template>
              上级
            </n-button>
            <n-button size="small" :loading="sdLoading" @click="refreshSdFiles()">
              <template #icon><n-icon :component="RefreshOutline" /></template>
              刷新
            </n-button>
            <n-button size="small" type="primary" secondary :disabled="running" @click="fileInput?.click()">
              <template #icon><n-icon :component="CloudUploadOutline" /></template>
              上传
            </n-button>
            <input ref="fileInput" type="file" hidden @change="handleUpload" />
          </div>
        </div>

        <n-alert v-if="running" type="info" style="margin-bottom: 8px">
          模拟器运行中，请先暂停后再上传或删除 SD 卡文件
        </n-alert>
        <n-alert v-if="sdError" type="warning" style="margin-top: 8px">{{ sdError }}</n-alert>
        <n-empty v-else-if="!sdEntries.length && !sdLoading" description="此目录为空" style="margin: 24px 0" />
        <div v-else class="sd-table-wrap">
          <n-table size="small" :bordered="true" :single-line="false">
            <thead>
              <tr>
                <th>名称</th>
                <th style="width: 96px; text-align: right">大小</th>
                <th style="width: 112px; text-align: right">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="entry in sdEntries"
                :key="entry.path"
                :class="{ 'sd-dir-row': entry.is_dir }"
                @click="entry.is_dir && refreshSdFiles(entry.path)"
              >
                <td>
                  <div class="sd-name-cell">
                    <n-icon :size="16" :component="entry.is_dir ? FolderOutline : DocumentOutline" />
                    <span class="mono-val">{{ entry.name }}</span>
                  </div>
                </td>
                <td class="mono-val" style="text-align: right">
                  {{ entry.is_dir ? '—' : formatSize(entry.size) }}
                </td>
                <td style="text-align: right" @click.stop>
                  <div v-if="!entry.is_dir" class="sd-row-ops">
                    <n-button size="tiny" quaternary title="下载" @click="downloadSdFile(entry)">
                      <template #icon><n-icon :component="DownloadOutline" /></template>
                    </n-button>
                    <n-popconfirm positive-text="删除" negative-text="取消" @positive-click="deleteSdFile(entry)">
                      <template #trigger>
                        <n-button size="tiny" quaternary type="error" title="删除" :disabled="running">
                          <template #icon><n-icon :component="TrashOutline" /></template>
                        </n-button>
                      </template>
                      确认删除 {{ entry.name }}？
                    </n-popconfirm>
                  </div>
                  <span v-else class="legend">目录</span>
                </td>
              </tr>
            </tbody>
          </n-table>
        </div>
      </template>
    </n-tab-pane>
  </n-tabs>
</template>

<style scoped>
.sd-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.sd-breadcrumb {
  min-width: 0;
  overflow-x: auto;
}

.sd-actions {
  display: flex;
  gap: 6px;
  align-items: center;
}

.sd-table-wrap {
  margin-top: 6px;
  max-height: 300px;
  overflow-y: auto;
}

.sd-dir-row {
  cursor: pointer;
}

.sd-dir-row:hover td {
  background: rgba(128, 128, 128, 0.08);
}

.sd-name-cell {
  display: flex;
  gap: 8px;
  align-items: center;
}

.sd-row-ops {
  display: inline-flex;
  gap: 2px;
  justify-content: flex-end;
}
</style>
