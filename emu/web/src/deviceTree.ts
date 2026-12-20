import type { Component } from 'vue'
import Overview from './components/Overview.vue'
import CpuPanel from './components/CpuPanel.vue'
import MemoryPanel from './components/MemoryPanel.vue'
import InterruptPanel from './components/InterruptPanel.vue'
import GpioPanel from './components/GpioPanel.vue'
import AdcPanel from './components/AdcPanel.vue'
import PowerPanel from './components/PowerPanel.vue'
import DisplayPanel from './components/DisplayPanel.vue'
import DspPanel from './components/DspPanel.vue'
import UsbPanel from './components/UsbPanel.vue'
import AccessoryPanel from './components/AccessoryPanel.vue'
import AudioPanel from './components/AudioPanel.vue'
import SubCpuPanel from './components/SubCpuPanel.vue'
import ClockPanel from './components/ClockPanel.vue'
import StoragePanel from './components/StoragePanel.vue'
import GpsPanel from './components/GpsPanel.vue'
import BluetoothPanel from './components/BluetoothPanel.vue'
import RfPanel from './components/RfPanel.vue'
import type { EmulatorState } from './types'

export interface DeviceNode {
  id: string
  label: string
  component: Component
  active?: (state: EmulatorState | null, audioEnabled: boolean) => boolean
}

export interface DeviceGroup {
  id: string
  label: string
  nodes: DeviceNode[]
}

export const ROOT_NODE: DeviceNode = {
  id: 'overview',
  label: '运行总览',
  component: Overview,
}

/**
 * 与后端 `emu/core`、`emu/hardware/onchip`、`emu/hardware/board` 对齐的设备树。
 * 新增子系统模块时，只需在对应分组的 `nodes` 中追加一项。
 */
export const DEVICE_TREE: DeviceGroup[] = [
  {
    id: 'core',
    label: '核心与内存',
    nodes: [
      { id: 'cpu', label: 'CPU', component: CpuPanel },
      { id: 'memory', label: '内存', component: MemoryPanel },
    ],
  },
  {
    id: 'onchip',
    label: '片内外设',
    nodes: [
      { id: 'interrupt', label: '中断定时', component: InterruptPanel },
      { id: 'gpio', label: 'GPIO', component: GpioPanel },
      { id: 'usb', label: 'USB', component: UsbPanel, active: s => !!s?.devices.usb?.vbus },
      { id: 'adc', label: 'ADC', component: AdcPanel },
    ],
  },
  {
    id: 'board',
    label: '板级外设',
    nodes: [
      {
        id: 'power',
        label: '电源',
        component: PowerPanel,
        active: s => Boolean(s?.external_connected),
      },
      { id: 'dsp', label: 'DSP / DV', component: DspPanel, active: s => !!s?.devices.dsp?.dv_rx_active?.some(Boolean) },
      { id: 'lcd', label: '显示', component: DisplayPanel },
      {
        id: 'audio',
        label: '音频',
        component: AudioPanel,
        active: (_, audioEnabled) => audioEnabled,
      },
      {
        id: 'accessory',
        label: '外接附件',
        component: AccessoryPanel,
        active: s => !!(s?.devices.accessory?.sp_plugged || s?.devices.accessory?.mic_plugged),
      },
      {
        id: 'subcpu',
        label: '副控',
        component: SubCpuPanel,
        active: s => (s?.devices.subcpu.pressed.length ?? 0) > 0,
      },
      { id: 'rtc', label: '时钟', component: ClockPanel },
      {
        id: 'storage',
        label: '存储',
        component: StoragePanel,
        active: s => s?.devices.sd != null,
      },
      {
        id: 'rf',
        label: '射频信号',
        component: RfPanel,
        active: s => Boolean(s?.devices.rf?.signals.some(sig => sig.enabled)),
      },
      {
        id: 'gps',
        label: 'GPS',
        component: GpsPanel,
        active: s => Boolean(s?.devices.gps?.streaming),
      },
      {
        id: 'bluetooth',
        label: '蓝牙',
        component: BluetoothPanel,
        active: s => Boolean(s?.devices.bluetooth?.powered && s?.devices.bluetooth?.reset_released),
      },
    ],
  },
]
