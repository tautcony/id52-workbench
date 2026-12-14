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
  const rawSteps = ref(50000)

  // Smoothed execution speed (steps/sec) using a >= 450ms sampling window + EMA
  // to completely eliminate the flashing/jitter caused by per-request delta=0 collisions.
  const speed = ref(0)
  let speedWindowSteps = 0
  let speedWindowAt = 0
  let speedPrimed = false

  let lastSeq = -1
  let lastFrameAt = 0
  let frameFetching = false
  let pendingSeq: number | null = null

  let runTimer: number | null = null
  let pollTimer: number | null = null
  const keyQueue: string[] = []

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

  async function fetchFrame(seq: number) {
    if (frameFetching) {
      pendingSeq = seq
      return
    }
    frameFetching = true
    try {
      const res = await fetch(`/api/frame.raw?seq=${seq}`)
      if (res.ok) {
        const buf = await res.arrayBuffer()
        renderRawFrame(buf)
      }
    } catch {
      // ignore transient frame fetch errors
    } finally {
      frameFetching = false
      if (pendingSeq !== null && pendingSeq !== seq) {
        const next = pendingSeq
        pendingSeq = null
        void fetchFrame(next)
      } else {
        pendingSeq = null
      }
    }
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

  function applyState(s: EmulatorState, forceFrame = false) {
    state.value = s
    const now = performance.now()
    updateSpeed(s, now)

    const minFrameGap = running.value ? Math.max(50, Math.min(refreshInterval.value, 120)) : 0
    if (forceFrame || (s.seq !== lastSeq && (!running.value || (autoRefresh.value && now - lastFrameAt >= minFrameGap)))) {
      lastSeq = s.seq
      lastFrameAt = now
      void fetchFrame(s.seq)
    }
  }

  function setNote(msg: string, type: 'error' | 'info' = 'info') {
    note.value = msg
    noteType.value = type
  }

  async function postAction(payload: Record<string, unknown>, forceFrame = false): Promise<EmulatorState> {
    const res = await fetch('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const data = await res.json()
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`)
    }
    applyState(data as EmulatorState, forceFrame)
    return data as EmulatorState
  }

  async function refresh(forceFrame = false) {
    if (forceFrame) lastSeq = -1
    try {
      const res = await fetch('/api/state')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = (await res.json()) as EmulatorState
      applyState(data, forceFrame)
    } catch (err) {
      setNote(`无法连接模拟器：${(err as Error).message}`, 'error')
    }
  }

  async function loop() {
    if (!running.value) return
    if (busy.value) {
      runTimer = window.setTimeout(loop, 20)
      return
    }
    const chunk = Math.max(1, Math.min(10, Math.round(chunkTicks.value) || 1))
    try {
      const s = await postAction({ type: 'tick', count: chunk })
      if (s.status.startsWith('trap')) {
        setNote(`固件异常：${s.status}`, 'error')
        stop()
        return
      }
    } catch (err) {
      setNote(`执行失败：${(err as Error).message}`, 'error')
      stop()
      return
    }
    if (running.value) {
      runTimer = window.setTimeout(loop, 0)
    }
  }

  function start() {
    if (running.value) return
    running.value = true
    speedWindowSteps = state.value?.steps ?? 0
    speedWindowAt = performance.now()
    speedPrimed = true
    setNote('')
    schedulePoll()
    void loop()
  }

  function stop() {
    if (!running.value) return
    running.value = false
    if (runTimer !== null) {
      clearTimeout(runTimer)
      runTimer = null
    }
    schedulePoll()
    void refresh(true)
  }

  function toggleRun() {
    if (running.value) stop()
    else start()
  }

  async function tick(n: number) {
    if (busy.value) return
    const count = Math.max(1, Math.min(600, Math.round(n) || 1))
    busy.value = true
    try {
      const s = await postAction({ type: 'tick', count }, true)
      if (s.status.startsWith('trap')) {
        setNote(`固件异常：${s.status}`, 'error')
        stop()
      }
    } catch (err) {
      setNote(`推进失败：${(err as Error).message}`, 'error')
      stop()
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
      await postAction({ type: 'steps', count }, true)
      setNote(`已裸跑 ${count.toLocaleString('en-US')} 条指令（未注入中断）`, 'info')
    } catch (err) {
      setNote(`裸跑失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  async function sendKey(key: string) {
    if (busy.value && !keyQueueActive.value) return
    keyQueue.push(key)
    queuedKeyCount.value = keyQueue.length
    if (keyQueueActive.value) return

    keyQueueActive.value = true
    busy.value = true
    try {
      while (keyQueue.length) {
        const nextKey = keyQueue.shift()!
        queuedKeyCount.value = keyQueue.length
        const s = await postAction({ type: 'key', key: nextKey }, true)
        if (s.status.startsWith('trap')) {
          keyQueue.length = 0
          queuedKeyCount.value = 0
          setNote(`固件异常：${s.status}`, 'error')
          break
        }
      }
    } catch (err) {
      keyQueue.length = 0
      queuedKeyCount.value = 0
      setNote(`按键失败：${(err as Error).message}`, 'error')
    } finally {
      keyQueueActive.value = false
      busy.value = false
    }
  }

  async function doReset() {
    stop()
    busy.value = true
    try {
      await postAction({ type: 'reset' }, true)
      speed.value = 0
      speedPrimed = false
      setNote('已复位并重新冷启动 60,000 步，EEPROM 内容保留', 'info')
    } catch (err) {
      setNote(`复位失败：${(err as Error).message}`, 'error')
    } finally {
      busy.value = false
    }
  }

  function schedulePoll() {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    // Only poll when paused/idle; while running, loop() already receives state on every step.
    if (autoRefresh.value && !running.value) {
      pollTimer = window.setInterval(() => {
        void refresh(false)
      }, refreshInterval.value)
    }
  }

  watch([autoRefresh, refreshInterval], () => {
    schedulePoll()
  })

  function onKeyDown(e: KeyboardEvent) {
    const t = e.target as HTMLElement | null
    if (t && ['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName)) return
    if (e.metaKey || e.ctrlKey || e.altKey) return
    if (e.code === 'Space') {
      e.preventDefault()
      toggleRun()
    } else if (e.code === 'ArrowRight') {
      e.preventDefault()
      void tick(1)
    } else if (e.key === 'r' || e.key === 'R') {
      void doReset()
    }
  }

  onMounted(() => {
    window.addEventListener('keydown', onKeyDown)
    schedulePoll()
    void refresh(true)
  })

  onBeforeUnmount(() => {
    window.removeEventListener('keydown', onKeyDown)
    if (runTimer !== null) clearTimeout(runTimer)
    if (pollTimer !== null) clearInterval(pollTimer)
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
    rawSteps,
    speed,
    statusMeta,
    toggleRun,
    tick,
    rawStep,
    sendKey,
    doReset,
  }
}
