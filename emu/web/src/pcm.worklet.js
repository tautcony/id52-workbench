class PcmPlayerProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this.capacity = Math.max(8192, Math.round(sampleRate * 2.0))
    this.prebuffer = Math.round(sampleRate * 0.1)
    this.idleTimeout = 0.08
    this.left = new Float32Array(this.capacity)
    this.right = new Float32Array(this.capacity)
    this.readIndex = 0
    this.writeIndex = 0
    this.count = 0
    this.started = false
    this.idleBlocks = 0
    this.emptyBlocks = 0
    this.port.onmessage = (event) => {
      const message = event.data
      if (!message) return
      if (message.type === 'flush') {
        this.readIndex = 0
        this.writeIndex = 0
        this.count = 0
        this.started = false
        this.idleBlocks = 0
        this.emptyBlocks = 0
        return
      }
      if (message.type !== 'pcm') return
      this.idleBlocks = 0
      this.emptyBlocks = 0
      const samples = new Int16Array(message.buffer)
      const frames = samples.length >> 1
      for (let i = 0; i < frames; i++) {
        if (this.count === this.capacity) {
          this.readIndex = (this.readIndex + 1) % this.capacity
          this.count--
        }
        this.left[this.writeIndex] = samples[i * 2] / 32768
        this.right[this.writeIndex] = samples[i * 2 + 1] / 32768
        this.writeIndex = (this.writeIndex + 1) % this.capacity
        this.count++
      }
    }
  }
  process(inputs, outputs) {
    const output = outputs[0]
    const left = output[0]
    const right = output[1] || output[0]
    const need = left.length
    if (!this.started) {
      if (this.count >= this.prebuffer) {
        this.started = true
      } else {
        this.idleBlocks++
        if (this.count > 0 && this.idleBlocks * need / sampleRate >= this.idleTimeout) {
          this.started = true
        } else {
          for (let i = 0; i < need; i++) {
            left[i] = 0
            right[i] = 0
          }
          return true
        }
      }
    }
    const filled = Math.min(need, this.count)
    for (let i = 0; i < filled; i++) {
      left[i] = this.left[this.readIndex]
      right[i] = this.right[this.readIndex]
      this.readIndex = (this.readIndex + 1) % this.capacity
    }
    this.count -= filled
    for (let i = filled; i < need; i++) {
      left[i] = 0
      right[i] = 0
    }
    if (this.count === 0) {
      this.emptyBlocks++
      if (this.emptyBlocks >= 2) {
        this.started = false
        this.idleBlocks = 0
      }
    } else {
      this.emptyBlocks = 0
    }
    return true
  }
}
registerProcessor('id52-pcm-player', PcmPlayerProcessor)
