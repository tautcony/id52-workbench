<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  darkTheme,
  useOsTheme,
  NButton,
  NCard,
  NSwitch,
  NConfigProvider,
  NGlobalStyle,
  NIcon,
  NSelect,
  NInputNumber,
  NTag,
  NText,
} from 'naive-ui'
import {
  RadioOutline,
  DesktopOutline,
  SpeedometerOutline,
  Pause,
  Play,
  Refresh,
  DownloadOutline,
  FolderOpenOutline,
  VolumeHighOutline,
} from '@vicons/ionicons5'
import { useEmulator } from './composables/useEmulator'

const osTheme = useOsTheme()
const canvasRef = ref<HTMLCanvasElement | null>(null)
const snapshotInputRef = ref<HTMLInputElement | null>(null)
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
  drawFps,
  autoRefresh,
  realtime,
  audioEnabled,
  speed,
  statusMeta,
  toggleRun,
  tick,
  keyBindings,
  sendEncoder,
  setPower,
  doReset,
  downloadSnapshot,
  uploadSnapshot,
} = useEmulator(canvasRef)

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

function onEncoderWheel(encoder: 'DIAL' | 'VOL', e: WheelEvent) {
  if (busy.value && !keyQueueActive.value) return
  const delta = e.deltaY < 0 ? 1 : -1
  void sendEncoder(encoder, delta)
}

const powerOptions = [
  { label: '锂电池', value: 'lithium' },
  { label: '干电池', value: 'dry' },
  { label: '外部供电', value: 'external' },
]
const powerRange = computed(() => state.value?.power_presets?.[state.value.power_source])

function changeVoltage(volts: number | null) {
  if (volts != null && state.value) setPower(state.value.power_source, volts)
}

const chunkOptions = [
  { label: '1 tick', value: 1 },
  { label: '2 tick', value: 2 },
  { label: '5 tick', value: 5 },
  { label: '10 tick', value: 10 },
]

const intervalOptions = [50, 100, 120, 250, 500, 1000].map(value => ({
  label: `${value} ms`, value,
}))
const screenBrightness = computed(() => {
  const dac = state.value?.backlight_dac
  return dac ? Math.sqrt(Math.min(1, dac / 0x0bff)) : 1
})

const checkRate = computed(() => Number((1000 / refreshInterval.value).toFixed(2)))
const audioRateLabel = computed(() => `${((state.value?.audio_rate ?? 16000) / 1000).toFixed(0)} kHz`)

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
  return `${ratio.toFixed(ratio >= 1 ? 2 : 3)}×`
})

const metrics = computed(() => {
  const s = state.value
  if (!s) return []
  const emuTxt = s.emulated_ms >= 1000 ? `${(s.emulated_ms / 1000).toFixed(3)} s` : `${s.emulated_ms} ms`
  const wallTxt = s.wall_ms ? `${(s.wall_ms / 1000).toFixed(2)} s` : '0.00 s'

  return [
    { key: '仿真时间', value: emuTxt },
    { key: '累计执行耗时', value: wallTxt },
    { key: '执行倍率', value: ratioText.value },
    { key: '本轮运行倍率', value: s.run_ratio == null ? '—' : s.run_ratio.toFixed(3) + '×' },
  ]
})

const details = computed(() => {
  const s = state.value
  if (!s) return []
  return [
    { key: '执行速度', value: speed.value > 0 ? `${fmt(Math.round(speed.value))} 步/秒` : '—' },
    { key: '指令步数', value: fmt(s.steps) },
    { key: 'PC', value: `0x${s.pc}` },
    { key: 'SP', value: `0x${s.sp}` },
    { key: 'tick 中断', value: `${fmt(s.tick_irq)} / ${fmt(s.ticks)}` },
    { key: '延迟 / 挂起 / 合并', value: `${fmt(s.tick_deferred)} / ${Number(s.tick_pending)} / ${fmt(s.tick_merged)}` },
    { key: '帧非零字节', value: `${fmt(s.fb_nonzero)} / ${fmt(s.fb_total)}` },
    { key: 'LCD 背光', value: s.backlight_on === false ? '关闭' : '开启' },
    { key: 'EEPROM 写入', value: `${fmt(s.eeprom_writes)} B` },
  ]
})
</script>

