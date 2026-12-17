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
  lcd_generation?: number
  backlight_on?: boolean
  backlight_dac?: number
  panel_powered?: boolean
  power_source: string
  power_mv: number
  power_presets: Record<string, [number, number, number]>
  display_on?: boolean
  eeprom_writes: number
  audio_rate?: number
  audio_channels?: number
  audio_frames?: number
  audio_pending?: number
  audio_dropped?: number
  audio_beeps?: number
}
