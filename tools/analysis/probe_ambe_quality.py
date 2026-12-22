"""Compare ID-50 QUICK speech synthesis offline using identical firmware frames."""

import argparse
import importlib
import math
import struct
import subprocess
import sys
import tempfile
import wave
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pymbelib
from pymbelib.core import synth

from emu.hardware.board.ambe import unpack_id50_frame
from tools._id52.runtime import create_directory
from tools.analysis.paths import PROBES
from tools.analysis.probe_hw import create_runtime_session


def capture(root):
    create_directory(Path("50J105.dat"), root)
    session = create_runtime_session(root, 6500)
    frames = []
    decoder = session.dsp._ambe
    decode = decoder.decode_frame

    def record(payload):
        frames.append((session.ticks, session.dsp._speech_words, unpack_id50_frame(payload)))
        return decode(payload)

    with patch.object(decoder, "decode_frame", record):
        session.begin_hold({"key": "QUICK"})
        session._advance_ticks(1500)
        session.end_hold()
        session._advance_ticks(6000)
    return frames


def historical_decoder(tmp, revision, package):
    source = f"{revision}:emu/utils/{package}"
    dest = tmp / f"old_{package}"
    dest.mkdir()
    for name in subprocess.check_output(["git", "ls-tree", "--name-only", source], text=True).splitlines():
        if name.endswith(".py") and not name.startswith("test_"):
            (dest / name).write_bytes(subprocess.check_output(["git", "show", f"{source}/{name}"]))
    return importlib.import_module(dest.name).Ambe2400Decoder


def rms(values):
    return math.sqrt(sum(x * x for x in values) / len(values))


def render(path, frames, decoder):
    state = decoder(uvquality=3, seed=52)
    decode = getattr(state, "decode_data", None) or state.decode_ambe_d
    samples = []
    edges = []
    inner = []
    word = None
    for tick, index, bits in frames:
        if index != word:
            state.reset()
            samples.extend([0] * ((tick - frames[0][0]) * 8 - len(samples)))
        pcm, _ = decode(bits)
        if index == word:
            edges.append(pcm[0] - samples[-1])
            inner.extend(b - a for a, b in zip(pcm, pcm[1:], strict=False))
        samples.extend(pcm)
        word = index
    gain = 1400 / rms(samples)
    matched = [round(x * gain) for x in samples]
    print(path.name, len(edges), f"RMS={rms(samples):.0f} boundary/interior={rms(edges) / rms(inner):.2f}")
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        output.writeframes(struct.pack(f"<{len(matched)}h", *matched))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PROBES / "50J105/ambe-quality")
    output = parser.parse_args().out
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
        tmp = Path(directory)
        frames = capture(tmp / "radio")
        print(len(frames), "frames")
        with patch.object(sys, "path", [str(tmp), *sys.path]):
            for rev, package in [("006d446", "pyambe2400"), ("6bc610a", "pymbelib")]:
                render(output / f"{package}-{rev}.wav", frames, historical_decoder(tmp, rev, package))
        render(output / "pypi.wav", frames, pymbelib.Ambe2400Decoder)
        render(output / "id50.wav", frames, partial(pymbelib.Ambe2400Decoder, phase_correction=False))
        with patch.object(synth, "_PHASE_KERNEL_SCALE", 0):
            render(output / "phase-control.wav", frames, pymbelib.Ambe2400Decoder)


if __name__ == "__main__":
    main()
