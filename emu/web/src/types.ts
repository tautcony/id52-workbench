export interface EmulatorState {
  model: string
  devices: Devices
  seq: number
  pc: string
  sp: string
  steps: number
  status: string
  ticks: number
  emulated_ms: number
  wall_ms: number
  realtime: boolean
  queued_inputs: number
  run_ticks: number
  run_wall_ms: number
  tick_irq: number
  tick_deferred: number
  tick_pending: boolean
  tick_merged: number
  timer_irq?: number
  timer_pending?: boolean
  run_ratio?: number
  steps_per_tick: number
  fb_nonzero: number
  fb_total: number
  lcd_generation?: number
  backlight_on?: boolean
  backlight_dac?: number
  tx_led_on?: boolean
  busy_led_on?: boolean
  panel_powered?: boolean
  battery_type: 'lithium' | 'dry'
  battery_mv: number
  external_connected: boolean
  external_mv: number
  power_source: 'lithium' | 'dry' | 'external' | null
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

export type PostAction = (payload: Record<string, unknown>) => Promise<EmulatorState>
export type Notify = (message: string, type?: 'error' | 'info') => void
export interface AdcUnitSpec {
  unit: number
  channels: number[]
}
interface Timer { running: boolean; counter: number; compare: number }
interface ScreenItem { label: string | null }
interface Devices {
  screen?: {
    kind: string
    visible: boolean
    source?: 'off' | 'layout' | 'layout+text'
    title: string | null
    page?: number
    pages?: number
    cursor: number | null
    lines: string[]
    items: ScreenItem[]
    selected: ScreenItem | null
    tuned_hz: number[]
  }
  versions?: {
    firmware: string | null
    rx: string | null
    dsp: string | null
    bank1_expected: string | null
  }
  cpu: { registers: number[]; psw: number; intb: number; waiting: boolean }
  irq: { vector: number; enabled: boolean; pending: boolean; priority: number; delivered: number }[]
  timers: { tmr01: string; tpu: Timer[]; cmt: Timer[] }
  adc: {
    channels: number[][]
    conversions: number
    unit_conversions?: number[]
    units?: AdcUnitSpec[]
  }
  gpio: { input: number; output: number; direction: number; mask: number; drive: number; pmr?: number }[]
  subcpu: { tx: number; rx: number; connected: boolean; pressed: string[]; keys: string[]; encoders: number[]; payload: string }
  power_adc: { unit: number; dc: number; sense: number; battery: number } | null
  rtc: string
  lcd: { total_frames: number; command_count: number; window: number[]; invalid_writes: number }
  nor: {
    size_bytes: number
    file: string | null
    programmed: number
    erases: number
    marker: boolean
    banks: string[]
  } | null
  sd: { size_bytes: number; blocks: number; state: number; commands: number; bus4: boolean } | null
  gps: {
    enabled: boolean
    streaming: boolean
    fix: boolean
    lat: number
    lon: number
    alt_m: number
    speed_knots: number
    course_deg: number
    satellites: number
    version: string
    tx_commands: number
    rx_bytes: number
    nmea_sentences: number
    last_command: string
  }
  bluetooth: {
    enabled: boolean
    powered: boolean
    reset_released: boolean
    high_speed: boolean
    brr: number
    version: string
    bd_addr: string
    device_name: string
    paired_count: number
    tx_frames: number
    rx_frames: number
    rx_bytes: number
    last_cmd: string | null
    civ_tx_count: number
    civ_rx_count: number
  } | null
  rf?: {
    supported: boolean
    source?: string | null
    tuned_hz: number[]
    activity: ('off' | 'tuning' | 'monitoring' | 'receiving' | 'scanning')[]
    signals: RfSignal[]
  }
}

export interface RfSignal {
  frequency_hz: number
  bandwidth_hz: number
  strength: number
  enabled: boolean
}
