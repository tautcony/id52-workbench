<script setup lang="ts">
import { computed } from 'vue'
import { NEmpty, NIcon, NTabPane, NTabs, NText, NTooltip } from 'naive-ui'
import { InformationCircleOutline } from '@vicons/ionicons5'
import ScreenSummary from './ScreenSummary.vue'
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

const cleanBank = (raw = '') => {
  const trimmed = raw.replace(/^DX3867\s+V?/, '').trim()
  if (!trimmed || /^\ufffd+$/.test(trimmed)) return '未写入'
  return trimmed
}

const firmwareInfo = computed(() => {
  const s = state.value
  if (!s) return null
  const v = s.devices.versions
  const banks = (s.devices.nor?.banks ?? []).map((raw, i) => ({
    index: i,
    version: cleanBank(raw),
  }))
  const norBank1 = banks[1]?.version ?? null
  const expected = v?.bank1_expected ?? null
  const bank1Ok = Boolean(norBank1 && expected && norBank1 === expected)
  const bank1Tooltip = !norBank1 || !expected
    ? null
    : bank1Ok
      ? `主控期望版本 ${expected}，NOR 实际标记一致`
      : norBank1 === '未写入'
        ? `NOR Bank 1 标记未写入或已被擦除（主控期望 ${expected}）`
        : `NOR Bank 1 实际为 ${norBank1}，与主控期望版本 ${expected} 不一致`
  if (!v?.firmware && !v?.dsp && !banks.length) return null
  return {
    main: v?.firmware ? (v.rx ? `${v.firmware} · RX ${v.rx}` : v.firmware) : '—',
    dsp: v?.dsp || '—',
    banks,
    norBank1,
    bank1Ok,
    bank1Tooltip,
  }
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
          : s.devices.bluetooth.powered
            ? '上电复位中'
            : '已断电',
    }]),
    { key: 'EEPROM 写入', value: `${fmt(s.eeprom_writes)} B` },
  ]
})
</script>

<template>
  <n-tabs type="line" size="small" animated>
    <n-tab-pane name="overview" tab="运行总览">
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
        <section v-if="firmwareInfo" class="fw-summary" aria-label="固件版本">
          <div class="fw-top">
            <div class="fw-item">
              <span class="legend">主控固件</span>
              <span class="mono-val fw-val">{{ firmwareInfo.main }}</span>
            </div>
            <div class="fw-item">
              <span class="legend">DSP 固件</span>
              <span class="mono-val fw-val">{{ firmwareInfo.dsp }}</span>
            </div>
            <div v-if="firmwareInfo.norBank1" class="fw-item">
              <span class="legend">Bank 1 校验</span>
              <span class="fw-bank1-row">
                <span class="mono-val fw-val" :class="firmwareInfo.bank1Ok ? 'fw-ok' : 'fw-warn'">
                  {{ firmwareInfo.norBank1 }}
                </span>
                <n-tooltip v-if="firmwareInfo.bank1Tooltip" trigger="hover">
                  <template #trigger>
                    <n-icon
                      :component="InformationCircleOutline"
                      :size="15"
                      class="fw-info-icon"
                      :class="firmwareInfo.bank1Ok ? 'fw-ok' : 'fw-warn'"
                    />
                  </template>
                  {{ firmwareInfo.bank1Tooltip }}
                </n-tooltip>
              </span>
            </div>
          </div>
          <div v-if="firmwareInfo.banks.length" class="fw-banks">
            <div v-for="bank in firmwareInfo.banks" :key="bank.index" class="fw-bank">
              <span class="legend">Bank {{ bank.index }}</span>
              <span class="mono-val" :class="{ 'fw-warn': bank.version === '未写入' }">{{ bank.version }}</span>
            </div>
          </div>
        </section>
        <dl class="details">
          <div v-for="item in details" :key="item.key">
            <dt>{{ item.key }}</dt>
            <dd class="mono-val">{{ item.value }}</dd>
          </div>
        </dl>
      </template>
      <n-text v-else depth="3">连接中…</n-text>
    </n-tab-pane>
    <n-tab-pane name="screen" tab="当前界面">
      <template v-if="state">
        <ScreenSummary v-if="state.devices.screen" :screen="state.devices.screen" />
        <n-empty v-else description="暂无界面信息" style="margin: 32px 0" />
      </template>
      <n-text v-else depth="3">连接中…</n-text>
    </n-tab-pane>
  </n-tabs>
</template>

<style scoped>
.fw-summary {
  margin: 0 0 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface-soft);
  overflow: hidden;
}
.fw-top {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.fw-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 14px;
}
.fw-item + .fw-item {
  border-left: 1px solid var(--line);
}
.fw-val {
  text-align: left;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.fw-bank1-row {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.fw-info-icon {
  flex-shrink: 0;
  cursor: help;
}
.fw-banks {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  border-top: 1px solid var(--line);
}
.fw-bank {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 14px;
}
.fw-bank + .fw-bank {
  border-left: 1px solid var(--line);
}
.fw-ok {
  color: var(--accent);
}
.fw-warn {
  color: #d06000;
}
@container (max-width: 540px) {
  .fw-top {
    grid-template-columns: 1fr;
  }
  .fw-item + .fw-item {
    border-left: 0;
    border-top: 1px solid var(--line);
  }
  .fw-banks {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .fw-bank:nth-child(3) {
    border-left: 0;
  }
  .fw-bank:nth-child(n + 3) {
    border-top: 1px solid var(--line);
  }
}
</style>
