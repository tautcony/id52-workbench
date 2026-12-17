import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { EmulatorState } from '../types'

import { useAudio } from './useAudio'
import { useDisplay } from './useDisplay'
import { useInputs } from './useInputs'
import { useSnapshots } from './useSnapshots'

export function useEmulator() {
  const state = ref<EmulatorState | null>(null)
  const running = ref(false)
  const busy = ref(false)
  const note = ref('')
  const noteType = ref<'error' | 'info'>('info')

  const refreshInterval = ref(250)
  const autoRefresh = ref(true)
  const realtime = computed(() => state.value?.realtime ?? true)

  let socket: WebSocket
  let reconnect: number | undefined
  let disposed = false
  let nextId = 0
  const pending = new Map<number, {
    resolve: (state: EmulatorState) => void
    reject: (error: Error) => void
  }>()

  const { canvasRef, renderRawFrame, startDrawing, stopDrawing, drawFps } = useDisplay()
  const { audioEnabled, flushAudio, feedAudio } = useAudio(state, running, realtime, setNote)
  const { pressed, keyBindings, cancelPress, sendEncoder, queuedKeyCount, keyQueueActive } =
    useInputs(postAction, setNote, busy, running, toggleRun, tick, doReset)
  const { downloadSnapshot, uploadSnapshot } = useSnapshots(state, busy, setNote, cancelPress, flushAudio)

  function apply(payload: Record<string, unknown>): Promise<boolean> {
    setNote('')
    return postAction(payload).then(
      () => true,
      (err: Error) => {
        setNote(err.message, 'error')
        return false
      },
    )
  }

  function setNote(msg: string, type: 'error' | 'info' = 'info') {
    note.value = msg
    noteType.value = type
  }

  function configure() {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({
        type: 'settings', interval: refreshInterval.value,
        auto: autoRefresh.value,
      }))
    }
  }

  function connect() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
    socket = new WebSocket(`${scheme}://${location.host}/api/ws`)
    socket.binaryType = 'arraybuffer'
    socket.onopen = () => {
      startDrawing()
      setNote('')
      configure()
    }
    socket.onmessage = ({ data }) => {
      if (data instanceof ArrayBuffer) {
        const bytes = new Uint8Array(data)
        if (!bytes.byteLength) return
        if (bytes[0] === 1) renderRawFrame(bytes.subarray(1))
        else if (bytes[0] === 2) feedAudio(bytes.subarray(1))
        else if (bytes[0] === 3) flushAudio()
        return
      }
      const message = JSON.parse(data)
      if (message.state) {
        const s: EmulatorState = message.state
        if (running.value && !message.running) pressed.value = null
        running.value = message.running
        state.value = s
        if (s.status.startsWith('trap')) setNote(`固件异常：${s.status}`, 'error')
      }
      const request = pending.get(message.id)
      if (request) {
        pending.delete(message.id)
        if (message.error) request.reject(new Error(message.error))
        else request.resolve(message.state)
      }
    }
    socket.onclose = () => {
      stopDrawing()
      pressed.value = null
      running.value = false
      state.value = null
      flushAudio()
      for (const request of pending.values()) request.reject(new Error('连接已断开'))
      pending.clear()
      if (!disposed) {
        setNote('连接已断开，正在重连…', 'error')
        reconnect = window.setTimeout(connect, 1500)
      }
    }
  }

  function postAction(payload: Record<string, unknown>): Promise<EmulatorState> {
    return new Promise((resolve, reject) => {
      if (socket.readyState !== WebSocket.OPEN) throw new Error('模拟器未连接')
      const id = ++nextId
      socket.send(JSON.stringify({ ...payload, id }))
      pending.set(id, { resolve, reject })
    })
  }

  function setPower(change: Partial<Pick<EmulatorState, 'battery_type' | 'battery_mv' | 'external_connected' | 'external_mv'>>) {
    apply({ type: 'power', ...change })
  }

  function toggleRun() {
    setNote('')
    void postAction({ type: running.value ? 'pause' : 'run' })
      .catch(err => setNote(err.message, 'error'))
  }

  async function tick(n: number) {
    if (busy.value || running.value) return
    const count = Math.max(1, Math.min(600, Math.round(n) || 1))
    busy.value = true
    try {
      const s = await postAction({ type: 'tick', count })
      if (s.status.startsWith('trap')) {
        setNote(`固件异常：${s.status}`, 'error')
      }
    } catch (err) {
      setNote(`推进失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  async function doReset() {
    cancelPress()
    busy.value = true
    try {
      await postAction({ type: 'reset' })
      setNote('已复位并重新冷启动 60,000 步，EEPROM 内容保留', 'info')
    } catch (err) {
      setNote(`复位失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  watch([autoRefresh, refreshInterval], configure)

  onMounted(connect)
  onBeforeUnmount(() => {
    disposed = true
    stopDrawing()
    clearTimeout(reconnect)
    socket?.close()
  })

  const statusMeta = computed<{ label: string; kind: 'run' | 'idle' | 'bad' | '' }>(() => {
    const st = state.value?.status ?? ''
    if (running.value) {
      if (st === 'waiting' && state.value?.panel_powered === false) {
        return { label: '已关机', kind: 'idle' }
      }
      return { label: '运行中', kind: 'run' }
    }
    if (!st) return { label: '连接中…', kind: '' }
    if (st.startsWith('trap')) return { label: st, kind: 'bad' }
    if (st === 'max_steps') return { label: '已暂停', kind: 'idle' }
    if (st === 'breakpoint') return { label: '断点', kind: 'idle' }
    if (st === 'init') return { label: '已复位', kind: 'idle' }
    return { label: st, kind: '' }
  })

  return {
    canvasRef,
    apply,
    state,
    running,
    busy,
    keyQueueActive,
    queuedKeyCount,
    note,
    noteType,
    notify: setNote,
    refreshInterval,
    drawFps,
    autoRefresh,
    realtime,
    audioEnabled,
    statusMeta,
    toggleRun,
    tick,
    keyBindings,
    sendEncoder,
    setPower,
    doReset,
    downloadSnapshot,
    uploadSnapshot,
  }
}
