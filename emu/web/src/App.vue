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
  Pause,
  Play,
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
  keyBindings,
  sendEncoder,
  doReset,
} = useEmulator(canvasRef)

function onEncoderWheel(encoder: 'DIAL' | 'VOL', e: WheelEvent) {
  if (busy.value && !keyQueueActive.value) return
  const delta = e.deltaY < 0 ? 1 : -1
  void sendEncoder(encoder, delta)
}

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
            <div class="encoder-box" title="音量旋钮（支持滚轮）" @wheel.prevent="onEncoderWheel('VOL', $event)">
              <span class="encoder-label">VOL</span>
              <n-button size="small" secondary :disabled="busy && !keyQueueActive" @click="sendEncoder('VOL', -1)">−</n-button>
              <n-button size="small" secondary :disabled="busy && !keyQueueActive" @click="sendEncoder('VOL', 1)">+</n-button>
            </div>
            <div class="encoder-box" title="主调谐旋钮（支持滚轮）" @wheel.prevent="onEncoderWheel('DIAL', $event)">
              <span class="encoder-label">DIAL</span>
              <n-button size="small" secondary :disabled="busy && !keyQueueActive" @click="sendEncoder('DIAL', -1)">−</n-button>
              <n-button size="small" secondary :disabled="busy && !keyQueueActive" @click="sendEncoder('DIAL', 1)">+</n-button>
            </div>
          </div>

          <div class="row c2 mb-10">
            <n-button secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('K0_1')">侧键 SQL / MONI</n-button>
            <n-button type="error" secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('K0_8')">侧键 PTT</n-button>
          </div>

          <div class="bezel">
            <canvas ref="canvasRef" class="screen" width="320" height="280" />
          </div>

          <fieldset class="keypad" aria-label="正面按键" :disabled="busy && !keyQueueActive">
            <div class="bank">
              <button v-bind="keyBindings('K1_4')">MENU<small><svg width="16" height="10" viewBox="0 0 16 10" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="12" cy="5" r="3"/><path d="M9 5H2v3m3-3v2"/></svg></small></button>
              <button v-bind="keyBindings('K1_1')">MODE<small>SCAN</small></button>
              <button v-bind="keyBindings('K4_4')">MAIN<small>DUAL</small></button>
            </div>
            <div class="dpad">
              <button class="up" title="上" v-bind="keyBindings('K2_4')">RX→CS</button>
              <button class="left" title="左 · 返回上一级" v-bind="keyBindings('K1_2')">CD</button>
              <button class="enter" title="确认" v-bind="keyBindings('K2_2')">ENT</button>
              <button class="right" title="右 · 进入下一级" v-bind="keyBindings('K3_2')">LO</button>
              <button class="down" title="下" v-bind="keyBindings('K2_1')">DR</button>
            </div>
            <div class="bank">
              <button title="返回" v-bind="keyBindings('K3_4')">VFO/MHz<small>CLR CALL</small></button>
              <button v-bind="keyBindings('K3_1')">MR<small>MW</small></button>
              <button v-bind="keyBindings('K4_1')">QUICK<small>SPCH</small></button>
            </div>
          </fieldset>

          <n-text depth="3" class="hint">
            <span v-if="!queuedKeyCount">按住可长按 · M 菜单 · D 主频段 / 双守候 · Q 快捷</span>
            <span v-else>排队中：{{ queuedKeyCount }} 项</span>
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
            <n-text depth="3" style="font-size: 12px">Space 启停 · 暂停时 → 单步 · R 复位</n-text>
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

.keypad {
  display: grid;
  grid-template-columns: 1fr 45% 1fr;
  align-items: center;
  gap: 2%;
  max-width: 340px;
  min-width: 0;
  margin: 12px auto 0;
  padding: 0;
  border: 0;
}
.bank {
  display: grid;
  gap: 6px;
}
.keypad button {
  background: linear-gradient(#41444b, #2c2f35);
  border: 1px solid #565962;
  border-radius: 12px;
  color: #fafafa;
  font: 600 12px/1.1 sans-serif;
  padding: 0;
  cursor: pointer;
}
.bank button {
  height: 42px;
  box-shadow: 0 2px 2px #0008;
}
.bank small {
  display: block;
  margin-top: 2px;
  color: #c3cad5;
  font-size: 10px;
}
.dpad {
  display: grid;
  grid-template-columns: 34% 32% 34%;
  grid-template-rows: 33% 34% 33%;
  grid-template-areas: ". up ." "left enter right" ". down .";
  aspect-ratio: 1;
  overflow: hidden;
  border-radius: 50%;
  background: #17181c;
  box-shadow: 0 0 0 2px #565962;
}
.dpad button {
  border: none;
  border-radius: 0;
}
.dpad .up, .dpad .down {
  grid-column: 1 / -1;
  margin: 1px 0;
}
.up { grid-row: 1 }
.down { grid-row: 3 }
.left { grid-area: left }
.right { grid-area: right }
.dpad .enter {
  grid-area: enter;
  margin: 1px;
  border-radius: 32%;
  background: #245378;
}
.keypad button:enabled:hover { filter: brightness(1.3) }
.keypad button:focus-visible { background: #326d98 }
[data-radio-key] {
  touch-action: none;
  user-select: none;
  -webkit-touch-callout: none;
}
.keypad button[data-pressed="true"] { background: #18674f }
[data-pressed="true"] { box-shadow: inset 0 0 0 2px #42cfa4 }
.keypad button:disabled { opacity: .5; cursor: default }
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
.row.align {
  align-items: center;
}
.mb-10 {
  margin-bottom: 10px;
}

.encoder-box {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(255, 255, 255, 0.09);
}
.encoder-label {
  flex: 1;
  font-size: 12px;
  font-weight: 600;
  color: #c3cad5;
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
