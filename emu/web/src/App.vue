<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  darkTheme,
  NButton,
  NCard,
  NCheckbox,
  NConfigProvider,
  NDescriptions,
  NDescriptionsItem,
  NGlobalStyle,
  NIcon,
  NInputNumber,
  NSelect,
  NSpace,
  NTag,
  NText,
} from 'naive-ui'
import {
  CaretBack,
  CaretDown,
  CaretForward,
  CaretUp,
  Pause,
  Play,
  RadioButtonOn,
  Refresh,
} from '@vicons/ionicons5'
import { useEmulator } from './composables/useEmulator'

const canvasRef = ref<HTMLCanvasElement | null>(null)
const {
  state,
  running,
  busy,
  keyQueueActive,
  queuedKeyCount,
  note,
  noteType,
  chunkTicks,
  refreshInterval,
  autoRefresh,
  realtime,
  rawSteps,
  speed,
  statusMeta,
  toggleRun,
  tick,
  rawStep,
  sendKey,
  doReset,
} = useEmulator(canvasRef)

const chunkOptions = [
  { label: '1 tick', value: 1 },
  { label: '2 tick', value: 2 },
  { label: '5 tick', value: 5 },
  { label: '10 tick', value: 10 },
]

const intervalOptions = [
  { label: '~8 fps', value: 120 },
  { label: '4 fps', value: 250 },
  { label: '2 fps', value: 500 },
  { label: '1 fps', value: 1000 },
]

const fmt = (n: number | undefined) => (n ?? 0).toLocaleString('en-US')

const tagType = computed<'success' | 'warning' | 'error' | 'default'>(() => {
  if (statusMeta.value.kind === 'run') return 'success'
  if (statusMeta.value.kind === 'idle') return 'warning'
  if (statusMeta.value.kind === 'bad') return 'error'
  return 'default'
})

const badgeText = computed(() => {
  if (!state.value) return statusMeta.value.label
  return `${statusMeta.value.label} · ${fmt(state.value.ticks)} ms`
})

const ratioText = computed(() => {
  const s = state.value
  if (!s || !s.wall_ms || s.wall_ms <= 0 || s.emulated_ms <= 0) return '—'
  const ratio = s.emulated_ms / s.wall_ms
  if (ratio >= 1) return `${ratio.toFixed(2)}×`
  return `${ratio.toFixed(3)}× (1:${(1 / ratio).toFixed(1)})`
})

const statItems = computed(() => {
  const s = state.value
  if (!s) return []
  const emuTxt = s.emulated_ms >= 1000 ? `${(s.emulated_ms / 1000).toFixed(3)} s` : `${s.emulated_ms} ms`
  const wallTxt = s.wall_ms ? `${(s.wall_ms / 1000).toFixed(2)} s` : '0.00 s'
  const speedTxt = speed.value > 0 ? `${fmt(Math.round(speed.value))} 步/秒` : '—'

  return [
    { key: '虚拟机时间', value: emuTxt, highlight: false },
    { key: '累计执行耗时', value: wallTxt, highlight: false },
    { key: '执行倍率（不含等待）', value: ratioText.value, highlight: true },
    { key: '本轮运行倍率', value: s.run_ratio == null ? '—' : s.run_ratio.toFixed(3) + '×', highlight: true },
    { key: '执行速度', value: speedTxt, highlight: false },
    { key: 'PC', value: `0x${s.pc}`, highlight: false },
    { key: 'SP', value: `0x${s.sp}`, highlight: false },
    { key: '指令步数', value: fmt(s.steps), highlight: false },
    { key: 'tick 中断', value: `${fmt(s.tick_irq)} / ${fmt(s.ticks)}`, highlight: false },
    { key: '延迟 / 挂起 / 合并', value: `${fmt(s.tick_deferred)} / ${Number(s.tick_pending)} / ${fmt(s.tick_merged)}`, highlight: false },
    { key: '帧非零字节', value: `${fmt(s.fb_nonzero)} / ${fmt(s.fb_total)}`, highlight: false },
    { key: 'EEPROM 写入', value: `${fmt(s.eeprom_writes)} B`, highlight: false },
  ]
})
</script>

