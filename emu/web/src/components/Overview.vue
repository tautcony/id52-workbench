<script setup lang="ts">
import { computed } from 'vue'
import { NText } from 'naive-ui'
import { fmt } from '../console'
import { useConsole } from '../console'

const { state, realtime } = useConsole()
const seconds = (ms = 0) => (ms / 1000).toFixed(3) + ' s'

const metrics = computed(() => {
  const s = state.value
  if (!s) return []
  return [
    { key: '累计仿真', value: seconds(s.emulated_ms) },
    { key: '本轮实际用时', value: seconds(s.run_wall_ms) },
    { key: '本轮仿真时间', value: seconds(s.run_ticks) },
    { key: '本轮实际倍率', value: s.run_ratio == null ? '—' : s.run_ratio.toFixed(3) + '×' },
  ]
})

const details = computed(() => {
  const s = state.value
  if (!s) return []
  const backlightText =
    s.panel_powered === false
      ? '面板断电'
      : s.backlight_on === false
        ? '关闭'
        : `开启 (${s.backlight_dac ?? 0})`
  return [
    { key: '机型', value: s.model },
    { key: '运行模式', value: realtime.value ? '实时 · 1×' : '不限速' },
    { key: '指令步数', value: fmt(s.steps) },
    { key: 'PC', value: `0x${s.pc}` },
    { key: 'SP', value: `0x${s.sp}` },
    { key: 'tick 中断 (V164)', value: `${fmt(s.tick_irq)} / ${fmt(s.ticks)}` },
    { key: '定时器中断 (V144)', value: `${fmt(s.timer_irq ?? 0)} · 挂起 ${s.tick_pending ? '是' : '否'}` },
    { key: '帧非零字节', value: `${fmt(s.fb_nonzero)} / ${fmt(s.fb_total)}` },
    { key: 'LCD 背光', value: backlightText },
    {
      key: 'TX/BUSY 灯',
      value: s.tx_led_on ? 'TX（红）' : s.busy_led_on ? 'BUSY（绿）' : '灭',
    },
    ...(s.power_source == null ? [] : [
      { key: s.battery_type === 'dry' ? '干电池' : '锂电池', value: (s.battery_mv / 1000).toFixed(1) + ' V' },
      { key: '外部输入', value: s.external_connected ? (s.external_mv / 1000).toFixed(1) + ' V' : '已断开' },
    ]),
    { key: 'RTC', value: s.devices.rtc.replace('T', ' ') },
    {
      key: 'GPS',
      value: !s.devices.gps?.enabled
        ? '已禁用'
        : s.devices.gps.fix
          ? `${s.devices.gps.lat.toFixed(4)}, ${s.devices.gps.lon.toFixed(4)} (${s.devices.gps.satellites}星)`
          : '未定位',
    },
    ...(s.devices.bluetooth == null ? [] : [{
      key: '蓝牙',
      value: !s.devices.bluetooth.enabled
        ? '已禁用'
        : s.devices.bluetooth.powered && s.devices.bluetooth.reset_released
          ? `${s.devices.bluetooth.device_name} (${s.devices.bluetooth.high_speed ? '高速' : '初始'})`
          : '断电 / 复位中',
    }]),
    { key: 'EEPROM 写入', value: `${fmt(s.eeprom_writes)} B` },
  ]
})
</script>

<template>
  <div class="control-heading">
    <h2>运行总览</h2>
    <span class="legend">倍率按实际经过时间计算，含限速等待</span>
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
</template>
