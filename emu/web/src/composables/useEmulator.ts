import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { EmulatorState } from '../types'

const FB_WIDTH = 320
const FB_HEIGHT = 280
const FB_STRIDE = 0x280

export function useEmulator(canvasRef: { value: HTMLCanvasElement | null }) {
  const state = ref<EmulatorState | null>(null)
  const running = ref(false)
  const busy = ref(false)
  const keyQueueActive = ref(false)
  const queuedKeyCount = ref(0)
  const note = ref('')
  const noteType = ref<'error' | 'info'>('info')

  const chunkTicks = ref(5)
  const refreshInterval = ref(250)
  const autoRefresh = ref(true)
  const realtime = ref(true)
  const rawSteps = ref(50000)

  // Smoothed execution speed (steps/sec) using a >= 450ms sampling window + EMA
  // to completely eliminate the flashing/jitter caused by per-request delta=0 collisions.
  const speed = ref(0)
  let speedWindowSteps = 0
  let speedWindowAt = 0
  let speedPrimed = false

  let socket: WebSocket
  let reconnect: number | undefined
  let disposed = false
  let nextId = 0
  const pending = new Map<number, {
    resolve: (state: EmulatorState) => void
    reject: (error: Error) => void
  }>()
  type InputAction = { type: 'key'; key: string } | { type: 'encoder'; encoder: 'DIAL' | 'VOL'; delta: number }
  const inputQueue: InputAction[] = []
  const pressed = ref<{ key: string; source: string } | null>(null)

  // Pre-allocated offscreen ImageData buffer for zero-GC RGB565 -> RGBA decoding
  let ctx: CanvasRenderingContext2D | null = null
  let imageData: ImageData | null = null
  let rgba32: Uint32Array | null = null

  function ensureCanvas() {
    if (!ctx && canvasRef.value) {
      ctx = canvasRef.value.getContext('2d', { alpha: false })
      if (ctx) {
        imageData = ctx.createImageData(FB_WIDTH, FB_HEIGHT)
        rgba32 = new Uint32Array(imageData.data.buffer)
      }
    }
  }

  function renderRawFrame(buf: ArrayBuffer) {
    ensureCanvas()
    if (!ctx || !imageData || !rgba32) return
    const src = new Uint8Array(buf)
    if (src.byteLength < FB_STRIDE * FB_HEIGHT) return

    let dst = 0
    for (let y = 0; y < FB_HEIGHT; y++) {
      const rowOff = y * FB_STRIDE
      for (let x = 0; x < FB_WIDTH; x++) {
        const idx = rowOff + (x << 1)
        const p = (src[idx] << 8) | src[idx + 1]
        const r = ((p >> 11) & 0x1f) * 255 / 31
        const g = ((p >> 5) & 0x3f) * 255 / 63
        const b = (p & 0x1f) * 255 / 31
        // Little-endian ABGR for Uint32Array view over RGBA ImageData
        rgba32[dst++] = (255 << 24) | ((b | 0) << 16) | ((g | 0) << 8) | (r | 0)
      }
    }
    ctx.putImageData(imageData, 0, 0)
  }

  function updateSpeed(s: EmulatorState, now: number) {
    if (!speedPrimed) {
      speedWindowSteps = s.steps
      speedWindowAt = now
      speedPrimed = true
      return
    }
    if (s.steps < speedWindowSteps) {
      // Reset happened
      speedWindowSteps = s.steps
      speedWindowAt = now
      speed.value = 0
      return
    }
    const dt = now - speedWindowAt
    if (dt >= 450 && s.steps > speedWindowSteps) {
      const instant = ((s.steps - speedWindowSteps) * 1000) / dt
      speed.value = speed.value > 0 ? speed.value * 0.6 + instant * 0.4 : instant
      speedWindowSteps = s.steps
      speedWindowAt = now
    }
  }

  function setNote(msg: string, type: 'error' | 'info' = 'info') {
    note.value = msg
    noteType.value = type
  }

  function configure() {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({
        type: 'settings', interval: refreshInterval.value,
        chunk: chunkTicks.value, auto: autoRefresh.value, realtime: realtime.value,
      }))
    }
  }

  function connect() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
    socket = new WebSocket(`${scheme}://${location.host}/api/ws`)
    socket.binaryType = 'arraybuffer'
    socket.onopen = () => {
      setNote('')
      configure()
    }
    socket.onmessage = ({ data }) => {
      if (data instanceof ArrayBuffer) {
        renderRawFrame(data)
        return
      }
      const message = JSON.parse(data)
      if (message.state) {
        const s: EmulatorState = message.state
        if (message.running !== running.value) speedPrimed = false
        if (running.value && !message.running) pressed.value = null
        running.value = message.running
        state.value = s
        updateSpeed(s, performance.now())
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
      pressed.value = null
      running.value = false
      state.value = null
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

  function toggleRun() {
    setNote('')
    void postAction({ type: running.value ? 'pause' : 'run' })
      .catch(err => setNote(err.message, 'error'))
  }

  async function tick(n: number) {
    if (busy.value) return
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

  async function rawStep() {
    if (busy.value) return
    const count = Math.max(1, Math.min(5000000, Math.round(rawSteps.value) || 1))
    rawSteps.value = count
    busy.value = true
    try {
      await postAction({ type: 'steps', count })
      setNote(`已裸跑 ${count.toLocaleString('en-US')} 条指令（未注入中断）`, 'info')
    } catch (err) {
      setNote(`裸跑失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  async function enqueueInput(action: InputAction) {
    if (busy.value && !keyQueueActive.value) return
    inputQueue.push(action)
    queuedKeyCount.value = inputQueue.length
    if (keyQueueActive.value) return

    keyQueueActive.value = true
    busy.value = true
    try {
      while (inputQueue.length) {
        const nextAction = inputQueue.shift()!
        queuedKeyCount.value = inputQueue.length
        const s = await postAction(nextAction)
        if (s.status.startsWith('trap')) {
          inputQueue.length = 0
          queuedKeyCount.value = 0
          setNote(`固件异常：${s.status}`, 'error')
          break
        }
      }
    } catch (err) {
      inputQueue.length = 0
      queuedKeyCount.value = 0
      setNote(`输入失败：${(err as Error).message}`, 'error')
    } finally {
      keyQueueActive.value = false
      busy.value = false
    }
  }

  function press(key: string, source: string) {
    if (pressed.value || (busy.value && !keyQueueActive.value)) return
    pressed.value = { key, source }
    const current = pressed.value
    void postAction({ type: 'key_hold', key }).catch(err => {
      if (pressed.value === current) pressed.value = null
      setNote(err.message, 'error')
    })
  }

  function release(source: string, cancel = false) {
    if (pressed.value?.source !== source) return
    pressed.value = null
    void postAction({ type: cancel ? 'key_cancel' : 'key_release' })
      .catch(err => setNote(err.message, 'error'))
  }

  function cancelPress() {
    if (pressed.value) release(pressed.value.source, true)
  }

  function onVisibilityChange() {
    if (document.hidden) cancelPress()
  }

  function keyBindings(key: string) {
    return {
      'data-radio-key': key,
      'data-pressed': pressed.value?.key === key,
      onPointerdown(e: PointerEvent) {
        if (e.button !== 0 || !e.isPrimary || pressed.value) return
        e.preventDefault()
        const button = e.currentTarget as HTMLElement
        button.setPointerCapture(e.pointerId)
        press(key, 'pointer:' + e.pointerId)
      },
      onPointerup: (e: PointerEvent) => release('pointer:' + e.pointerId),
      onPointercancel: (e: PointerEvent) => release('pointer:' + e.pointerId, true),
      onLostpointercapture: (e: PointerEvent) => release('pointer:' + e.pointerId, true),
      onContextmenu: (e: Event) => e.preventDefault(),
      onClick(e: MouseEvent) {
        // Assistive activation has no preceding pointer event.
        if (e.detail === 0 && !pressed.value) void enqueueInput({ type: 'key', key })
      },
    }
  }

  function sendEncoder(encoder: 'DIAL' | 'VOL', delta: number) {
    return enqueueInput({ type: 'encoder', encoder, delta })
  }

  async function doReset() {
    cancelPress()
    busy.value = true
    try {
      await postAction({ type: 'reset' })
      speed.value = 0
      speedPrimed = false
      setNote('已复位并重新冷启动 60,000 步，EEPROM 内容保留', 'info')
    } catch (err) {
      setNote(`复位失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  watch([autoRefresh, refreshInterval, chunkTicks, realtime], configure)

  const shortcuts: Record<string, string> = {
    KeyM: 'K1_4', KeyD: 'K4_4', KeyQ: 'K4_1',
    ArrowUp: 'K2_4', ArrowDown: 'K2_1', ArrowLeft: 'K1_2', ArrowRight: 'K3_2',
    Enter: 'K2_2', Escape: 'K3_4',
  }

  function onKeyUp(e: KeyboardEvent) {
    release('keyboard:' + e.code)
  }

  function onKeyDown(e: KeyboardEvent) {
    const t = e.target as HTMLElement | null
    if (t && ['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName)) return
    if (e.metaKey || e.ctrlKey || e.altKey) return
    const focused = t?.closest<HTMLElement>('[data-radio-key]')?.dataset.radioKey
    const activate = e.code === 'Enter' || e.code === 'Space'
    if (activate && focused) {
      e.preventDefault()
      if (!e.repeat) press(focused, 'keyboard:' + e.code)
    } else if (e.code === 'Space') {
      e.preventDefault()
      if (!e.repeat) toggleRun()
    } else if (e.code === 'ArrowRight' && !running.value) {
      e.preventDefault()
      void tick(1)
    } else if (e.key === 'r' || e.key === 'R') {
      if (!e.repeat) void doReset()
    } else if (shortcuts[e.code] && !(e.code === 'Enter' && t?.closest('button'))) {
      e.preventDefault()
      if (!e.repeat) press(shortcuts[e.code], 'keyboard:' + e.code)
    }
  }

  onMounted(() => {
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('keyup', onKeyUp)
    window.addEventListener('blur', cancelPress)
    document.addEventListener('visibilitychange', onVisibilityChange)
    connect()
  })

  onBeforeUnmount(() => {
    window.removeEventListener('keydown', onKeyDown)
    window.removeEventListener('keyup', onKeyUp)
    window.removeEventListener('blur', cancelPress)
    document.removeEventListener('visibilitychange', onVisibilityChange)
    cancelPress()
    disposed = true
    clearTimeout(reconnect)
    socket.close()
  })

  const statusMeta = computed<{ label: string; kind: 'run' | 'idle' | 'bad' | '' }>(() => {
    if (running.value) return { label: '运行中', kind: 'run' }
    const st = state.value?.status ?? ''
    if (!st) return { label: '连接中…', kind: '' }
    if (st.startsWith('trap')) return { label: st, kind: 'bad' }
    if (st === 'max_steps') return { label: '已暂停', kind: 'idle' }
    if (st === 'breakpoint') return { label: '断点', kind: 'idle' }
    if (st === 'init') return { label: '已复位', kind: 'idle' }
    return { label: st, kind: '' }
  })

  return {
    state,
    running,
    busy,
    keyQueueActive,
    queuedKeyCount,
    note,
    noteType,
    chunkTicks,
    refreshInterval,
    autoRefresh,
    realtime,
    rawSteps,
    speed,
    statusMeta,
    toggleRun,
    tick,
    rawStep,
    keyBindings,
    sendEncoder,
    doReset,
  }
}
