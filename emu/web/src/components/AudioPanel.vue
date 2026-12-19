<script setup lang="ts">
import { computed } from 'vue'
import { NIcon, NSwitch } from 'naive-ui'
import { VolumeHighOutline } from '@vicons/ionicons5'
import { fmt, useConsole } from '../console'

const { state, audioEnabled } = useConsole()
const audioRateLabel = computed(() => `${((state.value?.audio_rate ?? 16000) / 1000).toFixed(0)} kHz`)
</script>

<template>
  <div class="audio-line">
    <n-icon :size="17"><VolumeHighOutline /></n-icon>
    <span>声音输出</span>
    <span class="audio-help">{{ audioRateLabel }} · 提示音/语音 · 快进静音</span>
    <n-switch v-model:value="audioEnabled" size="small" aria-label="声音输出" />
  </div>
  <dl v-if="state" class="details">
    <div><dt>采样率</dt><dd class="mono-val">{{ fmt(state.audio_rate ?? 16000) }} Hz</dd></div>
    <div><dt>声道</dt><dd class="mono-val">{{ state.audio_channels ?? 1 }}</dd></div>
    <div><dt>已播放帧</dt><dd class="mono-val">{{ fmt(state.audio_frames ?? 0) }}</dd></div>
    <div><dt>待播放字节</dt><dd class="mono-val">{{ fmt(state.audio_pending ?? 0) }} B</dd></div>
    <div><dt>丢弃帧</dt><dd class="mono-val">{{ fmt(state.audio_dropped ?? 0) }}</dd></div>
    <div><dt>提示音次数</dt><dd class="mono-val">{{ fmt(state.audio_beeps ?? 0) }}</dd></div>
  </dl>
</template>
