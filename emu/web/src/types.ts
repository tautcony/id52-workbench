export interface EmulatorState {
  seq: number
  pc: string
  sp: string
  steps: number
  status: string
  ticks: number
  emulated_ms: number
  wall_ms: number
  emu_real_ratio: number
  tick_irq: number
  tick_deferred: number
  tick_pending: boolean
  tick_merged: number
  run_ratio?: number
  steps_per_tick: number
  fb_nonzero: number
  fb_total: number
  eeprom_writes: number
  audio_rate?: number
  audio_channels?: number
  audio_frames?: number
  audio_pending?: number
  audio_dropped?: number
  audio_beeps?: number
}
