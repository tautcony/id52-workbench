export interface HardwareHint {
  label: string
  desc?: string
}

/**
 * 已知硬件通道/引脚/中断向量标注。
 * 后续逆向确认更多用途时，按 `<unit>:<ch>`、`<portIndex>:<bit>` 或向量号追加即可。
 */
export const ADC_CHANNEL_HINTS: Record<string, HardwareHint> = {
  '0:0': { label: 'BTDET', desc: 'P40 / AN000，蓝牙设备连接检测（已连接约 2.8 V，未连接 0 V）' },
  '0:1': { label: 'DCIN', desc: 'P41 / AN001，外部直流供电电压检测' },
  '0:2': { label: 'AWXALT', desc: 'P42 / AN002，A 频段气象警报音' },
  '0:3': { label: 'BWXALT', desc: 'P43 / AN003，B 频段气象警报音' },
  '0:4': { label: 'ACTCIN', desc: 'P44 / AN004，A 频段 CTCSS 亚音输入' },
  '0:5': { label: 'BCTCIN', desc: 'P45 / AN005，B 频段 CTCSS 亚音输入' },
  '0:6': { label: 'ARSSI', desc: 'P46 / AN006，A 频段（上频段）S 表' },
  '0:7': { label: 'BRSSI', desc: 'P47 / AN007，B 频段（下频段）S 表' },
}

export const GPIO_PIN_HINTS: Record<string, HardwareHint> = {
  '0:0': { label: 'BTTXD', desc: 'IC5 HRM1016 蓝牙 UART TX' },
  '0:1': { label: 'BTRXD', desc: 'IC5 HRM1016 蓝牙 UART RX' },
  '0:2': { label: 'OSCC', desc: '24 MHz 晶振控制' },
  '0:3': { label: 'BEEP', desc: '提示音输出' },
  '0:5': { label: 'DIM', desc: 'DS12 LCD 背光调光' },
  '0:7': { label: 'SCRES', desc: 'IC2 STM32L051R8H6 复位' },
  '1:0': { label: 'RTC_IRQ', desc: 'IC6 RX8130CE 中断' },
  '1:4': { label: 'ESIO', desc: 'IC31/IC32 GT24C1024 I2C SDA' },
  '1:5': { label: 'ECK', desc: 'IC31/IC32 GT24C1024 I2C SCL' },
  '1:6': { label: 'ROM_FCS_C', desc: 'IC20 EN25Q40B SPI 片选' },
  '2:5': { label: 'DSP_STB', desc: 'IC18 TMS320C5517 片选' },
  '3:1': { label: 'PWR_SW', desc: 'S13 [PWR] 电源侧键，低电平有效' },
  '3:4': { label: 'DSP_REQ', desc: 'IC18 TMS320C5517 启动请求' },
  '3:5': { label: 'SQL', desc: 'S14 [SQL] 静噪侧键，低电平有效' },
  '6:1': { label: 'LCD_CS', desc: 'DS12 LCD 片选' },
  '6:2': { label: 'ROM_CS', desc: 'IC27 IS29GL256 片选' },
  '6:3': { label: 'SCSCK', desc: 'IC2 Sub-CPU 同步时钟' },
  '6:5': { label: 'RTC_SDA', desc: 'IC6 RX8130CE I2C SDA' },
  '6:6': { label: 'SCTXD', desc: 'IC2 Sub-CPU 同步 MOSI' },
  '6:7': { label: 'SCTRG', desc: 'IC2 Sub-CPU 请求 REQ' },
  '7:0': { label: 'RTC_SCL', desc: 'IC6 RX8130CE I2C SCL' },
  '8:0': { label: 'CODEC_CLK', desc: 'IC25 TLV320AIC3105 I2C SCL' },
  '8:1': { label: 'CODEC_DATA', desc: 'IC25 TLV320AIC3105 I2C SDA' },
  '12:0': { label: 'ANOISE', desc: 'A 频段噪声静噪' },
  '12:1': { label: 'BNOISE', desc: 'B 频段噪声静噪' },
  '12:5': { label: 'CK', desc: 'IC37/IC38 SN74HC595 移位时钟' },
  '12:6': { label: 'DATA', desc: 'IC37/IC38 SN74HC595 串行数据' },
  '15:5': { label: 'BLED', desc: 'DS7 接收指示灯（绿），高电平有效' },
  '16:0': { label: 'TXLED', desc: 'DS7 发射指示灯（红），高电平有效' },
  '16:1': { label: 'SCACK', desc: 'IC2 Sub-CPU 应答 ACK' },
  '16:6': { label: 'SCRXD', desc: 'IC2 Sub-CPU 同步 MISO' },
  '16:7': { label: 'KEY_LIGHT', desc: '按键背光控制' },
  '18:3': { label: 'LIOSTB', desc: 'IC37/IC38 SN74HC595 锁存' },
}

export const IRQ_VECTOR_HINTS: Record<number, HardwareHint> = {
  29: { label: 'CMT1 提示音', desc: '比较匹配驱动 DMA 向 DAC 送样' },
  44: { label: 'SDHI 传输请求', desc: 'SD 卡数据传输，触发 DMAC2' },
  58: { label: 'SCI0 接收', desc: '串口 0 接收数据，外接设备待确认' },
  60: { label: 'SCI1 DSP 接收', desc: '接收 DSP 返回的帧数据' },
  62: { label: 'SCI2 GPS 接收', desc: '接收 GPS 模块数据' },
  63: { label: 'SCI2 GPS 发送', desc: '发送数据寄存器空，可写入下一字节' },
  64: { label: 'IRQ0 实时时钟', desc: 'RTC 外部中断请求' },
  67: { label: 'IRQ3 外部中断', desc: '调用已注册的回调，信号来源待确认' },
  86: { label: 'SCI6 接收', desc: '读取接收数据寄存器并写入缓冲区' },
  87: { label: 'SCI6 发送', desc: '发送数据寄存器空，可写入下一字节' },
  94: { label: 'USB 中断', desc: '根据 USB 控制器状态分派事件' },
  110: { label: 'GROUPBL0 组中断', desc: '读取组状态，按请求位分派多个中断源' },
  122: { label: 'DMAC2 传输完成', desc: 'SDHI 数据块传输完成' },
  135: { label: 'TPU1 比较 B', desc: '处理后更新 TGRB 比较值' },
  138: { label: 'TPU2 比较 A', desc: 'Sub-CPU 握手超时计时，可轮询请求标志' },
  139: { label: 'TPU2 比较 B', desc: '与比较 A 共用处理入口' },
  142: { label: 'TPU3 比较 A', desc: '辅助定时器通道 A' },
  143: { label: 'TPU3 比较 B', desc: '辅助定时器通道 B' },
  144: { label: 'TPU1 毫秒计时', desc: '比较 A 约每 1 ms 更新一次固件计数器' },
  146: { label: '电压采样中断', desc: '电池与外部供电采样' },
  160: { label: 'TPU4 周期计时', desc: '比较 A 周期为 10 ms' },
  164: { label: 'TPU5 调度 tick', desc: 'RTOS 调度节拍，周期随比较值变化' },
}