<template>
  <n-config-provider :theme="darkTheme">
    <n-global-style />
    <div class="shell">
      <header class="topbar">
        <h1 class="title">ICOM ID-52 固件 UI 实时仿真控制台</h1>
        <n-tag :type="tagType" round :bordered="true" class="tabular">
          {{ badgeText }}
        </n-tag>
      </header>

      <div class="workspace">
        <!-- 左列：机身屏幕 + 物理按键 -->
        <n-card size="small">
          <div class="row c2 mb-10">
            <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K0_1')">侧键 SQL / MONI</n-button>
            <n-button type="error" secondary :disabled="busy && !keyQueueActive" @click="sendKey('K0_8')">侧键 PTT</n-button>
          </div>

          <div class="bezel">
            <canvas ref="canvasRef" class="screen" width="320" height="280" />
          </div>

          <div class="keypad-group">
            <div class="row c3">
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K1_4')">MENU</n-button>
              <n-button :disabled="busy && !keyQueueActive" @click="sendKey('K2_4')">
                <template #icon><n-icon><CaretUp /></n-icon></template>
                UP
              </n-button>
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K4_1')">QUICK</n-button>
            </div>
            <div class="row c3">
              <n-button :disabled="busy && !keyQueueActive" @click="sendKey('K1_2')">
                <template #icon><n-icon><CaretBack /></n-icon></template>
                LEFT
              </n-button>
              <n-button type="info" secondary :disabled="busy && !keyQueueActive" @click="sendKey('K2_2')">
                <template #icon><n-icon><RadioButtonOn /></n-icon></template>
                ENT
              </n-button>
              <n-button :disabled="busy && !keyQueueActive" @click="sendKey('K3_2')">
                <template #icon><n-icon><CaretForward /></n-icon></template>
                RIGHT
              </n-button>
            </div>
            <div class="row c3">
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K3_4')">BACK</n-button>
              <n-button :disabled="busy && !keyQueueActive" @click="sendKey('K2_1')">
                <template #icon><n-icon><CaretDown /></n-icon></template>
                DOWN
              </n-button>
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K4_4')">MAIN / DUAL</n-button>
            </div>
            <div class="row c2">
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K1_1')">DR (K1·1)</n-button>
              <n-button secondary :disabled="busy && !keyQueueActive" @click="sendKey('K3_1')">V/M (K3·1)</n-button>
            </div>
          </div>

          <n-text depth="3" class="hint">
            点击按键注入按下 45 ms、释放 120 ms；处理期间连按会排队。主屏未进入时请先点「+600 tick」。
            <span v-if="queuedKeyCount">排队中：{{ queuedKeyCount }} 键</span>
          </n-text>
        </n-card>

        <!-- 右列：运行控制 + 仿真状态与时间比值 -->
        <n-space vertical :size="14">
          <n-card size="small" title="运行控制">
            <template #header-extra>
              <n-checkbox v-model:checked="realtime">实时限速（1×）</n-checkbox>
            </template>
            <div class="row c4">
              <n-button :type="running ? 'success' : 'primary'" @click="toggleRun">
                <template #icon>
                  <n-icon>
                    <Pause v-if="running" />
                    <Play v-else />
                  </n-icon>
                </template>
                {{ running ? '暂停' : '连续运行' }}
              </n-button>
              <n-button :disabled="busy" @click="tick(600)">+600 tick</n-button>
              <n-button :disabled="busy" @click="tick(60)">+60 tick</n-button>
              <n-button :disabled="busy" @click="doReset">
                <template #icon><n-icon><Refresh /></n-icon></template>
                复位
              </n-button>
            </div>
            <div class="row c3 align" style="margin-top: 10px">
              <label class="ctrl-label">
                <n-text depth="3">每轮</n-text>
                <n-select v-model:value="chunkTicks" :options="chunkOptions" size="small" />
              </label>
              <label class="ctrl-label">
                <n-text depth="3">刷新</n-text>
                <n-select v-model:value="refreshInterval" :options="intervalOptions" size="small" />
              </label>
              <div class="switch-wrap">
                <n-checkbox v-model:checked="autoRefresh">自动刷屏</n-checkbox>
              </div>
            </div>
            <n-text depth="3" style="font-size: 12px">Space 启停 · → 单步 · R 复位</n-text>
          </n-card>

          <n-card size="small" title="仿真状态 & 时间比值">
            <n-descriptions v-if="statItems.length" bordered :column="2" label-placement="left" size="small">
              <n-descriptions-item v-for="item in statItems" :key="item.key" :label="item.key">
                <n-text :type="item.highlight ? 'info' : undefined" :strong="item.highlight" class="mono-val">
                  {{ item.value }}
                </n-text>
              </n-descriptions-item>
            </n-descriptions>
            <n-text v-else depth="3">连接中…</n-text>
            <div v-if="note" class="note">
              <n-text :type="noteType === 'error' ? 'error' : 'info'">{{ note }}</n-text>
            </div>
          </n-card>

          <n-card size="small" title="调试 · 单步裸跑（不注中断）">
            <div class="row c2">
              <n-input-number
                v-model:value="rawSteps"
                :min="1"
                :max="5000000"
                :show-button="false"
                placeholder="裸跑指令数"
              />
              <n-button :disabled="busy" @click="rawStep">执行指令</n-button>
            </div>
          </n-card>
        </n-space>
      </div>
    </div>
  </n-config-provider>
</template>

<style scoped>
.shell {
  max-width: 1020px;
  margin: 0 auto;
  padding: 20px;
}

.topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 16px;
}
.title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}

.workspace {
  display: grid;
  grid-template-columns: 360px 1fr;
  gap: 18px;
  align-items: start;
}
@media (max-width: 820px) {
  .workspace {
    grid-template-columns: 1fr;
  }
}

.bezel {
  background: #000;
  border-radius: 6px;
  padding: 4px;
}
.screen {
  width: 100%;
  aspect-ratio: 320 / 280;
  display: block;
  background: #000;
  border-radius: 4px;
  image-rendering: pixelated;
}

.keypad-group {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.row {
  display: grid;
  gap: 8px;
}
.row.c2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.row.c3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.row.c4 {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.keypad-group .row > :deep(.n-button) {
  width: 100%;
  min-width: 0;
}
.row.align {
  align-items: center;
}
.mb-10 {
  margin-bottom: 10px;
}

.hint {
  display: block;
  font-size: 11.5px;
  margin-top: 8px;
}

.ctrl-label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.ctrl-label > :first-child {
  white-space: nowrap;
}
.switch-wrap {
  display: flex;
  align-items: center;
  justify-content: flex-end;
}

.tabular,
.mono-val {
  font-variant-numeric: tabular-nums;
}
.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  white-space: nowrap;
}

.note {
  font-size: 12px;
  margin-top: 8px;
}
</style>
