<script setup lang="ts">
import { ref } from 'vue'
import { NCard, NButton, NIcon, NSwitch } from 'naive-ui'
import { Pause, Play, Refresh, DownloadOutline, FolderOpenOutline } from '@vicons/ionicons5'
import { useConsole } from '../console'

const { state, running, realtime, apply, busy, tick, toggleRun, doReset, downloadSnapshot, uploadSnapshot } = useConsole()
const snapshotInputRef = ref<HTMLInputElement | null>(null)
function triggerLoadSnapshot() {
  snapshotInputRef.value?.click()
}

function onSnapshotFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) {
    void uploadSnapshot(file)
  }
}
</script>

<template>
  <n-card class="controls" size="small">
    <div class="control-heading">
      <h2>运行控制</h2>
      <div class="shortcuts">
        <span><kbd>Space</kbd>启停</span>
        <span><kbd>Shift + →</kbd>暂停时 +1 ms</span>
        <span><kbd>R</kbd>复位</span>
      </div>
    </div>
    <div class="actions">
      <n-button :type="running ? 'success' : 'primary'" @click="toggleRun">
        <template #icon>
          <n-icon>
            <Pause v-if="running" />
            <Play v-else />
          </n-icon>
        </template>
        {{ running ? '暂停' : '连续运行' }}
      </n-button>
      <n-button :disabled="busy || running" @click="tick(100)">+0.1 秒</n-button>
      <n-button :disabled="busy || running" @click="tick(500)">+0.5 秒</n-button>
      <n-button :disabled="busy" @click="doReset">
        <template #icon><n-icon><Refresh /></n-icon></template>
        复位
      </n-button>
    </div>
    <div class="snapshot-actions">
      <n-button :disabled="busy" @click="downloadSnapshot">
        <template #icon><n-icon><DownloadOutline /></n-icon></template>
        保存快照
      </n-button>
      <n-button :disabled="busy" @click="triggerLoadSnapshot">
        <template #icon><n-icon><FolderOpenOutline /></n-icon></template>
        恢复快照
      </n-button>
      <input
        ref="snapshotInputRef"
        type="file"
        accept=".id52snap,.zip"
        style="display: none"
        @change="onSnapshotFileChange"
      />
    </div>
    <div class="clock-control">
      <n-switch aria-label="实时限速" :value="realtime" :disabled="!state"
                @update:value="enabled => apply({ type: 'realtime', enabled })" />
      <strong>{{ realtime ? '实时限速 · 1×' : '不限速' }}</strong>
      <span v-if="!running && state?.queued_inputs">输入已排队，运行或手动推进后生效</span>
      <span v-else>{{ realtime ? '每秒最多推进 1 秒仿真时间' : '按主机性能运行，音频静音' }}</span>
    </div>
  </n-card>
</template>

<style scoped>
.clock-control { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding-top: 14px; margin-top: 14px; border-top: 1px solid var(--line) }
.clock-control span { color: var(--muted); font-size: 12px; margin-left: auto }
</style>
