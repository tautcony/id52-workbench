"""Compare ID-52 1.27 audio routes, DV reception and USB from one cold boot."""

from emu.hardware.board.audio import DMAC5_BASE, SSICR, SSICR_REN
from emu.hardware.board.keypad_id52 import KeypadMatrix
from tools.analysis.paths import DEFAULT_EEPROM
from tools.analysis.probe_hw import create_session


def main() -> None:
    session = create_session("127", str(DEFAULT_EEPROM), 6500)
    keypad = session.keypad
    assert isinstance(keypad, KeypadMatrix)
    codec = session.codec
    print("IC25 writes", codec.i2c_writes, codec.page0_writes, codec.page1_writes)
    boot = session.save_snapshot()
    for case, status, latch in (("idle", 0, 0x0281), ("PTT", 0x80, 0x52C0), ("speaker_mic", 0x40, 0x12C0)):
        session.load_snapshot(boot)
        if case == "PTT":
            session.begin_hold({"key": case})
        elif case == "speaker_mic":
            session.handle_action(dict(type="accessory", preset=case, mic_ptt=True))
        session._advance_ticks(300)
        assert session.mem.read_u8(0x47665) == status
        assert keypad.tx_led_on() == bool(status)
        assert keypad.audio_switches()["raw"] == latch
        print(case, hex(status), hex(latch), codec.left_input_source, codec.left_dac_gain_db,
              codec.left_adc_gain_db, codec.right_adc_gain_db, session.accessory.mic_route)
        audio = session.audio
        mem = session.mem
        cr = mem.read_u32(SSICR)
        enabled = mem.read_u8(DMAC5_BASE + 0x1C)
        audio.push_mic_samples([1000] * 80)
        before = audio.rx_frames_produced
        sampled = session.save_snapshot()
        session._advance_ticks(10)
        print("native", hex(cr), enabled, audio.rx_frames_produced - before)
        if case == "PTT":
            session.end_hold()
        elif case == "speaker_mic":
            session.handle_action(dict(type="accessory", preset="none"))
        session._advance_ticks(600)
        assert not keypad.tx_led_on() and mem.read_u8(0x47665) == 0
        assert codec.left_input_source == "LINE2"

        # Isolate the initialized DMA path without CPU writes during capture.
        session.load_snapshot(sampled)
        assert session.accessory.mic_ptt == (case == "speaker_mic")
        mem.write_u32(SSICR, cr | SSICR_REN)
        mem.write_u8(DMAC5_BASE + 0x1C, 1)
        audio.tick(10)
        word = 0x0C5A1394 if status else 0x0D160D16
        assert mem.read_bytes(0x7F000, 320) == word.to_bytes(4, "big") * 80
        assert audio.rx_frames_produced - before == 80
        assert mem.read_u32(DMAC5_BASE + 4) == 0x7F140
        print("isolated", hex(word), "80 frames")

    session.load_snapshot(boot)
    session.handle_action(dict(type="usb", connected=True))
    session._advance_ticks(300)
    print("USB", session.usb.diagnostics())

    session.load_snapshot(boot)
    ram = session.mem.ram_low
    assert b"JA1ABC" not in ram and b"HELLO" not in ram
    consumed = session.audio.dsp_frames_consumed
    session.handle_action(dict(type="dsp", my="JA1ABC", message="HELLO", duration_ms=500,
                               ambe_frames=["9e8d3288261a3f61e8"] * 5))
    session._advance_ticks(300)
    assert b"JA1ABC" in ram and b"HELLO" in ram
    assert session.audio.dsp_frames_consumed - consumed == 800
    print("DV", hex(ram.find(b"JA1ABC")), hex(ram.find(b"HELLO")), "800 samples")


if __name__ == "__main__":
    main()
