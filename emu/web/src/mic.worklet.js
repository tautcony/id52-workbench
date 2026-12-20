class Microphone extends AudioWorkletProcessor {
  constructor() {
    super()
    this.block = new Int16Array(640)
    this.offset = 0
  }

  process(inputs) {
    const channel = inputs[0]?.[0]
    if (!channel) return true
    for (const value of channel) {
      this.block[this.offset++] = Math.max(-32768, Math.min(32767, Math.round(value * 32768)))
      if (this.offset === this.block.length) {
        this.port.postMessage(this.block)
        this.offset = 0
      }
    }
    return true
  }
}

registerProcessor('id52-mic', Microphone)
