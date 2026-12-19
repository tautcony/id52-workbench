<script setup lang="ts">
import { computed } from 'vue'
import { NCard, NButton, NIcon, NText } from 'naive-ui'
import { Play } from '@vicons/ionicons5'
import { useConsole } from '../console'

const { canvasRef, state, running, busy, keyQueueActive, queuedKeyCount, keyBindings, sendEncoder, statusMeta, toggleRun } = useConsole()
function onEncoderWheel(encoder: 'DIAL' | 'VOL', e: WheelEvent) {
  if (busy.value && !keyQueueActive.value) return
  const delta = e.deltaY < 0 ? 1 : -1
  void sendEncoder(encoder, delta)
}

const screenBrightness = computed(() => {
  const dac = state.value?.backlight_dac
  return dac ? Math.sqrt(Math.min(1, dac / 0x0bff)) : 1
})
</script>

<template>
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
      <n-button secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('SQL')">SQL</n-button>
      <n-button type="warning" secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('PTT')">PTT</n-button>
      <n-button type="error" secondary :disabled="busy && !keyQueueActive" v-bind="keyBindings('PWR')">电源 PWR</n-button>
    </div>

    <div class="bezel" :class="{ 'backlight-off': state?.backlight_on === false }">
      <div class="bezel-top" aria-label="TX / BUSY 状态指示灯">
        <span
          class="led-indicator"
          :class="{ 'is-tx-on': state?.tx_led_on, 'is-busy-on': !state?.tx_led_on && state?.busy_led_on }"
          :title="state?.tx_led_on ? 'TX / BUSY 指示灯：TX 发射中（红灯，TXLED 高电平）' : state?.busy_led_on ? 'TX / BUSY 指示灯：BUSY 接收中（绿灯，PF5 高电平）' : 'TX / BUSY 指示灯：灭'"
        >
          <i class="led-lamp" aria-hidden="true" />
          <span>TX / BUSY</span>
        </span>
        <span
          v-if="state && state.ticks > 0 && state.status === 'waiting' && state.panel_powered === false"
          class="power-off-hint"
        >
          已关机 · 请长按「电源 PWR」开机
        </span>
      </div>
      <div class="screen-wrap">
        <canvas
          ref="canvasRef" class="screen" width="320" height="280"
          :style="{ filter: `brightness(${screenBrightness})` }"
        />
        <span v-if="state && state.ticks > 0 && state.backlight_on === false" class="backlight-badge">
          背光关闭
        </span>
        <button
          v-if="state && !state.ticks && !state.fb_nonzero && !running && statusMeta.kind === 'idle'"
          class="start" @click="toggleRun"
        >
          <n-icon :size="18"><Play /></n-icon>启动仿真
        </button>
      </div>
    </div>

    <fieldset class="keypad" aria-label="正面按键" :disabled="busy && !keyQueueActive">
      <div class="bank">
        <button v-bind="keyBindings('MENU')">MENU<small><svg width="16" height="10" viewBox="0 0 16 10" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="12" cy="5" r="3" /><path d="M9 5H2v3m3-3v2" /></svg></small></button>
        <button v-bind="keyBindings('MODE')">MODE<small>SCAN</small></button>
        <button v-bind="keyBindings('MAIN')">MAIN<small>DUAL</small></button>
      </div>
      <div class="rocker">
        <svg class="rim" viewBox="0 0 100 100" aria-hidden="true">
          <defs>
            <clipPath id="key-top" clipPathUnits="objectBoundingBox">
              <path d="M.13 .03 H.86 C.98 .03 1 .21 .94 .39 Q.87 .62 .84 .82 Q.82 .97 .7 .97 H.14 Q.03 .97 .03 .76 L.02 .25 Q.02 .03 .13 .03Z" />
            </clipPath>
            <clipPath id="key-mid" clipPathUnits="objectBoundingBox">
              <path d="M.16 .03 H.69 Q.8 .03 .81 .24 Q.83 .5 .87 .72 Q.9 .97 .77 .97 H.17 Q.06 .97 .06 .74 L.04 .26 Q.03 .03 .16 .03Z" />
            </clipPath>
            <clipPath id="key-bottom" clipPathUnits="objectBoundingBox">
              <path d="M.25 .03 H.87 C.99 .03 1 .28 .94 .45 Q.79 .97 .62 .97 H.38 Q.23 .97 .2 .71 L.15 .34 Q.11 .03 .25 .03Z" />
            </clipPath>
            <path id="dial-face" d="M36 6 H64 C84 6 97 29 97 50 S84 94 64 94 H36 C16 94 3 71 3 50 S16 6 36 6Z" />
            <clipPath id="dial-clip" clipPathUnits="objectBoundingBox">
              <use href="#dial-face" transform="scale(.01)" />
            </clipPath>
          </defs>
          <use href="#dial-face" fill="none" stroke="var(--key-edge)" stroke-width="1.6" />
        </svg>
        <div class="dpad">
          <button class="up" title="上" v-bind="keyBindings('UP')">RX→CS</button>
          <button class="left" title="左 · 返回上一级" v-bind="keyBindings('LEFT')">CD</button>
          <button class="enter" aria-label="ENT 确认" title="ENT · 确认" v-bind="keyBindings('ENT')"></button>
          <button class="right" title="右 · 进入下一级" v-bind="keyBindings('RIGHT')">LO</button>
          <button class="down" title="下" v-bind="keyBindings('DOWN')">DR</button>
        </div>
      </div>
      <div class="bank">
        <button title="返回" v-bind="keyBindings('V_MHZ')">VFO/MHz<small>CLR CALL</small></button>
        <button v-bind="keyBindings('M_CALL')">MR<small>MW</small></button>
        <button v-bind="keyBindings('QUICK')">QUICK<small>SPCH</small></button>
      </div>
    </fieldset>

    <n-text depth="3" class="hint">
      <span v-if="!queuedKeyCount"><kbd>M</kbd>菜单 <kbd>D</kbd>主频段 / 双守候 <kbd>Q</kbd>快捷</span>
      <span v-else>排队中：{{ queuedKeyCount }} 项</span>
    </n-text>
  </n-card>
