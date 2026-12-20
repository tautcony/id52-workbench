<script setup lang="ts">
import { computed, onDeactivated, watch } from 'vue'
import { NButton, NSwitch } from 'naive-ui'
import { hex, useConsole } from '../console'

const { state, apply, keyBindings, cancelMicPress } = useConsole()
const jack = computed(() => state.value?.devices.accessory)
const presets = { none: '无附件', earphone: '耳机', speaker_mic: '手咪', mic_only: '独立麦克风' }
const routes: Record<string, string> = { internal: '机身', external: '外接', none: '关闭', bluetooth: '蓝牙' }
function change(fields: Record<string, unknown>) {
  cancelMicPress()
  void apply({ type: 'accessory', ...fields })
}
watch(() => jack.value?.mic_plugged, plugged => { if (!plugged) cancelMicPress() })
onDeactivated(cancelMicPress)
</script>

<template>
  <section v-if="jack" class="peripheral">
    <div class="control-heading">
      <h2>扬声器与麦克风插孔</h2>
      <span class="legend">{{ state?.tx_led_on ? 'TX 亮' : 'TX 灭' }}</span>
    </div>
    <div class="device-actions">
      <n-button
        v-for="(name, preset) in presets" :key="preset" size="small"
        :type="jack.preset === preset ? 'primary' : 'default'" :aria-pressed="jack.preset === preset"
        @click="change({ preset })"
      >
        {{ name }}
      </n-button>
    </div>
    <div class="supply">
      <label>J301 · SP 3.5 mm <n-switch size="small" :value="jack.sp_plugged" aria-label="扬声器插孔" @update:value="sp_plugged => change({ sp_plugged })" /></label>
      <label>J302 · MIC 2.5 mm <n-switch size="small" :value="jack.mic_plugged" aria-label="麦克风插孔" @update:value="mic_plugged => change({ mic_plugged })" /></label>
    </div>
    <div class="device-actions">
      <button class="mic-key" :disabled="!jack.mic_plugged" v-bind="keyBindings('MIC_PTT')">按住手咪 PTT</button>
      <span class="legend">{{ !jack.mic_plugged ? '请先插入麦克风' : jack.mic_ptt ? '已按下' : '已松开' }}</span>
      <n-button v-if="jack.mic_ptt" size="small" @click="change({ mic_ptt: false })">释放外接 PTT</n-button>
    </div>
    <dl class="details">
      <div><dt>扬声器</dt><dd>{{ routes[jack.speaker_route] }}</dd></div>
      <div><dt>麦克风</dt><dd>{{ routes[jack.mic_route] }}</dd></div>
      <div><dt>机身扬声器</dt><dd>{{ jack.internal_speaker_muted ? '静音' : '接通' }}</dd></div>
      <div><dt>EARANT</dt><dd>{{ jack.earphone_antenna ? '已耦合' : '断开' }}</dd></div>
    </dl>
    <template v-if="jack.ic37_ic38">
      <div class="control-heading"><h2>IC37 / IC38</h2><code>0x{{ hex(jack.ic37_ic38.raw, 4) }}</code></div>
      <div class="device-actions">
        <code
          v-for="bit in ['intmic','micsw','btmicsw','mgain1','mgain2','mgain3','codec_reset_n','i2s_sel']" :key="bit"
          class="signal" :class="{ high: jack.ic37_ic38[bit] }"
        >{{ bit.toUpperCase() }} {{ Number(jack.ic37_ic38[bit]) }}</code>
      </div>
    </template>
    <span class="legend">路由反映模拟电台的开关状态。浏览器仍使用同一音频输出。</span>
  </section>
</template>

<style scoped>
.mic-key, .signal { border: 1px solid var(--line); border-radius: 5px; padding: 6px 10px; color: inherit; background: transparent; }
.mic-key { touch-action: none; user-select: none; cursor: pointer; }
.mic-key:disabled { opacity: .5; cursor: default; }
.mic-key[data-pressed=true] { background: #a32929; color: white; }
.signal { font-size: 12px; color: var(--muted); }
.high { color: var(--accent); border-color: currentColor; }
</style>
