<script setup lang="ts">
import { computed, ref } from 'vue'
import { NCard } from 'naive-ui'
import { useConsole } from '../console'
import { DEVICE_TREE, ROOT_NODE, type DeviceNode } from '../deviceTree'

const { state, audioEnabled } = useConsole()
const tree = computed(() => state.value?.model !== 'ID-50' ? DEVICE_TREE : DEVICE_TREE.map(group => ({
  ...group,
  nodes: group.nodes.map(node =>
    node.id === 'subcpu' ? { ...node, label: '面板输入' } : node,
  ),
})))
const activeId = ref<string>(ROOT_NODE.id)

const activeEntry = computed<{ groupLabel: string; node: DeviceNode }>(() => {
  if (activeId.value === ROOT_NODE.id) {
    return { groupLabel: '系统', node: ROOT_NODE }
  }
  for (const group of tree.value) {
    const found = group.nodes.find(n => n.id === activeId.value)
    if (found) return { groupLabel: group.label, node: found }
  }
  return { groupLabel: '系统', node: ROOT_NODE }
})
</script>

<template>
  <n-card class="telemetry" size="small">
    <div class="tree-layout">
      <nav class="device-tree" aria-label="设备树">
        <button
          type="button"
          class="tree-node root-node"
          :aria-pressed="activeId === ROOT_NODE.id"
          @click="activeId = ROOT_NODE.id"
        >
          <span>{{ ROOT_NODE.label }}</span>
        </button>

        <div v-for="group in tree" :key="group.id" class="tree-group">
          <div class="tree-group-title">
            <span>{{ group.label }}</span>
            <code class="tree-group-id">{{ group.id }}</code>
          </div>
          <div class="tree-children">
            <button
              v-for="node in group.nodes"
              :key="node.id"
              type="button"
              class="tree-node"
              :aria-pressed="activeId === node.id"
              @click="activeId = node.id"
            >
              <span>{{ node.label }}</span>
              <i v-if="node.active?.(state, audioEnabled)" class="dot" aria-hidden="true" />
            </button>
          </div>
        </div>
      </nav>

      <div class="tree-detail">
        <div class="tree-breadcrumb">
          <span>{{ activeEntry.groupLabel }}</span>
          <span aria-hidden="true">/</span>
          <strong>{{ activeEntry.node.label }}</strong>
        </div>
        <keep-alive>
          <component :is="activeEntry.node.component" />
        </keep-alive>
      </div>
    </div>
  </n-card>
</template>

<style scoped>
.tree-layout {
  display: grid;
  grid-template-columns: 168px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
.device-tree {
  position: sticky;
  top: 68px;
  display: grid;
  gap: 10px;
  padding-right: 12px;
  border-right: 1px solid var(--line);
}
.tree-group {
  display: grid;
  gap: 4px;
}
.tree-group-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 6px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
}
.tree-group-id {
  font-size: 10.5px;
  opacity: 0.7;
}
.tree-children {
  display: grid;
  gap: 2px;
  padding-left: 8px;
  border-left: 1px solid var(--line);
  margin-left: 6px;
}
.tree-node {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: color 0.15s, background-color 0.15s, border-color 0.15s;
}
.root-node {
  font-weight: 600;
  background: var(--surface-soft);
}
.tree-node:hover {
  color: var(--accent);
  background: var(--surface-soft);
}
.tree-node[aria-pressed='true'] {
  color: var(--accent);
  background: color-mix(in srgb, var(--accent) 13%, transparent);
  border-color: color-mix(in srgb, var(--accent) 30%, transparent);
  font-weight: 600;
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  flex-shrink: 0;
}
.tree-detail {
  min-width: 0;
}
.tree-breadcrumb {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--muted);
}
.tree-breadcrumb strong {
  color: var(--n-text-color);
  font-weight: 600;
}

@container (max-width: 620px) {
  .tree-layout {
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }
  .device-tree {
    position: static;
    padding-right: 0;
    padding-bottom: 12px;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .tree-children {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    padding-left: 0;
    border-left: 0;
    margin-left: 0;
  }
  .tree-node {
    width: auto;
    white-space: nowrap;
  }
}
</style>
