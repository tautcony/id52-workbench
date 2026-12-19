import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import workletUrl from '../pcm.worklet.js?url&no-inline'
import type { EmulatorState, Notify } from '../types'

const AUDIO_RATE_FALLBACK = 8_000

export function useAudio(state: Ref<EmulatorState | null>, running: Ref<boolean>, realtime: Ref<boolean>, setNote: Notify) {
  const audioEnabled = ref(true)
  let audioContext: AudioContext | null = null
  let audioNode: AudioWorkletNode | null = null
  let audioSetup: Promise<void> | null = null

  function audioRate() {
    return Math.max(8000, Math.min(96000, Math.round(state.value?.audio_rate ?? AUDIO_RATE_FALLBACK)))
  }

  async function ensureAudio() {
    if (!audioEnabled.value) return
    if (audioContext) {
      if (audioContext.state !== 'running') {
        try {
          await audioContext.resume()
        } catch {
          // The first real user gesture can retry the resume.
        }
      }
      return
    }
    if (audioSetup) return audioSetup

    let context: AudioContext
    try {
      context = new AudioContext({ sampleRate: audioRate() })
    } catch (error) {
      setNote(`音频初始化失败：${(error as Error).message}`, 'error')
      return
    }
    audioContext = context
    if (context.state !== 'running') void context.resume()
    audioSetup = (async () => {
      await context.audioWorklet.addModule(workletUrl)
      if (audioContext !== context) return
      const node = new AudioWorkletNode(context, 'id52-pcm-player', {
        numberOfInputs: 0,
        numberOfOutputs: 1,
        outputChannelCount: [2],
      })
      node.connect(context.destination)
      audioNode = node
    })().catch((error) => {
      setNote(`音频初始化失败：${(error as Error).message}`, 'error')
      if (audioContext === context) audioContext = null
      audioNode = null
      void context.close()
    }).finally(() => {
      audioSetup = null
    })
    return audioSetup
  }

  function onAudioGesture() {
    if (audioEnabled.value) void ensureAudio()
  }

  function flushAudio() {
    audioNode?.port.postMessage({ type: 'flush' })
  }

  function feedAudio(pcm: Uint8Array) {
    if (!audioEnabled.value || !audioNode) return
    // Fast-forward would otherwise pile up audio.  Keep pitch correct by
    // dropping the stream instead of changing the playback rate.
    if (running.value && !realtime.value) return
    const usable = pcm.byteLength - (pcm.byteLength % 4)
    if (!usable) return
    const copy = pcm.slice(0, usable)
    audioNode.port.postMessage({ type: 'pcm', buffer: copy.buffer }, [copy.buffer])
  }

  watch(audioEnabled, (enabled) => {
    if (enabled) {
      void ensureAudio()
    } else {
      flushAudio()
      if (audioContext?.state === 'running') void audioContext.suspend()
    }
  })
  watch(realtime, () => {
    if (running.value) flushAudio()
  })
  watch(running, (isRunning) => {
    if (isRunning) flushAudio()
  })

  onMounted(() => {
    window.addEventListener('pointerdown', onAudioGesture, true)
    window.addEventListener('keydown', onAudioGesture, true)
  })

  onBeforeUnmount(() => {
    window.removeEventListener('pointerdown', onAudioGesture, true)
    window.removeEventListener('keydown', onAudioGesture, true)
    flushAudio()
    audioNode?.disconnect()
    audioNode = null
    if (audioContext) {
      const context = audioContext
      audioContext = null
      void context.close()
    }
  })

  return { audioEnabled, flushAudio, feedAudio }
}
