"""Tests for the virtual SSI/DMAC audio sink."""

import struct
import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.audio import AUDIO_SAMPLE_RATE, DMAC4_BASE, SSI_BASE, AudioSink
from emu.hardware.onchip.icu import Icu
from emu.hardware.onchip.timers import CYCLES_PER_STEP, TimerUnit


class AudioSinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mem = MemoryBus(b"")
        self.sink = AudioSink(self.mem)
        self.ring = 0x7E000

    def configure_tx(self, *, source: int = 0x7E000) -> None:
        # SSICR: keep the firmware's format bits and enable transmission.
        self.mem.write_u32(SSI_BASE, 0x9C2B2)
        self.mem.write_u32(DMAC4_BASE + 0x00, source)
        self.mem.write_u32(DMAC4_BASE + 0x04, 0x8A518)
        self.mem.write_u32(DMAC4_BASE + 0x08, 0)  # free-running transfer count
        self.mem.write_u16(DMAC4_BASE + 0x10, 0x2201)
        self.mem.write_u16(DMAC4_BASE + 0x14, 0x8C00)
        self.mem.write_u8(DMAC4_BASE + 0x1C, 1)

    def test_consumes_frames_at_ssi_rate_and_streams_s16le(self) -> None:
        self.configure_tx()
        for i in range(8):
            self.mem.write_u32(self.ring + i * 4, (0x1234 + i) << 16 | (0x5678 + i))

        self.sink.tick()
        pcm = self.sink.take()

        self.assertEqual(AUDIO_SAMPLE_RATE, 8_000)
        self.assertEqual(len(pcm), 8 * 4)
        self.assertEqual(
            struct.unpack_from("<HH", pcm, 0),
            (0x1234, 0x5678),
        )
        self.assertEqual(
            struct.unpack_from("<HH", pcm, 28),
            (0x1234 + 7, 0x5678 + 7),
        )
        self.assertEqual(self.mem.read_u32(DMAC4_BASE), self.ring + 8 * 4)
        self.assertEqual(self.sink.frames_consumed, 8)
        self.assertEqual(self.sink.take(), b"")

    def test_source_pointer_wraps_with_the_extended_repeat_area(self) -> None:
        self.configure_tx(source=0x7EFF8)
        self.mem.write_u32(0x7EFF8, 0x11111111)
        self.mem.write_u32(0x7EFFC, 0x22222222)
        for i in range(6):
            self.mem.write_u32(self.ring + i * 4, 0x33330000 + i)

        self.sink.tick()
        pcm = self.sink.take()
        words = struct.unpack("<16H", pcm)

        self.assertEqual(words[0], 0x1111)
        self.assertEqual(words[2], 0x2222)
        self.assertEqual(words[4], 0x3333)
        self.assertEqual(self.mem.read_u32(DMAC4_BASE), 0x7E018)

    def test_underflow_sets_tuirq_and_byte_clear_acknowledges_it(self) -> None:
        self.mem.write_u32(SSI_BASE, 0x9C2B2)
        self.sink.tick()

        self.assertEqual(self.mem.read_u32(0x8A504) & (1 << 29), 1 << 29)
        self.assertEqual(self.mem.read_u8(0x8A504) & 0x20, 0x20)
        self.mem.write_u8(0x8A504, 0)
        self.assertEqual(self.mem.read_u32(0x8A504) & (1 << 29), 0)

    def test_enabling_ten_clears_transmit_error_flags(self) -> None:
        self.mem.write_u32(SSI_BASE, 0x9C2B2)
        self.sink.tick()
        self.assertTrue(self.mem.read_u32(0x8A504) & (1 << 29))
        self.mem.write_u32(SSI_BASE, 0x9C2B0)
        self.mem.write_u32(SSI_BASE, 0x9C2B2)
        self.assertEqual(self.mem.read_u32(0x8A504) & (1 << 29), 0)

    def test_ssi_fifo_control_keeps_ssirst_level_for_firmware_polling(self) -> None:
        self.mem.write_u32(0x8A510, 0x10043)
        self.assertTrue(self.mem.read_u32(0x8A510) & 0x10000)
        self.mem.write_u32(0x8A510, 0x40)
        self.assertFalse(self.mem.read_u32(0x8A510) & 0x10000)

    def start_cmt_beep(self, period: int = 0xBC) -> None:
        self.mem.write_u32(0x82004, 0x88040)  # DMAC0 DMDAR = DAC DADR0
        self.mem.write_u16(0x82010, 0x5101)   # DMAC0 DMTMD = repeat mode
        self.mem.write_u8(0x8201C, 1)         # DMAC0 DMCNT.DTE = 1
        self.mem.write_u16(0x88008, 0x00C1)   # CMT1 CMIE=1, PCLKB/32
        self.mem.write_u16(0x8800C, period)
        self.mem.write_u8(0x87400, 29)        # DMAC0 triggered by CMT1 CMI1
        self.mem.write_u8(0x88001, 0x02)      # start CMT1

    def test_cmt1_beep_is_mixed_without_the_ssi_stream(self) -> None:
        self.start_cmt_beep()
        self.sink.tick()
        pcm = self.sink.take()

        self.assertEqual(self.sink.beeps_played, 1)
        self.assertEqual(len(pcm), 8 * 4)
        self.assertGreater(sum(abs(struct.unpack_from("<h", pcm, i)[0]) for i in range(0, len(pcm), 4)), 0)

    def test_dmac0_mode_switch_ends_the_beep(self) -> None:
        self.start_cmt_beep()
        self.sink.tick()
        self.assertEqual(len(self.sink.take()), 8 * 4)
        self.mem.write_u16(0x82010, 0x1101)   # DMAC0 DMTMD = normal/drain mode
        self.sink.tick()
        self.assertEqual(self.sink.take(), b"\0" * (8 * 4))
        self.sink.tick(80)
        self.sink.take()
        self.sink.tick()
        self.assertEqual(self.sink.take(), b"")

    def test_cmt1_start_without_dmac_trigger_does_not_beep(self) -> None:
        self.mem.write_u32(0x82004, 0x88040)
        self.mem.write_u16(0x82010, 0x5101)
        self.mem.write_u8(0x8201C, 1)
        self.mem.write_u16(0x88008, 0x00C1)
        self.mem.write_u16(0x8800C, 0x00BC)
        self.mem.write_u8(0x88001, 0x02)
        self.sink.tick()
        self.assertEqual(self.sink.take(), b"")

    def test_cmt1_dma_consumes_requests_until_normal_transfer_drains(self) -> None:
        self.mem = MemoryBus(b"")
        icu = Icu()
        icu.install(self.mem)
        steps = 0
        timers = TimerUnit(icu, lambda: steps)
        timers.install(self.mem)
        self.sink = AudioSink(self.mem, timers=timers, icu=icu)
        self.mem.write_u16(self.ring, 0x1234)
        self.mem.write_u32(0x82000, self.ring)
        self.mem.write_u8(0x87203, 1 << 5)
        self.mem.write_u8(0x87305, 1)
        self.start_cmt_beep()

        period_steps = ((0xBC + 1) * 32 + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
        for _ in range(2):
            steps += period_steps
            timers.sync()
            self.assertFalse(icu.is_pending(29))
            self.assertEqual(self.mem.read_u8(0x8201C), 1)
        self.assertEqual(self.mem.read_u16(0x88040), 0x1234)
        self.sink.tick()
        self.assertTrue(any(self.sink.take()))

        self.mem.write_u32(0x82008, 1)
        self.mem.write_u16(0x82010, 0x1101)
        steps += period_steps
        timers.sync()
        self.assertFalse(icu.is_pending(29))
        self.assertEqual(self.mem.read_u8(0x8201C), 0)
        self.assertEqual(self.mem.read_u32(0x82008), 0)

        steps += period_steps
        timers.sync()
        self.assertTrue(icu.is_pending(29))

    def configure_rx(self, *, destination: int = 0x7F000, count: int = 0) -> None:
        # SSICR: keep firmware format bits and enable reception (REN=bit 0).
        self.mem.write_u32(SSI_BASE, 0x9C2B1)
        self.mem.write_u32(0x82140 + 0x00, 0x8A51C)   # DMAC5 DMSAR = SSIFRDR
        self.mem.write_u32(0x82140 + 0x04, destination)
        self.mem.write_u32(0x82140 + 0x08, count)     # 0 = free-running
        self.mem.write_u16(0x82140 + 0x10, 0x2201)    # 32-bit transfer
        self.mem.write_u16(0x82140 + 0x14, 0x008C)    # dest increment, 4 KiB repeat
        self.mem.write_u8(0x82140 + 0x1C, 1)          # DMAC5 DMCNT.DTE = 1

    def test_ssi_rx_dmac5_captures_mic_samples_and_wraps_4k_ring(self) -> None:
        self.configure_rx(destination=0x7FFF8)
        injected = [(1000 + i * 100, -1000 - i * 100) for i in range(8)]
        self.sink.push_mic_samples(injected, stereo=True)

        # RX runs independently even when TX/beep/DSP are completely idle.
        self.sink.tick()

        self.assertEqual(self.sink.rx_frames_produced, 8)
        self.assertEqual(self.sink.rx_mic_frames_consumed, 8)
        self.assertEqual(self.mem.read_u32(0x82140 + 0x04), 0x7F018)
        self.assertEqual(self.mem.read_u32(0x7FFF8), ((1000 & 0xFFFF) << 16) | (-1000 & 0xFFFF))
        self.assertEqual(self.mem.read_u32(0x7FFFC), ((1100 & 0xFFFF) << 16) | (-1100 & 0xFFFF))
        self.assertEqual(self.mem.read_u32(0x7F000), ((1200 & 0xFFFF) << 16) | (-1200 & 0xFFFF))
        self.assertEqual(self.sink.take(), b"")

    def test_cpu_reads_rx_without_dma_and_detects_underflow(self):
        self.mem.write_u32(SSI_BASE, 0x9C2B1)
        self.sink.push_mic_samples([(123, -456)] * 8, stereo=True)
        self.sink.tick()
        self.assertTrue(self.mem.read_u32(SSI_BASE + 0x14) & 1)
        self.assertEqual(self.mem.read_u32(SSI_BASE + 0x1C), (123 << 16) | (-456 & 0xFFFF))
        self.assertFalse(self.mem.read_u32(SSI_BASE + 0x14) & 1)
        self.mem.read_u32(SSI_BASE + 0x1C)
        self.assertTrue(self.mem.read_u32(SSI_BASE + 4) & (1 << 27))

    def test_unrelated_dma_source_does_not_overwrite_ram(self):
        self.configure_rx()
        self.mem.write_u32(0x82140, 0x1234)
        self.mem.write_u32(0x7F000, 123)
        self.sink.tick()
        self.assertEqual(self.mem.read_u32(0x7F000), 123)

    def test_ssi_rx_overflow_sets_roirq_and_ren_reenable_clears_it(self) -> None:
        self.mem.write_u32(SSI_BASE, 0x9C2B1)  # REN=1, DMAC5 disabled
        self.sink.tick()
        self.assertTrue(self.mem.read_u32(0x8A504) & (1 << 26))

        self.mem.write_u32(SSI_BASE, 0x9C2B0)
        self.mem.write_u32(SSI_BASE, 0x9C2B1)
        self.assertFalse(self.mem.read_u32(0x8A504) & (1 << 26))

    def test_ssi_rx_and_tx_respect_codec_adc_and_dac_gain(self) -> None:
        from emu.hardware.board.codec import (
            REG_DAC_POWER,
            REG_LEFT_ADC_PGA,
            REG_LEFT_DAC_VOL,
            REG_LINE1L_LEFT_ADC,
            REG_LINE1R_RIGHT_ADC,
            REG_RIGHT_ADC_PGA,
            REG_RIGHT_DAC_VOL,
            Tlv320Aic3105,
        )

        codec = Tlv320Aic3105()
        codec.write_reg(0, REG_DAC_POWER, 0xC0)
        codec.write_reg(0, REG_LEFT_DAC_VOL, 0x0C)   # -6.0 dB (~0.501x)
        codec.write_reg(0, REG_RIGHT_DAC_VOL, 0x80)  # muted
        codec.write_reg(0, REG_LINE1L_LEFT_ADC, 0x24)
        codec.write_reg(0, REG_LINE1R_RIGHT_ADC, 0x24)
        codec.write_reg(0, REG_LEFT_ADC_PGA, 0x0C)   # +6.0 dB (~1.995x)
        codec.write_reg(0, REG_RIGHT_ADC_PGA, 0x80)  # muted
        codec.i2c_writes = 7
        self.sink.attach_codec(codec)

        # Verify RX ADC gain/mute linkage.
        self.configure_rx(destination=0x7F000)
        self.sink.push_mic_samples([1000] * 8)
        self.sink.tick()
        word = self.mem.read_u32(0x7F000)
        left_rx = (word >> 16) & 0xFFFF
        right_rx = word & 0xFFFF
        self.assertAlmostEqual(left_rx, 1995, delta=3)
        self.assertEqual(right_rx, 0)

        # Verify TX DAC attenuation/mute linkage.
        self.configure_tx(source=0x7E000)
        for i in range(8):
            self.mem.write_u32(0x7E000 + i * 4, (2000 << 16) | 2000)
        self.sink.tick()
        pcm = self.sink.take()
        left_tx, right_tx = struct.unpack_from("<hh", pcm, 0)
        self.assertAlmostEqual(left_tx, 1002, delta=3)
        self.assertEqual(right_tx, 0)


if __name__ == "__main__":
    unittest.main()
