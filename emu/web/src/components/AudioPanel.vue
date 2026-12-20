<script setup lang="ts">
import { computed, ref } from 'vue'
import { NIcon, NSwitch, NButton, NInputNumber, NProgress } from 'naive-ui'
import { VolumeHighOutline } from '@vicons/ionicons5'
import { useMicrophone } from '../composables/useMicrophone'
import { fmt, hex, useConsole } from '../console'

const { state, audioEnabled, apply } = useConsole()
const { live, pending, level, uploading, start, stop, upload } = useMicrophone()
const audio = computed(() => state.value?.devices.audio)
const codec = computed(() => state.value?.devices.codec)
const paths = ['left_adc', 'right_adc', 'left_dac', 'right_dac'] as const
const frequency = ref(1000)
const duration = ref(250)
const amplitude = ref(50)
const stereo = ref(false)
const input = ref<HTMLInputElement>()
function selectFile() {
  const file = input.value?.files?.[0]
  if (input.value) input.value.value = ''
  if (file) void upload(file, stereo.value ? 2 : 1)
}
const audioRateLabel = computed(() => `${((state.value?.audio_rate ?? 8000) / 1000).toFixed(0)} kHz`)
</script>

<template>
  <div class="audio-line">
    <n-icon :size="17"><VolumeHighOutline /></n-icon>
    <span>声音输出</span>
    <span class="audio-help">{{ audioRateLabel }} · 提示音/语音 · 快进静音</span>
    <n-switch v-model:value="audioEnabled" size="small" aria-label="声音输出" />
  </div>
  <dl v-if="state" class="details">
    <div><dt>采样率</dt><dd class="mono-val">{{ fmt(state.audio_rate ?? 8000) }} Hz</dd></div>
    <div><dt>声道</dt><dd class="mono-val">{{ state.audio_channels ?? 1 }}</dd></div>
    <div><dt>已播放帧</dt><dd class="mono-val">{{ fmt(state.audio_frames ?? 0) }}</dd></div>
    <div><dt>待播放字节</dt><dd class="mono-val">{{ fmt(state.audio_pending ?? 0) }} B</dd></div>
    <div><dt>丢弃帧</dt><dd class="mono-val">{{ fmt(state.audio_dropped ?? 0) }}</dd></div>
    <div><dt>提示音次数</dt><dd class="mono-val">{{ fmt(state.audio_beeps ?? 0) }}</dd></div>
  </dl>

  <section v-if="audio" class="peripheral capture">
    <div class="control-heading">
      <h2>麦克风输入 · 8 kHz</h2>
      <span class="legend">{{ audio.receiving ? 'DMAC5 采集中' : '固件未开启 DMA 采集' }}</span>
    </div>
    <div class="device-actions">
      <n-button size="small" :type="live ? 'error' : 'primary'" :disabled="uploading" @click="live || pending ? stop() : start()">
        {{ pending ? '取消授权等待' : live ? '停止麦克风' : '启用麦克风' }}
      </n-button>
      <n-button size="small" :disabled="uploading" @click="apply({ type: 'audio', action: 'clear' })">清空队列</n-button>
      <span class="legend">{{ fmt(audio.rx_pending_frames) }} / 16,000 帧</span>
    </div>
    <n-progress v-if="live" type="line" :percentage="level" :show-indicator="true" />
    <span class="legend">授权后将声音发送至当前模拟器，离开音频面板即停止。队列保留最近 2 秒，未消费的样本会随快照保存。</span>
    <div class="supply">
      <label>频率 Hz <n-input-number v-model:value="frequency" size="small" :min="20" :max="3600" :step="50" /></label>
      <label>时长 ms <n-input-number v-model:value="duration" size="small" :min="1" :max="2000" :step="50" /></label>
      <label>幅度 % <n-input-number v-model:value="amplitude" size="small" :min="0" :max="100" /></label>
      <n-button
        size="small" :disabled="!duration || !frequency || amplitude == null || uploading || live || pending"
        @click="apply({ type: 'audio', action: 'tone', frequency_hz: frequency, duration_ms: duration, amplitude: amplitude / 100 })"
      >
        注入测试音
      </n-button>
    </div>
    <div class="device-actions">
      <input ref="input" hidden type="file" accept=".pcm,.raw" @change="selectFile">
      <n-button size="small" :loading="uploading" :disabled="live || pending || uploading" @click="input?.click()">导入 PCM</n-button>
      <n-switch v-model:value="stereo" size="small" aria-label="双声道 PCM" /> 双声道
      <span class="legend">裸 PCM · 8 kHz · S16LE · 最长 2 秒</span>
    </div>
    <div class="control-heading"><h2>SSI / DMAC5</h2><span class="legend">TX {{ +audio.transmitting }} · REN {{ audio.ssi_cr & 1 }} · DTE {{ +audio.dmac5_enabled }}</span></div>
    <dl class="details">
      <div><dt>SSICR</dt><dd class="mono-val">0x{{ hex(audio.ssi_cr) }}</dd></div>
      <div><dt>SSISR</dt><dd class="mono-val">0x{{ hex(audio.ssi_sr) }}</dd></div>
      <div><dt>写入地址</dt><dd class="mono-val">0x{{ hex(audio.dmac5_destination) }}</dd></div>
      <div><dt>已采集帧</dt><dd>{{ fmt(audio.rx_frames_produced) }}</dd></div>
      <div><dt>输入消耗帧</dt><dd>{{ fmt(audio.rx_mic_frames_consumed) }}</dd></div>
      <div><dt>输入丢弃帧</dt><dd>{{ fmt(audio.rx_frames_dropped) }}</dd></div>
    </dl>
    <template v-if="codec">
      <div class="control-heading">
        <h2>IC25 · TLV320AIC3105</h2>
        <span class="legend">I²C 写 {{ codec.i2c_writes }} / 读 {{ codec.i2c_reads }}</span>
      </div>
      <div class="device-actions">
        <n-switch size="small" aria-label="应用硬件增益" :value="audio.apply_codec_gain" @update:value="apply_codec_gain => apply({ type: 'audio', apply_codec_gain })" />
        应用硬件增益
        <span class="legend">{{ codec.initialized ? '输入 L / R · ' + codec.left_input + ' / ' + codec.right_input : '未初始化' }}</span>
      </div>
      <dl class="details">
        <div v-for="path in paths" :key="path">
          <dt>{{ path.slice(-3).toUpperCase() }} {{ path.startsWith('left') ? '左' : '右' }}</dt>
          <dd>{{ codec[`${path}_power`] ? '开' : '关' }} · {{ codec[`${path}_mute`] ? '静音' : '未静音' }} · {{ codec[`${path}_gain_db`] }} dB</dd>
        </div>
      </dl>
    </template>
  </section>
</template>

<style scoped>
.capture { margin-top: 18px; }
</style>