<template>
  <n-config-provider :theme="osTheme === 'dark' ? darkTheme : null">
    <n-global-style />
    <div class="shell" :class="{ dark: osTheme === 'dark' }">
      <header class="topbar">
        <h1 class="title">
          <n-icon :size="25"><RadioOutline /></n-icon>
          固件仿真控制台
        </h1>
        <n-tag :type="tagType" round :bordered="false" class="tabular">
          {{ badgeText }}
        </n-tag>
      </header>

      <div class="workspace">
        <!-- 左列：机身屏幕 + 物理按键 -->
        <n-card class="device" size="small">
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

          <div class="row c3 mb-10">
            <n-button secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('K0_1')">SQL / MONI</n-button>
            <n-button type="warning" secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('PTT')">PTT</n-button>
            <n-button type="error" secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('POWER')">电源 POWER</n-button>
          </div>

          <div class="bezel" :class="{ 'backlight-off': state?.backlight_on === false }">
            <canvas ref="canvasRef" class="screen" width="320" height="280"
                    :style="{ filter: `brightness(${screenBrightness})` }" />
            <div v-if="state && state.ticks > 0 && state.status === 'waiting' && state.panel_powered === false"
                 class="power-off-hint">
              已关机 · 请长按「电源 POWER」开机
            </div>
            <span v-if="state && state.ticks > 0 && state.backlight_on === false" class="backlight-badge">
              背光关闭
            </span>
            <button v-if="state && !state.ticks && !state.fb_nonzero && !running && statusMeta.kind === 'idle'"
                    class="start" @click="toggleRun">
              <n-icon :size="18"><Play /></n-icon>启动仿真
            </button>
          </div>

          <fieldset class="keypad" aria-label="正面按键" :disabled="busy && !keyQueueActive">
            <div class="bank">
              <button v-bind="keyBindings('K1_4')">MENU<small><svg width="16" height="10" viewBox="0 0 16 10" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="12" cy="5" r="3"/><path d="M9 5H2v3m3-3v2"/></svg></small></button>
              <button v-bind="keyBindings('K1_1')">MODE<small>SCAN</small></button>
              <button v-bind="keyBindings('K4_4')">MAIN<small>DUAL</small></button>
            </div>
            <div class="rocker">
              <svg class="rim" viewBox="0 0 100 100" aria-hidden="true">
                <defs>
                  <clipPath id="key-top" clipPathUnits="objectBoundingBox">
                    <path d="M.13 .03 H.86 C.98 .03 1 .21 .94 .39 Q.87 .62 .84 .82 Q.82 .97 .7 .97 H.14 Q.03 .97 .03 .76 L.02 .25 Q.02 .03 .13 .03Z"/>
                  </clipPath>
                  <clipPath id="key-mid" clipPathUnits="objectBoundingBox">
                    <path d="M.16 .03 H.69 Q.8 .03 .81 .24 Q.83 .5 .87 .72 Q.9 .97 .77 .97 H.17 Q.06 .97 .06 .74 L.04 .26 Q.03 .03 .16 .03Z"/>
                  </clipPath>
                  <clipPath id="key-bottom" clipPathUnits="objectBoundingBox">
                    <path d="M.25 .03 H.87 C.99 .03 1 .28 .94 .45 Q.79 .97 .62 .97 H.38 Q.23 .97 .2 .71 L.15 .34 Q.11 .03 .25 .03Z"/>
                  </clipPath>
                  <path id="dial-face" d="M36 6 H64 C84 6 97 29 97 50 S84 94 64 94 H36 C16 94 3 71 3 50 S16 6 36 6Z" />
                  <clipPath id="dial-clip" clipPathUnits="objectBoundingBox">
                    <use href="#dial-face" transform="scale(.01)" />
                  </clipPath>
                </defs>
                <use href="#dial-face" fill="none" stroke="var(--key-edge)" stroke-width="1.6" />
              </svg>
              <div class="dpad">
                <button class="up" title="上" v-bind="keyBindings('K2_4')">RX→CS</button>
                <button class="left" title="左 · 返回上一级" v-bind="keyBindings('K1_2')">CD</button>
                <button class="enter" aria-label="ENT 确认" title="ENT · 确认" v-bind="keyBindings('K2_2')"></button>
                <button class="right" title="右 · 进入下一级" v-bind="keyBindings('K3_2')">LO</button>
                <button class="down" title="下" v-bind="keyBindings('K2_1')">DR</button>
              </div>
            </div>
            <div class="bank">
              <button title="返回" v-bind="keyBindings('K3_4')">VFO/MHz<small>CLR CALL</small></button>
              <button v-bind="keyBindings('K3_1')">MR<small>MW</small></button>
              <button v-bind="keyBindings('K4_1')">QUICK<small>SPCH</small></button>
            </div>
          </fieldset>

          <n-text depth="3" class="hint">
            <span v-if="!queuedKeyCount"><kbd>M</kbd>菜单　<kbd>D</kbd>主频段 / 双守候　<kbd>Q</kbd>快捷</span>
            <span v-else>排队中：{{ queuedKeyCount }} 项</span>
          </n-text>
        </n-card>

        <!-- 右列：运行控制 + 仿真状态与时间比值 -->
        <section class="dashboard">
          <n-card class="controls" size="small">
            <div class="control-heading">
              <h2>运行控制</h2>
              <div class="shortcuts">
                <span><kbd>Space</kbd>启停</span>
                <span><kbd>→</kbd>暂停时单步</span>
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
              <n-button :disabled="busy" @click="tick(60)">+60 tick</n-button>
              <n-button :disabled="busy" @click="tick(600)">+600 tick</n-button>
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
            <div class="settings">
              <div class="setting">
                <div class="setting-head">
                  <n-icon :size="17"><SpeedometerOutline /></n-icon>
                  实时限速（1×）
                  <n-switch v-model:value="realtime" size="small" aria-label="实时限速" />
                </div>
                <label>每轮步长
                  <n-select v-model:value="chunkTicks" :options="chunkOptions" size="small" />
                </label>
              </div>
              <div class="setting">
                <div class="setting-head">
                  <n-icon :size="17"><DesktopOutline /></n-icon>
                  自动刷新
                  <n-switch v-model:value="autoRefresh" size="small" aria-label="自动刷新" />
                </div>
                <label>检查间隔
                  <n-select v-model:value="refreshInterval" :options="intervalOptions" :disabled="!autoRefresh" size="small" />
                </label>
              </div>
            </div>
            <div v-if="state && powerRange" class="supply">
              <label>电源类型
                <n-select size="small" :value="state.power_source" :options="powerOptions"
                          @update:value="source => setPower(source)" />
              </label>
              <label>电压
                <n-input-number size="small" :value="state.power_mv / 1000"
                                :min="powerRange[1] / 1000" :max="powerRange[2] / 1000"
                                :step="0.1" :precision="1" :update-value-on-input="false"
                                @update:value="changeVoltage">
                  <template #suffix>V</template>
                </n-input-number>
              </label>
            </div>
            <div class="audio-line">
              <n-icon :size="17"><VolumeHighOutline /></n-icon>
              <span>声音输出</span>
              <span class="audio-help">{{ audioRateLabel }} · 提示音/语音 · 快进静音</span>
              <n-switch v-model:value="audioEnabled" size="small" aria-label="声音输出" />
            </div>
            <div class="frame-stats tabular">
              <span>检查频率 <b>{{ autoRefresh ? checkRate : '—' }}</b> Hz</span>
              <span>实际绘制 <b>{{ drawFps == null ? '—' : drawFps.toFixed(1) }}</b> FPS</span>
              <span class="frame-help">画面稳定后更新，静止时为 0 FPS</span>
            </div>
          </n-card>

          <n-card class="telemetry" size="small">
            <div class="control-heading">
              <h2>仿真状态</h2>
              <span class="legend">执行倍率不含等待时间</span>
            </div>
            <template v-if="state">
              <dl class="metrics tabular">
                <div v-for="item in metrics" :key="item.key">
                  <dt>{{ item.key }}</dt>
                  <dd>{{ item.value }}</dd>
                </div>
              </dl>
              <dl class="details">
                <div v-for="item in details" :key="item.key">
                  <dt>{{ item.key }}</dt>
                  <dd class="mono-val">{{ item.value }}</dd>
                </div>
              </dl>
            </template>
            <n-text v-else depth="3">连接中…</n-text>
            <div v-if="note" class="note">
              <n-text :type="noteType === 'error' ? 'error' : 'info'">{{ note }}</n-text>
            </div>
          </n-card>
        </section>
      </div>
    </div>
  </n-config-provider>
