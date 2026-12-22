"""Virtual audio I/O for the ID-52/ID-50 firmware emulator.

The firmware generates beep and speech PCM in a 4 KiB ring at 0x7E000 and
uses DMAC channel 4 to feed the SSI transmit FIFO, and uses DMAC channel 5
to capture 8 kHz stereo PCM from the SSI receive FIFO (SSIFRDR) into a 4 KiB
ring at 0x7F000.  This module models both sides, mixes optional external DSP
samples and CMT1/DMAC0 beeps, and optionally applies IC25 (TLV320AIC3105)
hardware DAC/ADC gain and mute state.
"""

from __future__ import annotations

import base64
import math
import struct
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from emu.core.memory import MemoryBus

# SSI master with CKDV=MCLK/48 and a 12.288 MHz audio clock:
# 12.288 MHz / 48 / (16-bit stereo) = 8 kHz.
AUDIO_SAMPLE_RATE = 8_000
AUDIO_CHANNELS = 2
AUDIO_BYTES_PER_FRAME = AUDIO_CHANNELS * 2
AUDIO_MAX_PENDING_SECONDS = 2
AUDIO_MAX_PENDING_SAMPLES = AUDIO_SAMPLE_RATE * AUDIO_MAX_PENDING_SECONDS
AUDIO_MAX_PENDING_BYTES = AUDIO_MAX_PENDING_SAMPLES * AUDIO_BYTES_PER_FRAME
AUDIO_SILENCE_TAIL_MS = 64

SSI_BASE = 0x0008A500
SSICR = SSI_BASE + 0x00
SSISR = SSI_BASE + 0x04
SSIFCR = SSI_BASE + 0x10
SSIFSR = SSI_BASE + 0x14
SSIFTDR = SSI_BASE + 0x18
SSIFRDR = SSI_BASE + 0x1C
SSITDMR = SSI_BASE + 0x20

DMAC0_BASE = 0x00082000
DMAC4_BASE = 0x00082100
DMAC5_BASE = 0x00082140

DAC_DADR0 = 0x00088040
DAC_DADR1 = 0x00088042
DAC_DACR = 0x00088044

SSICR_REN = 1 << 0
SSICR_TEN = 1 << 1
SSISR_TUIRQ = 1 << 29
SSISR_TOIRQ = 1 << 28
SSISR_RUIRQ = 1 << 27
SSISR_ROIRQ = 1 << 26
SSIFSR_RDF = 1 << 0
SSIFSR_TDE = 1 << 16
SSI_FRAME = struct.Struct("<HH")

# The key-touch and power-on beeps use CMT1 to pace DMAC0 writes to the
# 12-bit DAC.  The DAC waveform is an 8-sample sine table, so the audible
# tone is one eighth of the CMT compare rate.
CMSTR0 = 0x00088000
CMT1_CMCR = 0x00088008
CMT1_CMCNT = 0x0008800A
CMT1_CMCOR = 0x0008800C
DMRSR0 = 0x00087400
CMT1_VECTOR = 29
CMT_PRESCALERS = {0: 8, 1: 32, 2: 128, 3: 512}
# The firmware selects PLL 240 MHz and PCLKB = ICLK/4 for this board.
PCLKB_HZ = 60_000_000
BEEP_WAVEFORM_SAMPLES = 8
BEEP_AMPLITUDE = 0.18
BEEP_ATTACK_MS = 2


@dataclass
class _DmaChannel:
    source: int = 0
    destination: int = 0
    count: int = 0
    transfer_mode: int = 0
    address_mode: int = 0
    enabled: bool = False

    @property
    def step(self) -> int:
        size = (self.transfer_mode >> 8) & 0x3
        return 1 << size

    @property
    def source_mode(self) -> int:
        return (self.address_mode >> 14) & 0x3

    @property
    def destination_mode(self) -> int:
        return (self.address_mode >> 6) & 0x3

    @property
    def source_repeat_bits(self) -> int:
        return (self.address_mode >> 8) & 0x1F

    @property
    def destination_repeat_bits(self) -> int:
        return self.address_mode & 0x1F

    def advance_source(self) -> None:
        if self.source_mode == 0x2:
            self.source = _advance_with_repeat(self.source, self.source_repeat_bits, self.step)

    def advance_destination(self) -> None:
        if self.destination_mode == 0x2:
            self.destination = _advance_with_repeat(
                self.destination, self.destination_repeat_bits, self.step
            )