</template>

<style scoped>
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
.bezel {
  background: #0b0d10;
  border-radius: 6px;
  padding: 2px;
  transition: opacity .2s;
}
.bezel-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 3px 6px 4px;
}
.screen-wrap {
  position: relative;
  background: #000;
  border-radius: 2px;
  overflow: hidden;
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
  font-size: 11px;
  font-weight: 600;
  line-height: 1.2;
  color: rgba(226, 232, 240, .78);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  user-select: none;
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
  margin: 10px 7px 0;
  padding: 0;
  border: 0;
}
.bank {
  display: grid;
  gap: 10px;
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
  margin-bottom: 8px;
}

.led-indicator {
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  gap: 5px;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: .06em;
  color: #64748b;
  user-select: none;
}
.led-lamp {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #1e293b;
  border: 1px solid #334155;
  transition: background .12s, box-shadow .12s, border-color .12s;
}
.led-indicator.is-tx-on {
  color: #f87171;
}
.led-indicator.is-tx-on .led-lamp {
  background: #ef4444;
  border-color: #fca5a5;
  box-shadow: 0 0 8px rgba(239, 68, 68, .85), 0 0 2px rgba(254, 202, 202, .9);
}
.led-indicator.is-busy-on {
  color: #4ade80;
}
.led-indicator.is-busy-on .led-lamp {
  background: #22c55e;
  border-color: #86efac;
  box-shadow: 0 0 8px rgba(34, 197, 94, .85), 0 0 2px rgba(187, 247, 208, .9);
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
  margin-top: 6px;
}
</style>
