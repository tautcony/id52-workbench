<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInput, NSwitch, NText } from 'naive-ui'
import { fmt, useConsole } from '../console'

const { state, apply, notify } = useConsole()

const statusLegend = computed(() => {
  const bt = state.value?.devices.bluetooth
  if (!bt) return ''
  if (bt.powered && bt.reset_released) return '已上电就绪'
  if (bt.powered) return '上电复位中'
  return '已断电（固件未开启）'
})

const powerResetText = computed(() => {
  const bt = state.value?.devices.bluetooth
  if (!bt) return ''
  if (bt.powered) return bt.reset_released ? '已上电 / 已释放' : '已上电 / 复位中'
  return bt.reset_released ? '断电 / 已释放' : '已断电（未开启）'
})

const versionInput = ref('')
const bdAddrInput = ref('')
const nameInput = ref('')
const civInput = ref('')
const rawFrameInput = ref('')

watch(
  () => state.value?.devices.bluetooth,
  (bt) => {
    if (!bt) return
    if (!versionInput.value) versionInput.value = bt.version
    if (!bdAddrInput.value) bdAddrInput.value = bt.bd_addr
    if (!nameInput.value) nameInput.value = bt.device_name
  },
  { immediate: true },
)

function updateBt(fields: Record<string, unknown>, message?: string) {
  apply({ type: 'bluetooth', ...fields }).then((ok) => {
    if (ok && message) notify(message, 'info')
  })
}

function applyIdentity() {
  const bt = state.value?.devices.bluetooth
  if (!bt) return
  const fields: Record<string, unknown> = {}
  const ver = versionInput.value.trim()
  const addr = bdAddrInput.value.trim()
  const name = nameInput.value.trim()
  if (ver && ver !== bt.version) fields.version = ver
  if (addr && addr !== bt.bd_addr) fields.bd_addr = addr
  if (name && name !== bt.device_name) fields.device_name = name
  if (Object.keys(fields).length === 0) return
  updateBt(fields, '已更新蓝牙模块信息')
}

function sendCiv() {
  const text = civInput.value.trim()
  if (!text) return
  apply({ type: 'bluetooth', civ: text }).then((ok) => {
    if (!ok) return
    civInput.value = ''
    notify('已注入蓝牙 CI-V 帧', 'info')
  })
}

function sendRawFrame() {
  const text = rawFrameInput.value.trim()
  if (!text) return
  apply({ type: 'bluetooth', raw_frame: text }).then((ok) => {
    if (!ok) return
    rawFrameInput.value = ''
    notify('已注入原始蓝牙帧', 'info')
  })
}
</script>

<template>
  <div class="control-heading">
    <h2>蓝牙模块 (SCI6 · HRM1016)</h2>
    <span v-if="state?.devices.bluetooth" class="legend">
      {{ statusLegend }}
    </span>
  </div>

  <template v-if="state?.devices.bluetooth">
    <div class="supply">
      <label>模块启用
        <n-switch
          size="small"
          :value="state.devices.bluetooth.enabled"
          aria-label="模块启用"
          @update:value="enabled => updateBt({ enabled })"
        />
      </label>
      <label>固件版本
        <n-input
          v-model:value="versionInput"
          size="small"
          maxlength="16"
          placeholder="如 2.00"
          @keyup.enter="applyIdentity"
        />
      </label>
      <label>蓝牙地址 (BD_ADDR)
        <n-input
          v-model:value="bdAddrInput"
          size="small"
          placeholder="00:90:C7:52:00:01"
          @keyup.enter="applyIdentity"
        />
      </label>
      <label>设备名称
        <n-input
          v-model:value="nameInput"
          size="small"
          maxlength="16"
          placeholder="ICOM BT(ID-52)"
          @keyup.enter="applyIdentity"
        />
      </label>
      <div class="bt-apply">
        <n-button size="small" type="primary" secondary @click="applyIdentity">应用模块信息</n-button>
      </div>
    </div>

    <form class="toolbar bt-inject-form" @submit.prevent="sendCiv">
      <n-input
        v-model:value="civInput"
        size="small"
        placeholder="注入 CI-V 帧（十六进制，如 A6 E0 03）"
        clearable
      />
      <n-button attr-type="submit" type="primary" size="small" :disabled="!civInput.trim()">
        注入 CI-V
      </n-button>
    </form>

    <form class="toolbar bt-inject-form" @submit.prevent="sendRawFrame">
      <n-input
        v-model:value="rawFrameInput"
        size="small"
        placeholder="注入原始 HRM1016 帧（十六进制，如 F1 0F 32 2E 30 30）"
        clearable
      />
      <n-button attr-type="submit" size="small" secondary :disabled="!rawFrameInput.trim()">
        注入原始帧
      </n-button>
    </form>

    <dl class="details">
      <div>
        <dt>供电 / 复位</dt>
        <dd class="mono-val">
          {{ powerResetText }}
        </dd>
      </div>
      <div>
        <dt>UART 速率</dt>
        <dd class="mono-val">
          {{ state.devices.bluetooth.high_speed ? '高速' : '初始' }} (BRR={{ state.devices.bluetooth.brr }})
        </dd>
      </div>
      <div>
        <dt>模块信息</dt>
        <dd class="mono-val">{{ state.devices.bluetooth.device_name }} · v{{ state.devices.bluetooth.version }}</dd>
      </div>
      <div>
        <dt>BD_ADDR</dt>
        <dd class="mono-val">{{ state.devices.bluetooth.bd_addr }}</dd>
      </div>
      <div>
        <dt>TX / RX 帧</dt>
        <dd class="mono-val">
          {{ fmt(state.devices.bluetooth.tx_frames) }} / {{ fmt(state.devices.bluetooth.rx_frames) }}
          ({{ fmt(state.devices.bluetooth.rx_bytes) }} B)
        </dd>
      </div>
      <div>
        <dt>最近指令 / 已配对</dt>
        <dd class="mono-val">
          {{ state.devices.bluetooth.last_cmd || '—' }} · {{ fmt(state.devices.bluetooth.paired_count) }} 台
        </dd>
      </div>
      <div>
        <dt>CI-V 透传 (TX / RX)</dt>
        <dd class="mono-val">
          {{ fmt(state.devices.bluetooth.civ_tx_count) }} / {{ fmt(state.devices.bluetooth.civ_rx_count) }}
        </dd>
      </div>
    </dl>
    <p class="legend">ID-52 通过副控控制蓝牙供电与复位，经 SCI6 使用 0xFE…0xFD 二进制帧通信；CI-V 透传经 0xEE 帧承载。</p>
  </template>
  <n-text v-else depth="3">当前机型无蓝牙模块硬件。</n-text>
</template>

<style scoped>
.bt-apply {
  display: flex;
  align-items: flex-end;
}
.bt-inject-form {
  margin-top: 10px;
}
.bt-inject-form :deep(.n-input) {
  flex: 1;
  min-width: 220px;
}
</style>
