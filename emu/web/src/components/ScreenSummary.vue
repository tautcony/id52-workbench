<script setup lang="ts">
import type { EmulatorState } from '../types'

defineProps<{ screen: NonNullable<EmulatorState['devices']['screen']> }>()
</script>

<template>
  <section class="screen" aria-label="当前界面">
    <div class="heading">
      <span>当前界面</span>
      <b>{{ screen.title ?? (screen.visible ? (screen.lines?.length ? '' : '未知界面') : 'LCD 已关闭') }}</b>
      <span v-if="screen.page">第 {{ screen.page }}/{{ screen.pages }} 页</span>
      <span v-if="screen.cursor">光标 {{ screen.cursor }}/{{ screen.items.length || '?' }}</span>
      <span v-if="screen.visible && screen.source === 'layout'">仅画面布局</span>
      <span v-if="!screen.visible">LCD 不可见</span>
    </div>
    <div v-if="screen.items.length" class="text" :class="{ grid: screen.kind === 'grid' }">
      <span v-for="(item, i) in screen.items" :key="i" :aria-current="screen.cursor === i + 1">
        {{ item.label ?? ('第 ' + (i + 1) + ' 项') }}
      </span>
    </div>
    <div v-if="screen.lines?.length" class="text">
      <div v-for="(line, i) in screen.lines" :key="i">{{ line }}</div>
    </div>
    <div v-if="screen.kind === 'main'" class="text">
      接收调谐&#x3000;{{ screen.tuned_hz.map(hz => hz ? (hz / 1e6).toFixed(5) + ' MHz' : '—').join('\u3000') }}
    </div>
  </section>
</template>

<style scoped>
.screen { margin: 0 0 12px; line-height: 1.6; }
.heading { display: flex; align-items: baseline; flex-wrap: wrap; column-gap: 10px; font-size: 12px; }
.heading span { color: var(--muted); }
.heading b { font-size: 14px; }
.text { display: grid; margin-top: 4px; font: 13px/1.6 ui-monospace, monospace; overflow-wrap: anywhere; }
.grid { grid-template-columns: repeat(3, minmax(0, 1fr)); max-width: 48ch; }
.text span { padding-left: 2ch; text-indent: -2ch; }
.text span::before { content: ''; display: inline-block; width: 2ch; text-indent: 0; }
.text [aria-current="true"] { color: var(--accent); font-weight: 600; }
.text [aria-current="true"]::before { content: '>'; }
</style>
