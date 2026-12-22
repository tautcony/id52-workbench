"""Exercise ID-52 1.27 Voice Recorder through panel keys and inspect its SD WAV."""

import argparse
import io
import struct
import wave
from pathlib import Path

from emu.runtime.session import EmuSession
from emu.utils.fatfs import FatVolume
from tools._id52.dat import unpack
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_session
from tools.analysis.sd_image import make_fat32_image


def probe_qso(dat: Path, out: Path, *, after_scope=False):
    """Exercise RX recording with a simulated carrier, without injecting microphone audio."""
    rom, _, dsp, flash = [data for _, data in unpack(dat.read_bytes())[0]]
    sd = make_fat32_image()
    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(),
                         diagnostics=False, sd_image=sd)
    session._advance_ticks(11400)
    # ID-52E 1.27, receiver A. Record the snapshot used by scope and QSO separately.
    def snapshot():
        return tuple(session.mem.read_u8(0x41B18 + off) for off in (0x464, 0x466, 0x467))

    hz = session.rf.tuned[0]
    session.rf.configure([dict(frequency_hz=hz, bandwidth_hz=4000, strength=100)])
    session._advance_ticks(1200)
    print("carrier", hz, snapshot(), flush=True)
    assert session.busy_led_on()
    assert snapshot() == (1, 1, 1), snapshot()
    out.mkdir(parents=True, exist_ok=True)

    def press(key):
        session.handle_action({"type": "key", "key": key, "ticks": 150})
        session._advance_ticks(550)

    if after_scope:
        for key in ("M_CALL", "MENU", "DOWN", "ENT"):
            press(key)
        session._advance_ticks(2200)
        assert session.mem.read_u8(0x3D738) & 7 == 7
        (out / "scope.png").write_bytes(session.render_png())
        press("QUICK")
        session._advance_ticks(1200)
        press("ENT")
        session._advance_ticks(2000)
        assert not session.mem.read_u8(0x3D738) & 4
        assert session.rf.tuned[0] == hz and session.busy_led_on()
        assert snapshot() == (1, 1, 1), snapshot()
        (out / "off.png").write_bytes(session.render_png())
        press("V_MHZ")
        session._advance_ticks(1200)
        assert session.mem.read_u8(0x3D73C) & 0x20
        assert snapshot() == (1, 1, 1), snapshot()

    press("QUICK")
    for _ in range(13):
        press("DOWN")
    (out / "quick.png").write_bytes(session.render_png())
    press("ENT")
    session._advance_ticks(1300)
    (out / "recording.png").write_bytes(session.render_png())
    assert snapshot() == (1, 1, 1), snapshot()
    press("QUICK")
    press("ENT")
    session._advance_ticks(1300)
    volume = FatVolume(sd)
    folder, = volume.list_dir("/ID-52/Voice")
    item, = volume.list_dir(str(folder["path"]))
    data = volume.read_file(str(item["path"]))
    (out / "rx.wav").write_bytes(data)
    with wave.open(io.BytesIO(data)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (8000, 1, 2)
        assert wav.getnframes() > 0
        pcm = wav.readframes(wav.getnframes())
        print(dat, hz, item["path"], wav.getparams(), "nonzero PCM:", any(pcm))
    session.rf.configure([dict(frequency_hz=hz, bandwidth_hz=4000, strength=0)])
    session._advance_ticks(1200)
    print("quiet", snapshot())
    assert not session.busy_led_on()
    assert snapshot() == (0, 0, 0), snapshot()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice-tx", action="store_true")
    parser.add_argument("--qso-dat", type=Path, help="Test RX recording on an ID-52E 1.27 DAT with the default EEPROM")
    parser.add_argument("--out", type=Path, help="Output directory for recordings")
    parser.add_argument("--after-scope", action="store_true", help="Open MR Scope, turn it off and return to VFO before REC")
    args = parser.parse_args()
    if args.after_scope and not args.qso_dat:
        parser.error("--after-scope requires --qso-dat")
    if args.qso_dat:
        if args.voice_tx or not args.out:
            parser.error("--qso-dat requires --out and excludes --voice-tx")
        return probe_qso(args.qso_dat, args.out, after_scope=args.after_scope)
    out = args.out or PROBES / "127/rec"
    out.mkdir(parents=True, exist_ok=True)
    sd = make_fat32_image()
    session = create_session("127", str(DEFAULT_EEPROM), 11400, sd_image=sd)

    def press(key):
        session.begin_hold({"key": key})
        session._advance_ticks(240)
        session.end_hold()
        session._advance_ticks(900)

    def capture(name):
        level = session.mem.read_u8(0x4D9E8)
        display = session.mem.read_u8(0xFF8045)
        frame = session.frame_raw()
        bar = frame[(215 * 320 + 56) * 2:(215 * 320 + 264) * 2]
        (out / f"{name}.png").write_bytes(session.render_png())
        print(name, session.ticks, session.audio.receiving, level, display, bar[:8].hex(), flush=True)
        return level, display, bar

    def verify_playback(wav):
        with wave.open(io.BytesIO(wav), "rb") as stream:
            data = stream.readframes(stream.getnframes())
        gain = 10 ** (-4 / 20)
        expected = b"".join(struct.pack("<h", round(x * gain)) for x, in struct.iter_unpack("<h", data))
        session.audio.take()
        press("ENT")
        pcm = bytearray(session.audio.take())
        for _ in range(100):
            session._advance_ticks(100)
            pcm.extend(session.audio.take())
            if not session.audio.transmitting:
                break
        left = b"".join(pcm[i:i+2] for i in range(0, len(pcm), 4))
        (out / ("tx.raw" if args.voice_tx else "play.raw")).write_bytes(left)
        assert not session.audio.transmitting
        # Find the full WAV inside the stream, allowing extra output before and after it.
        offset = left.find(expected)
        print("playback", len(left) // 2, "frames, match at byte", offset)
        assert offset >= 0 and offset % 2 == 0

    if args.voice_tx:
        for key in "MENU ENT ENT".split():
            press(key)
        session.begin_hold({"key": "PTT"})
        session.audio.push_mic_tone(997, 2000, amplitude=0.1)
        session._advance_ticks(3000)
        capture("tx-record")
        session.end_hold()
        session._advance_ticks(2000)
        capture("tx-saved")
        wav = FatVolume(sd).read_file("/ID-52/VoiceTx/voicetx.wav")
        (out / "tx.wav").write_bytes(wav)
        assert len(wav) > 16000 and any(wav[3200:-3200])
        verify_playback(wav)
        return

    for key in "MENU RIGHT ENT DOWN ENT ENT PTT".split():
        press(key)
    idle = capture("idle")
    assert session.audio.receiving
    session.handle_action(dict(type="audio", action="tone", frequency_hz=997, duration_ms=1600, amplitude=0.15))
    session._advance_ticks(1200)
    tone = capture("tone")
    for _ in range(3):
        session.audio.push_mic_tone(997, 1600, amplitude=0.15)
        session._advance_ticks(1600)
    session._advance_ticks(1800)
    quiet = capture("quiet")
    press("PTT")
    volume = FatVolume(sd)
    folder, = volume.list_dir("/ID-52/VoiceRec")
    recording, = volume.list_dir(str(folder["path"]))
    wav = volume.read_file(str(recording["path"]))
    (out / "recording.wav").write_bytes(wav)
    with wave.open(io.BytesIO(wav), "rb") as stream:
        assert (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) == (8000, 1, 2)
        samples = [x for x, in struct.iter_unpack("<h", stream.readframes(stream.getnframes()))]
    print("WAV", len(samples), max(samples), min(samples))
    assert max(map(abs, samples[:3200])) == max(map(abs, samples[-3200:])) == 0
    assert max(samples) > 10000 and min(samples) < -10000
    assert idle[:2] == quiet[:2] == (0, 0)
    assert 0 < tone[0] == tone[1] <= 30
    assert idle[2] == quiet[2] != tone[2]
    for key in "V_MHZ DOWN ENT ENT".split():
        press(key)
    verify_playback(wav)


if __name__ == "__main__":
    main()
