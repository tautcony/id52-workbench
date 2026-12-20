import { onBeforeUnmount, onDeactivated, ref, watch } from 'vue'
import { useConsole } from '../console'
import workletUrl from '../mic.worklet.js?url&no-inline'

export function useMicrophone() {
  const { apply, notify, state, inputEpoch } = useConsole()
  const live = ref(false)
  const pending = ref(false)
  const level = ref(0)
  const uploading = ref(false)
  let context: AudioContext | undefined
  let stream: MediaStream | undefined
  let generation = 0

  function stop() {
    generation++
    stream?.getTracks().forEach(t => t.stop())
    stream = undefined
    void context?.close()
    context = undefined
    live.value = pending.value = uploading.value = false
    level.value = 0
  }

  function send(data: Uint8Array, channels = 1) {
    return apply({ type: 'audio', channels, pcm_base64: btoa(String.fromCharCode(...data)) })
  }

  async function start() {
    const id = ++generation
    pending.value = true
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('请使用 HTTPS 或 localhost 访问麦克风')
      const ctx = new AudioContext({ sampleRate: 8000 })
      context = ctx
      await ctx.resume()
      await ctx.audioWorklet.addModule(workletUrl)
      if (id !== generation) return
      const source = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } })
      if (id !== generation) {
        source.getTracks().forEach(t => t.stop())
        return
      }
      stream = source
      source.getAudioTracks()[0].onended = () => { if (id === generation) stop() }
      const node = new AudioWorkletNode(ctx, 'id52-mic', { numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit' })
      let sending = false
      node.port.onmessage = async ({ data }: MessageEvent<Int16Array>) => {
        if (id !== generation) return
        const peak = data.reduce((max, v) => Math.max(max, Math.abs(v)), 0)
        level.value = Math.round(peak * 100 / 32768)
        if (sending) return
        sending = true
        const ok = await send(new Uint8Array(data.buffer))
        if (!ok && id === generation) stop()
        sending = false
      }
      ctx.createMediaStreamSource(source).connect(node)
      live.value = true
      pending.value = false
    } catch (e) {
      if (id !== generation) return
      stop()
      notify('无法启动麦克风 · ' + (e as Error).message, 'error')
    }
  }

  async function upload(file: File, channels: number) {
    if (pending.value || live.value || uploading.value) return
    const stride = channels * 2
    if (!file.size || file.size % stride || file.size > 16000 * stride) {
      return notify('请选择不超过 2 秒且包含完整采样帧的裸 PCM 文件', 'error')
    }
    const id = ++generation
    uploading.value = true
    try {
      const bytes = new Uint8Array(await file.arrayBuffer())
      for (let offset = 0; offset < bytes.length; offset += 2560) {
        if (id !== generation || !await send(bytes.subarray(offset, offset + 2560), channels)) return
      }
      if (id === generation) notify('已注入 ' + bytes.length / stride + ' 帧 PCM')
    } catch (e) {
      notify((e as Error).message, 'error')
    } finally {
      if (id === generation) uploading.value = false
    }
  }

  watch(inputEpoch, stop, { flush: 'sync' })
  watch(state, s => { if (!s) stop() })
  onDeactivated(stop)
  onBeforeUnmount(stop)
  return { live, pending, level, uploading, start, stop, upload }
}
