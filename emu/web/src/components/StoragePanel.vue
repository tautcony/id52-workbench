<script setup lang="ts">
import { computed, onActivated, ref, watch } from 'vue'
import {
  NAlert,
  NBreadcrumb,
  NBreadcrumbItem,
  NButton,
  NEmpty,
  NIcon,
  NInput,
  NModal,
  NPopconfirm,
  NTabPane,
  NTable,
  NTabs,
  NTag,
} from 'naive-ui'
import {
  AddOutline,
  ArrowUpOutline,
  CloudUploadOutline,
  CreateOutline,
  DocumentOutline,
  DownloadOutline,
  FolderOutline,
  RefreshOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import StorageMap from './StorageMap.vue'
import FirmwareStatus from './FirmwareStatus.vue'
import { useConsole } from '../console'

interface SdEntry {
  name: string
  is_dir: boolean
  size: number
  path: string
}

const { state, running, notify } = useConsole()
const sdPath = ref('/')
const sdFs = ref('')
const sdEntries = ref<SdEntry[]>([])
const sdError = ref('')
const sdLoading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const mkdirVisible = ref(false)
const mkdirName = ref('')
const renameVisible = ref(false)
const renameTarget = ref<SdEntry | null>(null)
const renameName = ref('')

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

async function deleteSdEntry(entry: SdEntry) {
  try {
    const endpoint = entry.is_dir
      ? `/api/sd/dir?path=${encodeURIComponent(entry.path)}&recursive=1`
      : `/api/sd/file?path=${encodeURIComponent(entry.path)}`
    const response = await fetch(endpoint, { method: 'DELETE' })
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

function openMkdirModal() {
  mkdirName.value = ''
  mkdirVisible.value = true
}

async function submitMkdir() {
  const name = mkdirName.value.trim()
  if (!name) return
  const targetPath = sdPath.value === '/' ? `/${name}` : `${sdPath.value}/${name}`
  try {
    const response = await fetch(`/api/sd/dir?path=${encodeURIComponent(targetPath)}`, { method: 'POST' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || response.statusText)
    if (Array.isArray(data.entries)) {
      sdEntries.value = data.entries
    } else {
      await refreshSdFiles()
    }
    mkdirVisible.value = false
    notify(`已创建文件夹 ${name}`, 'info')
  } catch (e) {
    notify(e instanceof Error ? e.message : String(e), 'error')
  }
}

function openRenameModal(entry: SdEntry) {
  renameTarget.value = entry
  renameName.value = entry.name
  renameVisible.value = true
}

async function submitRename() {
  const target = renameTarget.value
  const name = renameName.value.trim()
  if (!target || !name) return
  try {
    const response = await fetch('/api/sd/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: target.path, name }),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || response.statusText)
    if (Array.isArray(data.entries)) {
      sdEntries.value = data.entries
    } else {
      await refreshSdFiles()
    }
    renameVisible.value = false
    notify(`已重命名为 ${name}`, 'info')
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
  refreshSdFiles()
})
</script>

<template>
  <n-tabs type="line" size="small" animated>
    <n-tab-pane name="map" tab="存储拓扑"><StorageMap /></n-tab-pane>
    <n-tab-pane name="info" tab="固件与状态">
      <FirmwareStatus />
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
            <n-button size="small" secondary :disabled="running" @click="openMkdirModal">
              <template #icon><n-icon :component="AddOutline" /></template>
              新建文件夹
            </n-button>
            <n-button size="small" type="primary" secondary :disabled="running" @click="fileInput?.click()">
              <template #icon><n-icon :component="CloudUploadOutline" /></template>
              上传
            </n-button>
            <input ref="fileInput" type="file" hidden @change="handleUpload" />
          </div>
        </div>

        <n-alert v-if="running" type="info" style="margin-bottom: 8px">
          模拟器运行中，请先暂停后再修改 SD 卡文件或文件夹
        </n-alert>
        <n-alert v-if="sdError" type="warning" style="margin-top: 8px">{{ sdError }}</n-alert>
        <n-empty v-else-if="!sdEntries.length && !sdLoading" description="此目录为空" style="margin: 24px 0" />
        <div v-else class="sd-table-wrap">
          <n-table size="small" :bordered="true" :single-line="false">
            <thead>
              <tr>
                <th>名称</th>
                <th style="width: 96px; text-align: right">大小</th>
                <th style="width: 128px; text-align: right">操作</th>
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
                  <div class="sd-row-ops">
                    <n-button v-if="!entry.is_dir" size="tiny" quaternary title="下载" @click="downloadSdFile(entry)">
                      <template #icon><n-icon :component="DownloadOutline" /></template>
                    </n-button>
                    <n-button size="tiny" quaternary title="重命名" :disabled="running" @click="openRenameModal(entry)">
                      <template #icon><n-icon :component="CreateOutline" /></template>
                    </n-button>
                    <n-popconfirm positive-text="删除" negative-text="取消" @positive-click="deleteSdEntry(entry)">
                      <template #trigger>
                        <n-button size="tiny" quaternary type="error" title="删除" :disabled="running">
                          <template #icon><n-icon :component="TrashOutline" /></template>
                        </n-button>
                      </template>
                      {{ entry.is_dir ? `确认删除文件夹 ${entry.name} 及其中的所有内容？` : `确认删除 ${entry.name}？` }}
                    </n-popconfirm>
                  </div>
                </td>
              </tr>
            </tbody>
          </n-table>
        </div>

        <n-modal v-model:show="mkdirVisible" preset="dialog" title="新建文件夹" positive-text="创建" negative-text="取消" @positive-click="submitMkdir">
          <n-input v-model:value="mkdirName" placeholder="请输入文件夹名（ASCII 8.3 短名）" autofocus @keyup.enter="submitMkdir" />
        </n-modal>

        <n-modal v-model:show="renameVisible" preset="dialog" title="重命名" positive-text="确定" negative-text="取消" @positive-click="submitRename">
          <n-input v-model:value="renameName" placeholder="请输入新名称（ASCII 8.3 短名）" autofocus @keyup.enter="submitRename" />
        </n-modal>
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
  max-height: calc(100vh - 280px);
  min-height: 300px;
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
