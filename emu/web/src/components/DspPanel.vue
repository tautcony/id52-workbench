<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { NButton, NInput, NInputNumber, NSwitch } from 'naive-ui'
import { fmt, hex, useConsole } from '../console'

const { state, apply, notify } = useConsole()
const dsp = computed(() => state.value?.devices.dsp)
const band = ref(0)
const calls = reactive({ my: 'JA1ABC', my_ext: '52', ur: 'CQCQCQ', rpt1: 'DIRECT', rpt2: 'DIRECT' })
const message = ref('')
const duration = ref(3000)
const crc = ref(false)
const voice = ref('')
const header = computed(() => dsp.value?.dv_rx_headers?.[band.value])
function inject() {
  if (![...Object.values(calls), message.value].every(s => /^[ -~]*$/.test(s))) {
    return notify('呼号和短消息仅支持可打印 ASCII 字符', 'error')
  }
  const frames = voice.value.trim().split(/\n/).map(row => row.replace(/\s/g, '')).filter(Boolean)
  if (frames.length > 150 || frames.some(frame => !/^(?:[\da-f]{12}|[\da-f]{18})$/i.test(frame))) {
    return notify('每行填写 6 或 9 字节十六进制数据，最多 150 帧', 'error')
  }
  if (!duration.value || !calls.my.trim()) return notify('请填写 MY 呼号和持续时间', 'error')
  void apply({ type: 'dsp', band: band.value, ...calls, message: message.value,
    duration_ms: duration.value, crc_error: crc.value, ambe_frames: frames })
}
</script>

<template>
  <section v-if="dsp" class="peripheral">
    <div class="control-heading"><h2>DSP · SCI1</h2><span class="legend">{{ dsp.version }} · {{ dsp.protocol }}</span></div>
    <dl class="details">
      <div><dt>状态</dt><dd>{{ dsp.ready ? '就绪' : '启动中' }}</dd></div>
      <div><dt>最近命令</dt><dd>{{ dsp.last_command == null ? '—' : '0x' + hex(dsp.last_command, 2) }}</dd></div>
      <div><dt>请求 / 响应</dt><dd>{{ fmt(dsp.requests) }} / {{ fmt(dsp.responses) }}</dd></div>
      <div><dt>待取字节</dt><dd>{{ fmt(dsp.pending) }}</dd></div>
      <div><dt>AMBE 已解码 / 排队</dt><dd>{{ fmt(dsp.ambe_frames_decoded) }} / {{ dsp.dv_voice_queued ?? 0 }}</dd></div>
      <div><dt>{{ dsp.ambe_decoder }} 混音采样</dt><dd>{{ fmt(state?.devices.audio?.dsp_frames_consumed) }}</dd></div>
    </dl>
    <template v-if="dsp.dv_rx_active">
      <div class="device-actions">
        <n-button
          v-for="(active, i) in dsp.dv_rx_active" :key="i" size="small"
          :type="band === i ? 'primary' : 'default'" @click="band = i"
        >
          {{ i ? 'B' : 'A' }} · {{ active ? '接收 ' + dsp.dv_rx_remaining_ms[i] + ' ms' : '空闲' }}
        </n-button>
        <n-button size="small" :disabled="!dsp.dv_rx_active[band]" @click="apply({ type: 'dsp', action: 'stop_dv', band })">停止接收</n-button>
      </div>
      <div class="device-readout">
        <template v-if="header">
          <strong>最近接收 · {{ header.my }}/{{ header.my_ext }} → {{ header.ur }} {{ header.crc_error ? ' · CRC 错误' : '' }}</strong>
          <code>RPT1 {{ header.rpt1 }} · RPT2 {{ header.rpt2 }}</code>
          <span>短消息 · {{ header.message || '—' }}</span>
        </template>
        <span v-else>该频段暂无接收记录</span>
      </div>
      <div class="control-heading"><h2>模拟 DV 来电 · {{ band ? 'B' : 'A' }} 频段</h2></div>
      <div class="supply">
        <label v-for="(_, key) in calls" :key="key">{{ key.toUpperCase() }}
          <n-input v-model:value="calls[key]" size="small" :maxlength="key === 'my_ext' ? 4 : 8" />
        </label>
        <label>持续 ms <n-input-number v-model:value="duration" size="small" :min="1" :max="60000" :step="100" /></label>
      </div>
      <n-input v-model:value="message" size="small" maxlength="20" placeholder="短消息 · 最多 20 个 ASCII 字符" />
      <n-input v-model:value="voice" type="textarea" :rows="2" placeholder="可选 AMBE 帧 · 每行 6 或 9 字节十六进制，最多 150 帧" />
      <div class="device-actions">
        <n-button type="primary" size="small" @click="inject">注入来电</n-button>
        <n-switch v-model:value="crc" size="small" aria-label="模拟 CRC 错误" /> 模拟 CRC 错误
      </div>
      <div class="control-heading"><h2>发射捕获</h2></div>
      <div class="device-readout">
        <template v-if="dsp.dv_tx_header">
          <strong>{{ dsp.dv_tx_header.my }}/{{ dsp.dv_tx_header.my_ext }} → {{ dsp.dv_tx_header.ur }}</strong>
          <code>RPT1 {{ dsp.dv_tx_header.rpt1 }} · RPT2 {{ dsp.dv_tx_header.rpt2 }}</code>
        </template>
        <span v-else>暂无发射头</span>
        <code v-for="(data, i) in dsp.dv_tx_slow_data" :key="i">07 · {{ data }}</code>
      </div>
    </template>
    <span v-else class="legend">当前机型不支持 DV 来电注入。</span>
  </section>
</template>
