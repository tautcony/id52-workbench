export interface HardwareHint {
  label: string
  desc?: string
}

/**
 * 已知硬件通道/引脚/中断向量标注。
 * 后续逆向确认更多用途时，按 `<unit>:<ch>`、`<portIndex>:<bit>` 或向量号追加即可。
 */
export const ADC_CHANNEL_HINTS: Record<string, HardwareHint> = {
  '0:6': { label: '上频段 S 表' },
  '0:7': { label: '下频段 S 表' },
}

export const GPIO_PIN_HINTS: Record<string, HardwareHint> = {
  '3:1': { label: 'POWER 侧键', desc: '低电平有效，默认上拉为高' },
  '3:5': { label: 'SQL / MONI 侧键', desc: '低电平有效，默认上拉为高' },
}

export const IRQ_VECTOR_HINTS: Record<number, HardwareHint> = {
  146: { label: '电压采样中断', desc: '电池与外部供电采样' },
  164: { label: 'tick 中断', desc: '每 1 ms 触发一次' },
}
