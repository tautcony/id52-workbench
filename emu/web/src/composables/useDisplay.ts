import { ref } from 'vue'

const FB_WIDTH = 320
const FB_HEIGHT = 280
const FB_STRIDE = 0x280

// Precomputed 16-bit big-endian RGB565 -> little-endian ABGR lookup table
const RGB565_TO_ABGR = new Uint32Array(65536)
for (let p = 0; p < 65536; p++) {
  const r = (((p >> 11) & 0x1f) * 255 / 31) | 0
  const g = (((p >> 5) & 0x3f) * 255 / 63) | 0
  const b = ((p & 0x1f) * 255 / 31) | 0
  RGB565_TO_ABGR[p] = (255 << 24) | (b << 16) | (g << 8) | r
}

export function useDisplay() {
  const canvasRef = ref<HTMLCanvasElement | null>(null)
  const drawFps = ref<number | null>(null)
  let drawCount = 0
  let drawTimer: number
  let drawStart = 0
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

  function renderRawFrame(src: Uint8Array) {
    ensureCanvas()
    if (!ctx || !imageData || !rgba32) return
    if (src.byteLength < FB_STRIDE * FB_HEIGHT) return

    const lut = RGB565_TO_ABGR
    let dst = 0
    for (let y = 0; y < FB_HEIGHT; y++) {
      let idx = y * FB_STRIDE
      const rowEnd = idx + (FB_WIDTH << 1)
      while (idx < rowEnd) {
        rgba32[dst++] = lut[(src[idx] << 8) | src[idx + 1]]
        idx += 2
      }
    }
    ctx.putImageData(imageData, 0, 0)
    drawCount++
  }

  function startDrawing() {
    drawStart = performance.now()
    drawCount = 0
    drawTimer = window.setInterval(() => {
      const now = performance.now()
      drawFps.value = drawCount * 1000 / (now - drawStart)
      drawCount = 0
      drawStart = now
    }, 1000)
  }
  function stopDrawing() {
    clearInterval(drawTimer)
    drawFps.value = null
  }
  return { canvasRef, renderRawFrame, startDrawing, stopDrawing, drawFps }
}
