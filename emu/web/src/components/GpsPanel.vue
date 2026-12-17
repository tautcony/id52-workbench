<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NInput, NInputNumber, NSwitch } from 'naive-ui'
import { fmt, useConsole } from '../console'

const { state, apply, notify } = useConsole()
const nmeaInput = ref('')

const presets = [
  { label: '东京', lat: 35.6762, lon: 139.7671, alt_m: 40, satellites: 8, fix: true },
  { label: '大阪 (Icom)', lat: 34.6094, lon: 135.5529, alt_m: 15, satellites: 10, fix: true },
  { label: '北京', lat: 39.9042, lon: 116.4074, alt_m: 43, satellites: 9, fix: true },
  { label: '无定位', fix: false, satellites: 0 },
]

function updateGps(fields: Record<string, unknown>) {
  apply({ type: 'gps', ...fields })
}

function sendNmea() {
  const text = nmeaInput.value.trim()
  if (!text) return
  apply({ type: 'gps', nmea: text }).then((ok) => {
    if (!ok) return
    nmeaInput.value = ''
    notify('已注入 NMEA 语句', 'info')
  })
}
</script>

<template>
  <div class="control-heading">
    <h2>GPS 接收机 (SCI2 · Sony GNSS)</h2>
    <div v-if="state?.devices.gps" class="gps-presets">
      <n-button
        v-for="p in presets"
        :key="p.label"
        size="tiny"
        secondary
        @click="updateGps(p.fix ? { fix: true, lat: p.lat, lon: p.lon, alt_m: p.alt_m, satellites: p.satellites } : { fix: false, satellites: 0 })"
      >
        {{ p.label }}
      </n-button>
    </div>
  </div>

  <div v-if="state?.devices.gps" class="supply">
    <label>接收机启用
      <n-switch
        size="small"
        :value="state.devices.gps.enabled"
        aria-label="接收机启用"
        @update:value="enabled => updateGps({ enabled })"
      />
    </label>
    <label>有效定位 (Fix)
      <n-switch
        size="small"
        :value="state.devices.gps.fix"
        aria-label="有效定位"
        @update:value="fix => updateGps({ fix })"
      />
    </label>
    <label>纬度 (Lat)
      <n-input-number
        size="small"
        :value="state.devices.gps.lat"
        :min="-90"
        :max="90"
        :step="0.01"
        :precision="4"
        :update-value-on-input="false"
        @update:value="lat => lat != null && updateGps({ lat })"
      >
        <template #suffix>°</template>
      </n-input-number>
    </label>
    <label>经度 (Lon)
      <n-input-number
        size="small"
        :value="state.devices.gps.lon"
        :min="-180"
        :max="180"
        :step="0.01"
        :precision="4"
        :update-value-on-input="false"
        @update:value="lon => lon != null && updateGps({ lon })"
      >
        <template #suffix>°</template>
      </n-input-number>
    </label>
    <label>海拔 (Alt)
      <n-input-number
        size="small"
        :value="state.devices.gps.alt_m"
        :min="-500"
        :max="30000"
        :step="5"
        :precision="1"
        :update-value-on-input="false"
        @update:value="alt_m => alt_m != null && updateGps({ alt_m })"
      >
        <template #suffix>m</template>
      </n-input-number>
    </label>
    <label>航速 (Speed)
      <n-input-number
        size="small"
        :value="state.devices.gps.speed_knots"
        :min="0"
        :max="999"
        :step="1"
        :precision="1"
        :update-value-on-input="false"
        @update:value="speed_knots => speed_knots != null && updateGps({ speed_knots })"
      >
        <template #suffix>kn</template>
      </n-input-number>
    </label>
    <label>航向 (Course)
      <n-input-number
        size="small"
        :value="state.devices.gps.course_deg"
        :min="0"
        :max="359.9"
        :step="5"
        :precision="1"
        :update-value-on-input="false"
        @update:value="course_deg => course_deg != null && updateGps({ course_deg })"
      >
        <template #suffix>°</template>
      </n-input-number>
    </label>
    <label>可见卫星
      <n-input-number
        size="small"
        :value="state.devices.gps.satellites"
        :min="0"
        :max="24"
        :step="1"
        :precision="0"
        :update-value-on-input="false"
        @update:value="satellites => satellites != null && updateGps({ satellites })"
      />
    </label>
  </div>

  <form v-if="state?.devices.gps" class="toolbar gps-nmea-form" @submit.prevent="sendNmea">
    <n-input
      v-model:value="nmeaInput"
      size="small"
      placeholder="注入原始 NMEA 语句（如 GPGGA,... 或 $GPRMC,...）"
      clearable
    />
    <n-button attr-type="submit" type="primary" size="small" :disabled="!nmeaInput.trim()">
      注入 NMEA
    </n-button>
  </form>

  <dl v-if="state?.devices.gps" class="details">
    <div>
      <dt>NMEA 输出流</dt>
      <dd class="mono-val">{{ state.devices.gps.streaming ? '1 Hz 输出中' : '空闲' }}</dd>
    </div>
    <div>
      <dt>芯片版本</dt>
      <dd class="mono-val">{{ state.devices.gps.version }}</dd>
    </div>
    <div>
      <dt>收到指令 / 最近</dt>
      <dd class="mono-val">{{ fmt(state.devices.gps.tx_commands) }} · {{ state.devices.gps.last_command || '—' }}</dd>
    </div>
    <div>
      <dt>接收字节 / NMEA 句</dt>
      <dd class="mono-val">{{ fmt(state.devices.gps.rx_bytes) }} B / {{ fmt(state.devices.gps.nmea_sentences) }}</dd>
    </div>
  </dl>
  <p class="legend">固件开启 GPS 后通过 SCI2 发送 Sony GNSS 指令握手，随后每秒接收一次 NMEA 0183 定位句。</p>
</template>

<style scoped>
.gps-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.gps-nmea-form {
  margin-top: 10px;
}
.gps-nmea-form :deep(.n-input) {
  flex: 1;
  min-width: 220px;
}
</style>
