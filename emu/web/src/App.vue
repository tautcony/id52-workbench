<script setup lang="ts">
import { computed, provide } from 'vue'
import { NConfigProvider, NGlobalStyle, NIcon, NTag, NText, useOsTheme, darkTheme } from 'naive-ui'
import { RadioOutline } from '@vicons/ionicons5'
import { useEmulator } from './composables/useEmulator'
import { consoleKey, fmt } from './console'
import RadioPanel from './components/RadioPanel.vue'
import RunControls from './components/RunControls.vue'
import Subsystems from './components/Subsystems.vue'
import './console.css'

const session = useEmulator()
provide(consoleKey, session)
const { state, statusMeta, note, noteType } = session
const osTheme = useOsTheme()
const tagType = computed<'success' | 'warning' | 'error' | 'default'>(() => {
  if (statusMeta.value.kind === 'run') return 'success'
  if (statusMeta.value.kind === 'idle') return 'warning'
  if (statusMeta.value.kind === 'bad') return 'error'
  return 'default'
})

const badgeText = computed(() => {
  if (!state.value) return statusMeta.value.label
  return `${statusMeta.value.label} · ${fmt(state.value.ticks)} ms`
})

</script>

<template>
  <n-config-provider :theme="osTheme === 'dark' ? darkTheme : null">
    <n-global-style />
    <div class="shell" :class="{ dark: osTheme === 'dark' }">
      <header class="topbar">
        <h1 class="title">
          <n-icon :size="25"><RadioOutline /></n-icon>
          固件仿真控制台
        </h1>
        <n-tag :type="tagType" round :bordered="false" class="tabular">
          {{ badgeText }}
        </n-tag>
      </header>

      <div class="workspace">
        <RadioPanel />
        <section class="dashboard">
          <RunControls />
          <n-text v-if="note" :type="noteType === 'error' ? 'error' : 'info'">{{ note }}</n-text>
          <Subsystems />
        </section>
      </div>
    </div>
  </n-config-provider>
</template>