def _advance_with_repeat(address: int, repeat_bits: int, step: int) -> int:
    updated = address + step
    if repeat_bits:
        mask = (1 << repeat_bits) - 1
        updated = (address & ~mask) | (updated & mask)
    return updated & 0xFFFFFFFF


def _clamp_s16(value: int) -> int:
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def _scale_u16_sample(value: int, gain: float) -> int:
    if gain == 1.0:
        return value & 0xFFFF
    if gain <= 0.0:
        return 0
    signed = value - 0x10000 if value & 0x8000 else value
    return _clamp_s16(int(round(signed * gain))) & 0xFFFF


def _mix_sample(value: int, extra: int) -> int:
    """Add a signed sample to a packed BE16 sample and saturate."""
    signed = value - 0x10000 if value & 0x8000 else value
    return _clamp_s16(signed + extra) & 0xFFFF


class AudioSink:
    """Model the firmware's SSI/DMAC4 output and SSI/DMAC5 microphone input."""

    def __init__(self, mem: MemoryBus, *, timers=None, icu=None, codec=None, accessory=None) -> None:
        self.mem = mem
        self._timers = timers
        self._icu = icu
        self._codec = codec
        self._accessory = accessory
        self.apply_codec_gain = True
        self.rate = AUDIO_SAMPLE_RATE
        self.channels = AUDIO_CHANNELS
        self.frames_consumed = 0
        self.dsp_frames_consumed = 0
        self.frames_dropped = 0
        self.rx_peak = 0
        self.rx_frames_produced = 0
        self.rx_mic_frames_consumed = 0
        self.rx_frames_dropped = 0
        self._pending = bytearray()
        self._dsp_samples: deque[int] = deque()
        self._rx_samples: deque[tuple[int, int]] = deque()
        self._fraction = 0
        self._rx_fraction = 0

        self._ssi_cr = 0
        self._ssi_sr = 0
        self._ssi_fcr = 0
        self._ssi_fsr = 0
        self._ssi_tdr = 0
        self._ssi_rdr = 0
        self._ssi_tdmr = 0
        self.dmac0 = _DmaChannel()
        self._dma_tx = _DmaChannel()
        self._dma_rx = _DmaChannel()
        self._dac_dadr0 = 0
        self.backlight_dac = 0
        self._dac_dacr = 0

        self._cmstr0 = 0
        self._cmt1_cmcr = 0
        self._cmt1_cmcnt = 0
        self._cmt1_cmcor = 0
        self._dmrsr0 = 0
        self._cmt1_running = False
        self._beep_active = False
        self._beep_phase = 0.0
        self._beep_phase_inc = 0.0
        self._beep_elapsed = 0
        self._beep_attack = 0
        self.beeps_played = 0
        self._stream_started = False
        self._silence_tail = 0
        self._install()

    def attach_codec(self, codec) -> None:
        """Attach an IC25 TLV320AIC3105 codec for DAC/ADC gain and mute linkage."""
        self._codec = codec

    def attach_accessory(self, accessory) -> None:
        """Attach an SP/MIC jack accessory model for speaker/mic route reporting."""
        self._accessory = accessory

    @property
    def pending_bytes(self) -> int:
        return len(self._pending)

    @property
    def rx_pending_frames(self) -> int:
        return len(self._rx_samples)

    @property
    def transmitting(self) -> bool:
        return bool((self._ssi_cr & SSICR_TEN) and self._dma_tx.enabled)

    @property
    def receiving(self) -> bool:
        rx = self._dma_rx
        return bool(self._ssi_cr & SSICR_REN) and rx.enabled and rx.source == SSIFRDR and rx.step == 4

    def push_dsp_samples(self, samples: Sequence[int]) -> None:
        """Queue 8 kHz signed 16-bit mono PCM decoded from an external DSP."""
        if not samples:
            return
        self._dsp_samples.extend(samples)
        excess = len(self._dsp_samples) - AUDIO_MAX_PENDING_SAMPLES
        for _ in range(max(0, excess)):
            self._dsp_samples.popleft()

    def clear_dsp_samples(self) -> None:
        """Discard any queued external DSP speech samples."""
        self._dsp_samples.clear()

    def push_mic_samples(
        self,
        samples: Sequence[int] | Sequence[tuple[int, int]],
        *,
        stereo: bool = False,
    ) -> int:
        """Queue 8 kHz signed 16-bit PCM frames for the SSI RX / DMAC5 input path."""
        if not samples:
            return 0
        added = 0
        if stereo:
            for left_raw, right_raw in cast(Sequence[tuple[int, int]], samples):
                left = _clamp_s16(int(left_raw))
                right = _clamp_s16(int(right_raw))
                self._rx_samples.append((left, right))
                added += 1
        else:
            for sample in cast(Sequence[int], samples):
                val = _clamp_s16(int(sample))
                self._rx_samples.append((val, val))
                added += 1
        excess = len(self._rx_samples) - AUDIO_MAX_PENDING_SAMPLES
        if excess > 0:
            for _ in range(excess):
                self._rx_samples.popleft()
            self.rx_frames_dropped += excess
        return added

    def push_mic_pcm(self, pcm: bytes, *, channels: int = 1) -> int:
        """Queue little-endian signed 16-bit mono or stereo PCM bytes for SSI RX."""
        if channels not in (1, 2):
            raise ValueError("channels 必须为 1 或 2")
        frame_bytes = channels * 2
        usable = (len(pcm) // frame_bytes) * frame_bytes
        if usable <= 0:
            return 0
        if channels == 1:
            samples = [s[0] for s in struct.iter_unpack("<h", pcm[:usable])]
            return self.push_mic_samples(samples, stereo=False)
        pairs = list(struct.iter_unpack("<hh", pcm[:usable]))
        return self.push_mic_samples(pairs, stereo=True)

    def push_mic_tone(
        self,
        frequency_hz: float = 1000.0,
        duration_ms: int = 250,
        *,
        amplitude: float = 0.5,
    ) -> int:
        """Generate an 8 kHz sine wave into the SSI RX microphone input queue."""
        freq = max(20.0, min(float(frequency_hz), self.rate * 0.45))
        dur_ms = max(1, min(int(duration_ms), AUDIO_MAX_PENDING_SECONDS * 1000))
        amp = max(0.0, min(float(amplitude), 1.0))
        n = max(1, int(round(self.rate * dur_ms / 1000.0)))
        step = math.tau * freq / self.rate
        scale = 32767.0 * amp
        samples = [int(round(scale * math.sin(step * i))) for i in range(n)]
        return self.push_mic_samples(samples, stereo=False)

    def clear_mic_samples(self) -> None:
        """Discard any queued microphone input samples."""
        self._rx_samples.clear()

    def configure(
        self,
        *,
        action: str | None = None,
        frequency_hz: float = 1000.0,
        duration_ms: int = 250,
        amplitude: float = 0.5,
        pcm_hex: str | None = None,
        pcm_base64: str | None = None,
        samples: Sequence[int] | None = None,
        channels: int = 1,
        apply_codec_gain: bool | None = None,
    ) -> dict[str, Any]:
        """Host control entry point for injecting microphone audio or tuning gain."""
        if apply_codec_gain is not None:
            self.apply_codec_gain = bool(apply_codec_gain)
        if action == "clear":
            self.clear_mic_samples()
        elif action == "tone":
            self.push_mic_tone(frequency_hz, duration_ms, amplitude=amplitude)
        elif action == "pcm" or pcm_hex is not None or pcm_base64 is not None:
            if pcm_hex is not None:
                raw = bytes.fromhex(str(pcm_hex))
            elif pcm_base64 is not None:
                raw = base64.b64decode(str(pcm_base64))
            else:
                raise ValueError("pcm 动作需要提供 pcm_hex 或 pcm_base64")
            self.push_mic_pcm(raw, channels=int(channels))
        elif samples is not None:
            self.push_mic_samples(samples, stereo=(int(channels) == 2))
        elif action is not None:
            raise ValueError(f"未知音频动作：{action!r}")
        return self.diagnostics()

    def diagnostics(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "rate": self.rate,
            "channels": self.channels,
            "transmitting": self.transmitting,
            "receiving": self.receiving,
            "frames_consumed": self.frames_consumed,
            "dsp_frames_consumed": self.dsp_frames_consumed,
            "frames_dropped": self.frames_dropped,
            "pending_bytes": self.pending_bytes,
            "rx_frames_produced": self.rx_frames_produced,
            "rx_mic_frames_consumed": self.rx_mic_frames_consumed,
            "rx_frames_dropped": self.rx_frames_dropped,
            "rx_pending_frames": self.rx_pending_frames,
            "beeps_played": self.beeps_played,
            "apply_codec_gain": self.apply_codec_gain,
            "ssi_cr": self._ssi_cr,
            "ssi_sr": self._ssi_sr,
            "dmac4_enabled": self._dma_tx.enabled,
            "dmac4_source": self._dma_tx.source,
            "dmac5_enabled": self._dma_rx.enabled,
            "dmac5_destination": self._dma_rx.destination,
        }
        if self._accessory is not None:
            info["speaker_route"] = self._accessory.speaker_route
            info["internal_speaker_muted"] = self._accessory.internal_speaker_muted
            info["mic_route"] = self._accessory.mic_route
        return info

    def tick(self, ticks: int = 1) -> None:
        """Advance the audio clock by ``ticks`` milliseconds for RX and TX."""
        mem = self.mem
        previous_pc, previous_origin = mem.current_pc, mem.access_origin
        mem.current_pc = None
        mem.access_origin = "dma"
        try:
            self._tick_rx(ticks)
            self._tick(ticks)
        finally:
            mem.current_pc = previous_pc
            mem.access_origin = previous_origin

    def _tick_rx(self, ticks: int = 1) -> None:
        if ticks <= 0:
            return
        ssi_ren = bool(self._ssi_cr & SSICR_REN)
        if not ssi_ren:
            self.rx_peak = 0
            self._rx_fraction = 0
            return
        self._rx_fraction += self.rate * ticks
        frames, self._rx_fraction = divmod(self._rx_fraction, 1000)
        if not frames:
            return

        if self._codec is not None and self.apply_codec_gain:
            gain_l, gain_r = self._codec.adc_linear_gains()
        else:
            gain_l = gain_r = 1.0

        rx = self._dma_rx
        rx_samples = self._rx_samples
        produced = 0
        mic_consumed = 0
        for _ in range(frames):
            if rx_samples:
                raw_l, raw_r = rx_samples.popleft()
                mic_consumed += 1
            else:
                raw_l = raw_r = 0
            left = _clamp_s16(int(round(raw_l * gain_l))) if gain_l != 1.0 else raw_l
            right = _clamp_s16(int(round(raw_r * gain_r))) if gain_r != 1.0 else raw_r
            word = ((left & 0xFFFF) << 16) | (right & 0xFFFF)
            if not self.receiving:
                # Model one unread stereo word for CPU-driven reception.
                if self._ssi_fsr & SSIFSR_RDF:
                    self._ssi_sr |= SSISR_ROIRQ
                    self.rx_frames_dropped += 1
                else:
                    self._ssi_rdr = word
                    self._ssi_fsr |= SSIFSR_RDF
                continue
            self._ssi_rdr = word
            self._ssi_fsr &= ~SSIFSR_RDF
            self.rx_peak = max(self.rx_peak, abs(left))
            self.mem.write_u32(rx.destination, word)
            rx.advance_destination()
            produced += 1
            if rx.count > 0:
                rx.count = (rx.count - 1) & 0xFFFFFF
                if rx.count == 0:
                    rx.enabled = False
        if produced:
            self.rx_frames_produced += produced
        if mic_consumed:
            self.rx_mic_frames_consumed += mic_consumed

    def _tick(self, ticks: int = 1) -> None:
        if ticks <= 0:
            return
        ssi_ten = bool(self._ssi_cr & SSICR_TEN)
        if ssi_ten and not self._dma_tx.enabled:
            # The transmitter is running but nothing feeds it.  The real SSI
            # sets TUIRQ once the FIFO drains; the firmware then disables TEN.
            self._ssi_sr |= SSISR_TUIRQ
        speech_active = ssi_ten and self._dma_tx.enabled

        beep_active = self._beep_active
        dsp_active = bool(self._dsp_samples)
        if speech_active or beep_active or dsp_active:
            # Keep a short silence tail after sound stops so short pauses
            # stay continuous, then pause streaming so slow hosts do not
            # starve the browser jitter buffer with endless zero packets.
            self._stream_started = True
            self._silence_tail = AUDIO_SILENCE_TAIL_MS
        elif self._stream_started:
            if self._silence_tail > 0:
                ticks = min(ticks, self._silence_tail)
                self._silence_tail -= ticks
            else:
                self._stream_started = False
        if not self._stream_started:
            self._fraction = 0
            return

        self._fraction += self.rate * ticks
        frames, self._fraction = divmod(self._fraction, 1000)
        if not frames:
            return
        if self._codec is not None and self.apply_codec_gain:
            dac_l, dac_r = self._codec.dac_linear_gains()
        else:
            dac_l = dac_r = 1.0

        captured = bytearray(frames * AUDIO_BYTES_PER_FRAME)
        offset = 0
        tx = self._dma_tx
        dsp_samples = self._dsp_samples
        dsp_consumed = 0
        for _ in range(frames):
            if speech_active:
                word = self.mem.read_u32(tx.source)
                left = _scale_u16_sample((word >> 16) & 0xFFFF, dac_l)
                right = _scale_u16_sample(word & 0xFFFF, dac_r)
                tx.advance_source()
            else:
                left = right = 0
            if dsp_samples:
                dsp_sample = dsp_samples.popleft()
                left = _mix_sample(left, dsp_sample)
                right = _mix_sample(right, dsp_sample)
                dsp_consumed += 1
            if beep_active:
                beep = self._next_beep_sample()
                left = _mix_sample(left, beep)
                right = _mix_sample(right, beep)
            SSI_FRAME.pack_into(captured, offset, left, right)
            offset += AUDIO_BYTES_PER_FRAME
        if speech_active:
            self.frames_consumed += frames
        if dsp_consumed:
            self.dsp_frames_consumed += dsp_consumed
        self._append(captured)

    def _next_beep_sample(self) -> int:
        self._beep_elapsed += 1
        gain = BEEP_AMPLITUDE
        if self._beep_elapsed < self._beep_attack:
            gain *= self._beep_elapsed / self._beep_attack
        sample = int(32767 * gain * math.sin(self._beep_phase))
        self._beep_phase += self._beep_phase_inc
        if self._beep_phase >= math.tau:
            self._beep_phase -= math.tau
        return sample

    def take(self) -> bytes:
        """Return and clear buffered little-endian s16le stereo PCM."""
        if not self._pending:
            return b""
        data = bytes(self._pending)
        self._pending.clear()
        return data

    def _append(self, pcm: bytearray) -> None:
        self._pending.extend(pcm)
        excess = len(self._pending) - AUDIO_MAX_PENDING_BYTES
        if excess <= 0:
            return
        # Drop whole frames from the head, never half a stereo frame.
        drop = ((excess + AUDIO_BYTES_PER_FRAME - 1) // AUDIO_BYTES_PER_FRAME) * AUDIO_BYTES_PER_FRAME
        del self._pending[:drop]
        self.frames_dropped += drop // AUDIO_BYTES_PER_FRAME

    def _on_rdr_read(self, addr: int, size: int, value: int) -> None:
        if self._ssi_fsr & SSIFSR_RDF:
            self._ssi_fsr &= ~SSIFSR_RDF
        elif self._ssi_cr & SSICR_REN:
            self._ssi_sr |= SSISR_RUIRQ

    def _set_ssi_cr(self, value: int) -> None:
        value &= 0xFFFFFFFF
        if not (self._ssi_cr & SSICR_TEN) and (value & SSICR_TEN):
            # Enabling transmission clears the transmit error flags.
            self._ssi_sr &= ~(SSISR_TUIRQ | SSISR_TOIRQ)
        if not (self._ssi_cr & SSICR_REN) and (value & SSICR_REN):
            # Enabling reception clears the receive error flags.
            self._ssi_sr &= ~(SSISR_RUIRQ | SSISR_ROIRQ)
        self._ssi_cr = value

    def _install(self) -> None:
        # SSI control/status/FIFO registers.  The firmware uses both word
        # accesses (SSICR, SSIFCR) and bit operations in the high/low byte.
        self._bind(SSICR, 4, lambda: self._ssi_cr, self._set_ssi_cr)
        self._bind(SSISR, 4, lambda: self._ssi_sr, self._set_ssi_sr)
        self._bind(SSIFCR, 4, lambda: self._ssi_fcr, self._set_ssi_fcr)
        self._bind(SSIFSR, 4, lambda: self._ssi_fsr, lambda value: setattr(self, "_ssi_fsr", value))
        self._bind(SSIFTDR, 4, lambda: self._ssi_tdr, lambda value: setattr(self, "_ssi_tdr", value))
        self.mem.bind_register(SSIFRDR, 4, lambda: self._ssi_rdr, on_read=self._on_rdr_read, name="SSIFRDR")
        self._bind(SSITDMR, 4, lambda: self._ssi_tdmr, lambda value: setattr(self, "_ssi_tdmr", value))

        self._bind_dmac(DMAC0_BASE, self.dmac0, on_change=self._update_beep_state)
        self._bind_dmac(DMAC4_BASE, self._dma_tx)
        self._bind_dmac(DMAC5_BASE, self._dma_rx)
        if self._icu is not None:
            self._icu.on_dma_request(0, self._handle_dmac0_request)
        self._bind(DAC_DADR0, 2, lambda: self._dac_dadr0,
                   lambda value: setattr(self, "_dac_dadr0", value & 0xFFFF))
        self._bind(DAC_DADR1, 2, lambda: self.backlight_dac,
                   lambda value: setattr(self, "backlight_dac", value & 0xFFFF))
        self._bind(DAC_DACR, 1, lambda: self._dac_dacr,
                   lambda value: setattr(self, "_dac_dacr", value & 0xFF))
        if self._timers is not None and self._icu is not None:
            self._timers.on_cmt_start(1, self._on_cmt1_running_changed)
        else:
            self._bind(CMSTR0, 2, lambda: self._cmstr0, self._set_cmstr0)
            self._bind(CMT1_CMCR, 2, lambda: self._cmt1_cmcr,
                       lambda value: setattr(self, "_cmt1_cmcr", value & 0xFFFF))
            self._bind(CMT1_CMCNT, 2, lambda: self._cmt1_cmcnt,
                       lambda value: setattr(self, "_cmt1_cmcnt", value & 0xFFFF))
            self._bind(CMT1_CMCOR, 2, lambda: self._cmt1_cmcor,
                       lambda value: setattr(self, "_cmt1_cmcor", value & 0xFFFF))
            self._bind(DMRSR0, 1, lambda: self._dmrsr0, self._set_dmrsr0)

    def _set_ssi_sr(self, value: int) -> None:
        self._ssi_sr = value & 0xFFFFFFFF

    def _handle_dmac0_request(self) -> bool:
        channel = self.dmac0
        mode = (channel.transfer_mode >> 14) & 3
        size = channel.step
        if not channel.enabled or mode not in (0, 1) or size > 4:
            return False

        mem = self.mem
        previous_pc, previous_origin = mem.current_pc, mem.access_origin
        mem.current_pc = None
        mem.access_origin = "dma"
        try:
            if size == 1:
                mem.write_u8(channel.destination, mem.read_u8(channel.source))
            elif size == 2:
                mem.write_u16(channel.destination, mem.read_u16(channel.source))
            else:
                mem.write_u32(channel.destination, mem.read_u32(channel.source))
        finally:
            mem.current_pc = previous_pc
            mem.access_origin = previous_origin

        channel.advance_source()
        channel.advance_destination()
        if mode == 0:
            channel.count = (channel.count - 1) & 0xFFFFFF
            if channel.count == 0:
                channel.enabled = False
                self._update_beep_state()
        else:
            self._update_beep_state()
        return True

    def _set_ssi_fcr(self, value: int) -> None:
        self._ssi_fcr = value & 0xFFFFFFFF

    def _dmrsr0_value(self) -> int:
        if self._icu is not None:
            return self._icu.dmrsr_value(0)
        return self._dmrsr0

    def _is_beep_hardware_active(self) -> bool:
        return (
            self._cmt1_running
            and self._dmrsr0_value() == CMT1_VECTOR
            and self.dmac0.enabled
            and self.dmac0.destination == DAC_DADR0
            and (self.dmac0.transfer_mode & 0xC000) == 0x4000
        )

    def _update_beep_state(self) -> None:
        active = self._is_beep_hardware_active()
        if active and not self._beep_active:
            if self._timers is not None:
                cmt1 = self._timers.cmt_channel(1)
                self._start_beep(cmcr=cmt1.cmcr, cmcor=cmt1.cmcor)
            else:
                self._start_beep()
        elif not active and self._beep_active:
            self._beep_active = False

    def _on_cmt1_running_changed(self, running: bool) -> None:
        self._cmt1_running = running
        self._update_beep_state()

    def _set_cmstr0(self, value: int) -> None:
        value &= 0xFFFF
        self._cmstr0 = value
        self._cmt1_running = bool(value & 0x2)
        self._update_beep_state()

    def _set_dmrsr0(self, value: int) -> None:
        self._dmrsr0 = value & 0xFF
        self._update_beep_state()

    def _start_beep(self, *, cmcr: int | None = None, cmcor: int | None = None) -> None:
        if cmcor is None:
            cmcor = self._cmt1_cmcor
        if not cmcor:
            return
        if cmcr is None:
            cmcr = self._cmt1_cmcr
        prescaler = CMT_PRESCALERS.get(cmcr & 0x3, 32)
        sample_rate = PCLKB_HZ / prescaler / (cmcor + 1)
        frequency = sample_rate / BEEP_WAVEFORM_SAMPLES
        if frequency <= 0:
            return
        # The host stream is 8 kHz; clamp any out-of-band test value.
        frequency = min(frequency, self.rate * 0.45)
        self._beep_active = True
        self._beep_phase = 0.0
        self._beep_phase_inc = math.tau * frequency / self.rate
        self._beep_elapsed = 0
        self._beep_attack = max(1, int(round(BEEP_ATTACK_MS * self.rate / 1000)))
        self.beeps_played += 1

    def _bind_dmac(self, base: int, channel: _DmaChannel, *, on_change=None) -> None:
        def _set_dest(value: int) -> None:
            channel.destination = value & 0xFFFFFFFF
            if on_change is not None:
                on_change()

        def _set_transfer_mode(value: int) -> None:
            channel.transfer_mode = value & 0xFFFF
            if on_change is not None:
                on_change()

        def _set_enabled(value: int) -> None:
            channel.enabled = bool(value & 0x1)
            if on_change is not None:
                on_change()

        self._bind(base + 0x00, 4, lambda: channel.source,
                   lambda value: setattr(channel, "source", value & 0xFFFFFFFF))
        self._bind(base + 0x04, 4, lambda: channel.destination, _set_dest)
        self._bind(base + 0x08, 4, lambda: channel.count,
                   lambda value: setattr(channel, "count", value & 0xFFFFFFFF))
        self._bind(base + 0x10, 2, lambda: channel.transfer_mode, _set_transfer_mode)
        self._bind(base + 0x13, 1, lambda: 0, lambda value: None)
        self._bind(base + 0x14, 2, lambda: channel.address_mode,
                   lambda value: setattr(channel, "address_mode", value & 0xFFFF))
        self._bind(base + 0x1C, 1, lambda: int(channel.enabled), _set_enabled)

    def _bind(self, base: int, width: int, get, set_) -> None:
        """Bind a big-endian register through the bus register interface."""
        self.mem.bind_register(base, width, get, set_, name=f"audio@{base:08X}")