</template>

<style scoped>
.shell {
  max-width: 1020px;
  margin: 0 auto;
  padding: 16px 20px;
  --line: color-mix(in srgb, currentColor 12%, transparent);
  --muted: color-mix(in srgb, currentColor 74%, transparent);
  --accent: #007659;
}
.dark { --accent: #65dfbd }
.shell :deep(.n-card) {
  border-radius: 12px;
  box-shadow: 0 3px 14px #00000008;
}
.device { align-self: start }
.dashboard {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: auto 1fr;
  gap: 16px;
}
.telemetry { container-type: inline-size }
.legend, dt { font-size: 12px; color: var(--muted) }
.metrics, .details { display: grid; margin: 0 }
.metrics {
  margin: 15px 0 10px;
  padding: 13px 0;
  background: color-mix(in srgb, currentColor 4%, transparent);
  border-radius: 8px;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.metrics div { padding-inline: 14px }
.metrics div + div { border-left: 1px solid var(--line) }
dd { margin: 0; overflow-wrap: anywhere }
.metrics dd { margin-top: 4px; font-size: 17px; font-weight: 600 }
.metrics div:nth-child(n+3) dd { color: var(--accent) }
.details { grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 26px }
.details div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 2px 6px;
  padding: 7px 0;
}
.details div:nth-child(n+3) { border-top: 1px solid var(--line) }
@container (401px <= width <= 540px) {
  .details div { flex-direction: column; align-items: start }
}
@container (max-width: 540px) {
  .metrics { grid-template-columns: repeat(2, 1fr); row-gap: 14px }
  .metrics div:nth-child(3) { border: 0 }
}
@container (max-width: 400px) {
  .details { grid-template-columns: 1fr }
  .details div:nth-child(2) { border-top: 1px solid var(--line) }
}
.start {
  position: absolute;
  inset: 0;
  margin: auto;
  width: fit-content;
  height: fit-content;
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid #ffffff38;
  color: #e6edf2;
  background: #161b20;
  padding: 10px 18px;
  border-radius: 24px;
  cursor: pointer;
}
.start:hover { border-color: #65dfbd }
.title {
  display: flex;
  align-items: center;
  gap: 10px;
}
.title .n-icon { color: var(--accent) }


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
  grid-template-columns: 358px minmax(0, 1fr);
  gap: 16px;
}
@media (max-width: 820px) {
  .shell { padding: 10px; max-width: 580px }
  .device { max-width: 358px; justify-self: center }
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
}

.bezel {
  position: relative;
  background: #000;
  border-radius: 6px;
  padding: 2px;
  transition: opacity .2s;
}
.bezel.backlight-off .screen {
  opacity: .35;
}
.backlight-badge {
  position: absolute;
  right: 8px;
  bottom: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: #cbd5e1;
  background: rgba(15, 23, 42, .82);
  border: 1px solid rgba(148, 163, 184, .28);
  pointer-events: none;
}
.power-off-hint {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  font-size: 13px;
  font-weight: 600;
  color: rgba(226, 232, 240, .82);
  pointer-events: none;
}
.screen {
  width: 100%;
  aspect-ratio: 320 / 280;
  display: block;
  background: #000;
  border-radius: 1px;
  image-rendering: pixelated;
}

.keypad {
  display: grid;
  grid-template-columns: 1fr 42% 1fr;
  align-items: center;
  gap: 1%;
  max-width: 340px;
  min-width: 0;
  margin: 12px 7px 0;
  padding: 0;
  border: 0;
}
.bank {
  display: grid;
  gap: 13px;
}
.keypad {
  --key-face: color-mix(in srgb, currentColor 10%, var(--n-color));
  --key-edge: color-mix(in srgb, currentColor 26%, transparent);
  --key-hover: color-mix(in srgb, var(--accent) 14%, var(--key-face));
  --key-active: color-mix(in srgb, var(--accent) 32%, var(--key-face));
}
.keypad button {
  color: inherit;
  background: transparent;
  border: 0;
  font: 600 12px/1.1 sans-serif;
  padding: 0;
  cursor: pointer;
}
.bank button {
  position: relative;
  isolation: isolate;
  height: 42px;
}
.bank button::before {
  content: "";
  position: absolute;
  inset: 0;
  z-index: -1;
  clip-path: var(--shape);
  background: var(--key-face);
}
.bank button:first-child { --shape: url(#key-top); padding-right: 6% }
.bank button:nth-child(2) { --shape: url(#key-mid); padding-right: 15% }
.bank button:last-child { --shape: url(#key-bottom); padding-right: 2% }
.bank:last-child button::before { transform: scaleX(-1) }
.bank:last-child button { padding-right: 0 }
.bank:last-child button:first-child { padding-left: 6% }
.bank:last-child button:nth-child(2) { padding-left: 15% }
.bank:last-child button:last-child { padding-left: 2% }
.bank small {
  display: block;
  margin-top: 2px;
  color: var(--muted);
  font-size: 11px;
}
.rocker {
  position: relative;
  transform: translateY(-12%);
  aspect-ratio: 1;
}
.rim, .dpad {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.rim { pointer-events: none }
.dpad {
  clip-path: url(#dial-clip);
  background: var(--key-face);
}
.dpad button {
  position: absolute;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 0;
  background: transparent;
  font-size: clamp(10px, 2.8vw, 12px);
}
.dpad .up {
  font-size: clamp(9px, 2.5vw, 10px);
}
.dpad .up, .dpad .down {
  width: 100%;
  height: 50%;
}
.dpad .left, .dpad .right {
  width: 50%;
  height: 100%;
}
.dpad .up {
  top: 0;
  padding-bottom: 14%;
  clip-path: polygon(1% 0, 99% 0, 50% 98%);
}
.dpad .down {
  bottom: 0;
  padding-top: 14%;
  clip-path: polygon(1% 100%, 99% 100%, 50% 2%);
}
.dpad .left {
  left: 0;
  padding-right: 16%;
  clip-path: polygon(0 1%, 0 99%, 98% 50%);
}
.dpad .right {
  right: 0;
  padding-left: 16%;
  clip-path: polygon(100% 1%, 100% 99%, 2% 50%);
}
.dpad .enter {
  inset: 31% 27%;
  z-index: 1;
  border-radius: 32% / 50%;
  background: var(--key-face);
  outline: 1px solid var(--key-edge);
}
.dpad .enter::before {
  content: "";
  position: absolute;
  /* Outer ring 46 × 38, inner key 34 × 26 in the 100-unit dial. */
  inset: 15.79% 13.04%;
  border-radius: 29% / 50%;
  background: #86a8e0;
  border: 1px solid #597fb6;
}
.bank button:where(:enabled:hover)::before,
.dpad button:where(:enabled:hover) { background: var(--key-hover) }
.bank button[data-pressed="true"]::before,
.dpad button[data-pressed="true"] { background: var(--key-active) }
.dpad .enter:where(:enabled:hover)::before { background: #9ebff5 }
.dpad .enter[data-pressed="true"]::before { background: #567cad }
.keypad button:focus-visible { outline: 2px solid var(--accent) }
.dpad button:focus-visible { background: var(--key-active) }
[data-radio-key] {
  touch-action: none;
  user-select: none;
  -webkit-touch-callout: none;
}
.n-button[data-pressed="true"] { box-shadow: inset 0 0 0 2px #42cfa4 }
.keypad button:disabled { opacity: .5; cursor: default }
.row {
  display: grid;
  gap: 8px;
}
.row.c3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.row.c2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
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
  background: color-mix(in srgb, currentColor 5%, transparent);
  border: 1px solid color-mix(in srgb, currentColor 12%, transparent);
}
.encoder-label {
  flex: 1;
  font-size: 12px;
  font-weight: 600;
}

.hint {
  display: block;
  text-align: center;
  font-size: 11.5px;
  margin-top: 8px;
}

.controls { container-type: inline-size }
@media (max-width: 460px) {
  .bank button { font-size: 10px }
  .bank small { font-size: 9px }
  .title { font-size: 16px }
}
.control-heading, .shortcuts, .shortcuts span, .setting-head, .setting label, .frame-stats {
  display: flex;
  align-items: center;
}
.control-heading, .frame-stats {
  flex-wrap: wrap;
  gap: 8px 18px;
}
.control-heading {
  justify-content: space-between;
}
.control-heading h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
.shortcuts {
  gap: 14px;
  font-size: 12px;
  color: var(--muted);
}
kbd {
  margin-right: 5px;
  padding: 0 5px;
  font: 12px/18px ui-monospace, monospace;
  border: 1px solid var(--line);
  border-bottom-width: 2px;
  border-radius: 4px;
}
.actions, .snapshot-actions, .settings {
  display: grid;
}
.actions {
  grid-template-columns: 1.5fr 1fr 1fr 1fr;
  gap: 8px;
  margin: 16px 0 8px;
}
.snapshot-actions {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin: 0 0 20px;
}
.actions :deep(.n-button),
.snapshot-actions :deep(.n-button) {
  height: 38px;
  border-radius: 6px;
}
.supply {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
  gap: 12px 20px;
  padding: 14px 0;
  border-bottom: 1px solid var(--line);
}
.supply label {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: 10px;
  font-size: 13px;
}
.settings {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  border-block: 1px solid var(--line);
  padding: 16px 0;
}
.setting:first-child {
  padding-right: 20px;
  border-right: 1px solid var(--line);
}
.setting:last-child { padding-left: 20px }
.setting-head {
  gap: 8px;
  font-weight: 500;
}
.setting-head .n-switch { margin-left: auto }
.setting label {
  justify-content: space-between;
  margin-top: 12px;
  font-size: 13px;
  color: var(--muted);
}
.setting .n-select { width: 55% }
.audio-line {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 12px;
  font-weight: 500;
}
.audio-help {
  font-size: 12px;
  font-weight: 400;
  color: var(--muted);
}
.audio-line .n-switch { margin-left: auto }
.frame-stats {
  padding-top: 14px;
  font-size: 12px;
  color: var(--muted);
}
.frame-stats b {
  margin-left: 4px;
  font-size: 16px;
  font-weight: 600;
  color: var(--n-text-color);
}
.frame-help { margin-left: auto }
@container (max-width: 450px) {
  .actions { grid-template-columns: repeat(2, minmax(0, 1fr)) }
  .settings { grid-template-columns: 1fr; gap: 18px }
  .setting:first-child, .setting:last-child { padding: 0; border: none }
  .setting label { margin-top: 8px }
  .frame-help { width: 100% }
}

.tabular,
.mono-val {
  font-variant-numeric: tabular-nums;
}
.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  text-align: right;
}

.note {
  font-size: 12px;
  margin-top: 8px;
}
</style>
