"""Exercise ID-52 1.27 Voice Recorder through panel keys and inspect its SD WAV."""

import argparse
import io
import struct
import wave

from emu.utils.fatfs import FatVolume
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_session
from tools.analysis.sd_image import make_fat32_image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice-tx", action="store_true")
    args = parser.parse_args()
    out = PROBES / "127/rec"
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
    recording, = volume.list_dir(folder["path"])
    wav = volume.read_file(recording["path"])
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
