import { ref, onMounted, onBeforeUnmount, type Ref } from 'vue'
import type { Notify, PostAction } from '../types'

export function useInputs(postAction: PostAction, setNote: Notify, busy: Ref<boolean>, running: Ref<boolean>,
                          toggleRun: () => void, tick: (n: number) => void, doReset: () => void) {
  const keyQueueActive = ref(false)
  const queuedKeyCount = ref(0)
  type InputAction = { type: 'key'; key: string } | { type: 'encoder'; encoder: 'DIAL' | 'VOL'; delta: number }
  const inputQueue: InputAction[] = []
  const pressed = ref<Record<string, string>>({})

  function isKeyPressed(key: string) {
    return Object.values(pressed.value).includes(key)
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
    if (pressed.value[source] || (busy.value && !keyQueueActive.value)) return
    const alreadyHeld = isKeyPressed(key)
    pressed.value = { ...pressed.value, [source]: key }
    if (alreadyHeld) return
    void postAction({ type: 'key_hold', key }).catch(err => {
      if (pressed.value[source] === key) {
        const next = { ...pressed.value }
        delete next[source]
        pressed.value = next
      }
      setNote(err.message, 'error')
    })
  }

  function release(source: string, cancel = false) {
    const key = pressed.value[source]
    if (!key) return
    const next = { ...pressed.value }
    delete next[source]
    pressed.value = next
    if (Object.values(next).includes(key)) return
    void postAction({ type: cancel ? 'key_cancel' : 'key_release', key })
      .catch(err => setNote(err.message, 'error'))
  }

  function cancelPress(targetKey?: string) {
    for (const [source, key] of Object.entries(pressed.value)) {
      if (!targetKey || key === targetKey) release(source, true)
    }
  }

  function clearPressed() {
    pressed.value = {}
  }

  function onVisibilityChange() {
    if (document.hidden) cancelPress()
  }

  function onBlur() {
    cancelPress()
  }

  function keyBindings(key: string) {
    return {
      'data-radio-key': key,
      'data-pressed': isKeyPressed(key),
      onPointerdown(e: PointerEvent) {
        if (e.button !== 0 || pressed.value['pointer:' + e.pointerId]) return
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
        if (e.detail === 0 && !isKeyPressed(key)) void enqueueInput({ type: 'key', key })
      },
    }
  }

  function sendEncoder(encoder: 'DIAL' | 'VOL', delta: number) {
    return enqueueInput({ type: 'encoder', encoder, delta })
  }

  const shortcuts: Record<string, string> = {
    KeyM: 'MENU', KeyD: 'MAIN', KeyQ: 'QUICK',
    ArrowUp: 'UP', ArrowDown: 'DOWN', ArrowLeft: 'LEFT', ArrowRight: 'RIGHT',
    Enter: 'ENT', Escape: 'V_MHZ',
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
    } else if (e.code === 'ArrowRight' && e.shiftKey && !running.value) {
      e.preventDefault()
      if (!e.repeat) void tick(1)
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
    window.addEventListener('blur', onBlur)
    document.addEventListener('visibilitychange', onVisibilityChange)
  })

  onBeforeUnmount(() => {
    window.removeEventListener('keydown', onKeyDown)
    window.removeEventListener('keyup', onKeyUp)
    window.removeEventListener('blur', onBlur)
    document.removeEventListener('visibilitychange', onVisibilityChange)
    cancelPress()
  })
  return { pressed, keyBindings, cancelPress, clearPressed, sendEncoder, queuedKeyCount, keyQueueActive }
}
