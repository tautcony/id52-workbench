<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NButtonGroup, NCard, NIcon, NSwitch, NTag } from 'naive-ui'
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
    <div class="run-bar">
      <div class="run-group">
        <n-button size="small" :type="running ? 'warning' : 'primary'" :disabled="!state" @click="toggleRun">
          <template #icon>
            <n-icon>
              <Pause v-if="running" />
              <Play v-else />
            </n-icon>
          </template>
          {{ running ? '暂停' : '连续运行' }}
        </n-button>

        <n-button-group size="small">
          <n-button secondary :disabled="busy || running || !state" @click="tick(1)">+1 ms</n-button>
          <n-button secondary :disabled="busy || running || !state" @click="tick(100)">+0.1 s</n-button>
          <n-button secondary :disabled="busy || running || !state" @click="tick(500)">+0.5 s</n-button>
        </n-button-group>

        <n-button size="small" :disabled="busy || !state" @click="doReset">
          <template #icon><n-icon><Refresh /></n-icon></template>
          复位
        </n-button>
      </div>

      <div class="run-divider" aria-hidden="true" />

      <div class="run-group">
        <label class="realtime-toggle" :title="realtime ? '每秒最多推进 1 秒仿真时间' : '按主机性能全速运行，音频静音'">
          <n-switch
            aria-label="实时限速"
            size="small"
            :value="realtime"
            :disabled="!state"
            @update:value="enabled => apply({ type: 'realtime', enabled })"
          />
          <span>{{ realtime ? '实时 · 1×' : '不限速' }}</span>
        </label>

        <n-tag v-if="!running && state?.queued_inputs" size="small" type="info" :bordered="false">
          已排队 {{ state.queued_inputs }}
        </n-tag>
      </div>

      <div class="run-divider" aria-hidden="true" />

      <div class="run-group">
        <n-button size="small" secondary :disabled="busy || !state" @click="downloadSnapshot">
          <template #icon><n-icon><DownloadOutline /></n-icon></template>
          保存快照
        </n-button>
        <n-button size="small" secondary :disabled="busy || !state" @click="triggerLoadSnapshot">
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

      <div class="shortcuts run-shortcuts">
        <span><kbd>Space</kbd>启停</span>
        <span><kbd>Shift+→</kbd>+1ms</span>
        <span><kbd>R</kbd>复位</span>
      </div>
    </div>
  </n-card>
</template>

<style scoped>
.run-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.run-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.run-divider {
  width: 1px;
  height: 20px;
  background: var(--line);
}
.realtime-toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}
.run-shortcuts {
  margin-left: auto;
}
@media (max-width: 1080px) {
  .run-shortcuts {
    display: none;
  }
}
@media (max-width: 720px) {
  .run-divider {
    display: none;
  }
}
</style>
