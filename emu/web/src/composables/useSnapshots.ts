import type { Ref } from 'vue'
import type { EmulatorState, Notify } from '../types'

export function useSnapshots(state: Ref<EmulatorState | null>, busy: Ref<boolean>, setNote: Notify,
                             cancelPress: () => void, flushAudio: () => void) {
  async function downloadSnapshot() {
    busy.value = true
    try {
      const res = await fetch('/api/snapshot', { cache: 'no-store' })
      if (!res.ok) {
        const text = await res.text()
        throw new Error(text || `HTTP ${res.status}`)
      }
      const blob = await res.blob()
      const ticks = state.value?.ticks ?? 0
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `id52-snapshot-${ticks}ms.id52snap`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      setNote(`已保存快照（${ticks} ms）`, 'info')
    } catch (err) {
      setNote(`保存快照失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  async function uploadSnapshot(file: File) {
    cancelPress()
    busy.value = true
    try {
      const buf = await file.arrayBuffer()
      const res = await fetch('/api/snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: buf,
      })
      const data = await res.json()
      if (!res.ok) {
        throw new Error(data.error ?? `HTTP ${res.status}`)
      }
      state.value = data
      flushAudio()
      setNote(`已从 ${file.name} 恢复快照（${data.ticks ?? 0} ms，已暂停）`, 'info')
    } catch (err) {
      setNote(`恢复快照失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  return { downloadSnapshot, uploadSnapshot }
}
