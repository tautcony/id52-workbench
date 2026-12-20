<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NInput, NSwitch } from 'naive-ui'
import { fmt, useConsole } from '../console'

const { state, apply, notify } = useConsole()
const usb = computed(() => state.value?.devices.usb)
const civ = ref('')
const states: Record<string, string> = { powered: '上电', default: '默认', address: '已分配地址', configured: '已配置' }
async function send() {
  const raw = civ.value.replace(/\s/g, '')
  if (!/^fefe(?:[\da-f]{2}){3,}fd$/i.test(raw)) {
    notify('请输入以 FE FE 开头、FD 结尾的完整 CI-V 十六进制帧', 'error')
    return
  }
  if (await apply({ type: 'usb', civ: raw })) civ.value = ''
}
</script>

<template>
  <section v-if="usb" class="peripheral">
    <div class="control-heading">
      <h2>USBa · 0x000D0400</h2>
      <span class="legend">{{ usb.vbus ? states[usb.state] || usb.state : '未连接' }}</span>
    </div>
    <div class="device-actions">
      VBUS <n-switch size="small" :value="usb.vbus" aria-label="连接 USB" @update:value="connected => apply({ type: 'usb', connected })" />
      <n-button size="small" :disabled="!usb.vbus" @click="apply({ type: 'usb', bus_reset: true })">总线复位</n-button>
    </div>
    <dl class="details">
      <div><dt>USBE / DPRPU</dt><dd>{{ +usb.enabled }} / {{ +usb.pullup }}</dd></div>
      <div><dt>IC23 · P7.1</dt><dd>{{ usb.ic23_p71 }}</dd></div>
      <div><dt>设备地址</dt><dd>{{ usb.address }}</dd></div>
      <div><dt>V94 请求</dt><dd>{{ fmt(usb.irq_count) }}</dd></div>
      <div><dt>控制传输</dt><dd>{{ fmt(usb.control_transfers) }}</dd></div>
      <div><dt>待取 IN 包</dt><dd>{{ fmt(usb.bulk_in_pending) }}</dd></div>
      <div><dt>IN / OUT 字节</dt><dd>{{ fmt(usb.bulk_in_bytes) }} / {{ fmt(usb.bulk_out_bytes) }}</dd></div>
      <div><dt>CFIFO / D0 / D1 管道</dt><dd>{{ usb.fifo_pipes.join(' / ') }}</dd></div>
    </dl>
    <div class="control-heading"><h2>批量管道</h2><span class="legend">方向以主机为准</span></div>
    <div class="device-readout">
      <span v-if="!usb.pipes.length">暂无活动管道</span>
      <code v-for="p in usb.pipes" :key="p.pipe">P{{ p.pipe }} · EP{{ p.ep }} {{ p.dir }} · MAXP {{ p.maxp }} · PID {{ p.pid }} · RX {{ p.rx_bytes }} B / TX {{ p.tx_bytes }} B</code>
    </div>
    <div class="control-heading"><h2>CI-V 注入</h2><span class="legend">最近 8 次传输 · 每条最多显示 64 B</span></div>
    <div class="device-actions">
      <n-input v-model:value="civ" size="small" maxlength="1536" placeholder="FE FE A4 E0 03 FD" @keyup.enter="usb.vbus && send()" />
      <n-button size="small" :disabled="!usb.vbus || !civ.trim()" @click="send">发送 CI-V</n-button>
    </div>
    <span v-if="usb.state !== 'configured'" class="legend">设备尚未配置。注入只会将数据放进模拟管道，固件可能不会应答。</span>
    <div v-if="usb.traffic.length" class="device-readout">
      <code v-for="(t, i) in usb.traffic" :key="i"><strong>P{{ t.pipe }} {{ t.direction }}</strong> · {{ t.size }} B · {{ t.hex.toUpperCase() }}{{ t.size > 64 ? ' …' : '' }}</code>
    </div>
  </section>
</template>
