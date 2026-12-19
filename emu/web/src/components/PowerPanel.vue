<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NInputNumber, NSelect, NSwitch } from 'naive-ui'
import { hex, useConsole } from '../console'

const { state, setPower } = useConsole()
const inputs = computed(() => state.value?.devices.power_adc)
const powerOptions = [
  { label: '锂电池', value: 'lithium' },
  { label: '干电池', value: 'dry' },
]

function changeVoltage(channel: 'battery_mv' | 'external_mv', volts: number | null) {
  if (volts != null) setPower({ [channel]: Math.round(volts * 1000) })
}

function resetBatteryDefault() {
  if (!state.value) return
  const preset = state.value.power_presets[state.value.battery_type]
  if (preset) setPower({ battery_mv: preset[0] })
}
</script>

<template>
  <div class="control-heading">
    <h2>电源管理</h2>
    <n-button v-if="state?.power_presets" size="tiny" secondary @click="resetBatteryDefault">
      恢复默认电池电压
    </n-button>
  </div>
  <div v-if="state?.power_presets" class="supply">
    <label>电池类型
      <n-select
        size="small"
        :value="state.battery_type"
        :options="powerOptions"
        @update:value="battery_type => setPower({ battery_type })"
      />
    </label>
    <label>电池电压
      <n-input-number
        size="small"
        :value="state.battery_mv / 1000"
        :min="0"
        :max="state.power_presets[state.battery_type][2] / 1000"
        :step="0.1"
        :precision="1"
        :update-value-on-input="false"
        @update:value="v => changeVoltage('battery_mv', v)"
      >
        <template #suffix>V</template>
      </n-input-number>
    </label>
    <label>外部供电
      <n-switch
        size="small"
        :value="state.external_connected"
        aria-label="外部供电"
        @update:value="external_connected => setPower({ external_connected })"
      />
    </label>
    <label>外部电压
      <n-input-number
        size="small"
        :value="state.external_mv / 1000"
        :min="0"
        :max="state.power_presets.external[2] / 1000"
        :step="0.1"
        :precision="1"
        :update-value-on-input="false"
        @update:value="v => changeVoltage('external_mv', v)"
      >
        <template #suffix>V</template>
      </n-input-number>
    </label>
  </div>
  <dl v-if="state" class="details">
    <div><dt>面板供电</dt><dd class="mono-val">{{ state.panel_powered ? '开启' : '关闭' }}</dd></div>
    <div><dt>背光 DAC</dt><dd class="mono-val">{{ state.backlight_dac ?? 0 }} (0x{{ hex(state.backlight_dac ?? 0, 3) }})</dd></div>
    <div>
      <dt>外部输入</dt>
      <dd class="mono-val">{{ state.external_connected ? (state.external_mv / 1000).toFixed(1) + ' V' : '已断开' }}</dd>
    </div>
    <template v-if="inputs">
      <div v-for="(label, key) in { dc: '外接电压', sense: '电池检测', battery: '电池电压' }" :key="key">
        <dt>{{ label }} · S12AD{{ inputs.unit }} CH{{ inputs[key] }}</dt>
        <dd class="mono-val">{{ state.devices.adc.channels[inputs.unit][inputs[key]] }}</dd>
      </div>
    </template>
    <div v-else><dt>电压采样中断 (V146)</dt><dd class="mono-val">{{ state.devices.irq.find(i => i.vector === 146)?.delivered ?? 0 }}</dd></div>
  </dl>
  <p class="legend">电压在仿真运行时采样。外部供电断开后保留设定值，充电时固件可能隐藏电池电压。</p>
</template>
