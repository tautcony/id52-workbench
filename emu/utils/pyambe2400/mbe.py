"""MBE parameter state, spectral amplitude enhancement, and speech synthesis (ported from mbelib.c)."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Optional, Sequence

from .const import WS

MBELIB_VERSION = "1.3.0"
FRAME_SAMPLES = 160
MAX_HARMONICS = 56


def _default_psil() -> list[float]:
    half_pi = math.pi / 2.0
    return [half_pi] * (MAX_HARMONICS + 1)


@dataclass
class MbeParms:
    """MBE vocoder frame parameters (matches C `struct mbe_parameters`)."""

    w0: float = 0.09378
    L: int = 30
    K: int = 10
    Vl: list[int] = field(default_factory=lambda: [0] * (MAX_HARMONICS + 1))
    Ml: list[float] = field(default_factory=lambda: [0.0] * (MAX_HARMONICS + 1))
    log2Ml: list[float] = field(default_factory=lambda: [0.0] * (MAX_HARMONICS + 1))
    PHIl: list[float] = field(default_factory=lambda: [0.0] * (MAX_HARMONICS + 1))
    PSIl: list[float] = field(default_factory=_default_psil)
    gamma: float = 0.0
    un: int = 0
    repeat: int = 0


def move_mbe_parms(cur_mp: MbeParms, prev_mp: MbeParms) -> None:
    """Copy parameters from `cur_mp` to `prev_mp` (matches `mbe_moveMbeParms`)."""
    prev_mp.w0 = cur_mp.w0
    prev_mp.L = cur_mp.L
    prev_mp.K = cur_mp.K
    prev_mp.gamma = cur_mp.gamma
    prev_mp.repeat = cur_mp.repeat
    prev_mp.Ml[:] = cur_mp.Ml
    prev_mp.Vl[:] = cur_mp.Vl
    prev_mp.log2Ml[:] = cur_mp.log2Ml
    prev_mp.PHIl[:] = cur_mp.PHIl
    prev_mp.PSIl[:] = cur_mp.PSIl


def use_last_mbe_parms(cur_mp: MbeParms, prev_mp: MbeParms) -> None:
    """Copy parameters from `prev_mp` to `cur_mp` (matches `mbe_useLastMbeParms`)."""
    move_mbe_parms(prev_mp, cur_mp)


def init_mbe_parms(
    cur_mp: MbeParms, prev_mp: MbeParms, prev_mp_enhanced: MbeParms
) -> None:
    """Reset all three MBE parameter states to defaults (matches `mbe_initMbeParms`)."""
    prev_mp.w0 = 0.09378
    prev_mp.L = 30
    prev_mp.K = 10
    prev_mp.gamma = 0.0
    half_pi = math.pi / 2.0
    for l in range(MAX_HARMONICS + 1):
        prev_mp.Ml[l] = 0.0
        prev_mp.Vl[l] = 0
        prev_mp.log2Ml[l] = 0.0
        prev_mp.PHIl[l] = 0.0
        prev_mp.PSIl[l] = half_pi
    prev_mp.repeat = 0
    move_mbe_parms(prev_mp, cur_mp)
    move_mbe_parms(prev_mp, prev_mp_enhanced)


def spectral_amp_enhance(cur_mp: MbeParms) -> None:
    """Apply spectral amplitude enhancement in-place (matches `mbe_spectralAmpEnhance`)."""
    L = cur_mp.L
    w0 = cur_mp.w0
    Ml = cur_mp.Ml

    rm0 = 0.0
    rm1 = 0.0
    for l in range(1, L + 1):
        m2 = Ml[l] * Ml[l]
        rm0 += m2
        rm1 += m2 * math.cos(w0 * l)

    r2m0 = rm0 * rm0
    r2m1 = rm1 * rm1

    for l in range(1, L + 1):
        if Ml[l] != 0.0:
            denom = w0 * rm0 * (r2m0 - r2m1)
            if denom > 0.0:
                num = 0.96 * math.pi * ((r2m0 + r2m1) - (2.0 * rm0 * rm1 * math.cos(w0 * l)))
                ratio = num / denom
                wl = math.sqrt(abs(Ml[l])) * (ratio ** 0.25) if ratio > 0.0 else 0.0
            else:
                wl = 1.0

            if (8 * l) <= L:
                pass
            elif wl > 1.2:
                Ml[l] = 1.2 * Ml[l]
            elif wl < 0.5:
                Ml[l] = 0.5 * Ml[l]
            else:
                Ml[l] = wl * Ml[l]

    total = 0.0
    for l in range(1, L + 1):
        m = abs(Ml[l])
        total += m * m

    gamma = 1.0 if total == 0.0 else math.sqrt(rm0 / total)
    for l in range(1, L + 1):
        Ml[l] = gamma * Ml[l]


def synthesize_silence_f() -> list[float]:
    """Return 160 float silence samples (20 ms @ 8 kHz)."""
    return [0.0] * FRAME_SAMPLES


def synthesize_silence() -> list[int]:
    """Return 160 int16 silence samples (20 ms @ 8 kHz)."""
    return [0] * FRAME_SAMPLES


def float_to_short(float_buf: Sequence[float]) -> list[int]:
    """Convert 160 float audio samples to 16-bit signed PCM (matches `mbe_floattoshort`)."""
    out = [0] * FRAME_SAMPLES
    for i in range(FRAME_SAMPLES):
        audio = 7.0 * float_buf[i]
        if audio > 32760.0:
            audio = 32760.0
        elif audio < -32760.0:
            audio = -32760.0
        out[i] = int(audio)
    return out


def synthesize_speech_f(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> list[float]:
    """Synthesize 160 float PCM samples (20 ms @ 8 kHz) from current and previous MBE parameters."""
    rand_fn = rng.random if rng is not None else random.random
    two_pi = 2.0 * math.pi
    pi = math.pi
    cos = math.cos
    ws = WS
    N = FRAME_SAMPLES

    def rand_phase() -> float:
        return rand_fn() * two_pi - pi

    uvthreshold = (2700.0 * pi) / 4000.0
    uvsine = 1.3591409 * math.e
    uvrand = 2.0

    if uvquality < 1 or uvquality > 64:
        uvquality = 3

    if uvquality == 1:
        loguvquality = 1.0 / math.e
    else:
        loguvquality = math.log(uvquality) / uvquality

    uvstep = 1.0 / uvquality
    qfactor = loguvquality
    uvoffset = (uvstep * (uvquality - 1)) / 2.0

    num_uv = 0
    for l in range(1, cur_mp.L + 1):
        if cur_mp.Vl[l] == 0:
            num_uv += 1

    cw0 = cur_mp.w0
    pw0 = prev_mp.w0

    aout_buf = [0.0] * N

    if cur_mp.L > prev_mp.L:
        maxl = cur_mp.L
        for l in range(prev_mp.L + 1, maxl + 1):
            prev_mp.Ml[l] = 0.0
            prev_mp.Vl[l] = 1
    else:
        maxl = prev_mp.L
        for l in range(cur_mp.L + 1, maxl + 1):
            cur_mp.Ml[l] = 0.0
            cur_mp.Vl[l] = 1

    # Update phases (eq. 139, 140)
    l_quarter = cur_mp.L // 4
    w0_avg_half_n = (pw0 + cw0) * (N / 2.0)
    for l in range(1, MAX_HARMONICS + 1):
        cur_mp.PSIl[l] = prev_mp.PSIl[l] + w0_avg_half_n * l
        if l <= l_quarter:
            cur_mp.PHIl[l] = cur_mp.PSIl[l]
        else:
            cur_mp.PHIl[l] = cur_mp.PSIl[l] + ((num_uv * rand_phase()) / cur_mp.L)

    uv_scale = uvsine * qfactor

    for l in range(1, maxl + 1):
        cw0l = cw0 * l
        pw0l = pw0 * l
        cur_v = cur_mp.Vl[l]
        prev_v = prev_mp.Vl[l]
        cur_m = cur_mp.Ml[l]
        prev_m = prev_mp.Ml[l]

        if cur_v == 0 and prev_v == 1:
            rphase = [rand_phase() for _ in range(uvquality)]
            prev_phi = prev_mp.PHIl[l]
            freqs_c = [cw0 * (l + i * uvstep - uvoffset) for i in range(uvquality)]
            high_c = cw0l > uvthreshold
            high_c_gain = (cw0l - uvthreshold) * uvrand
            c3_gain = uv_scale * cur_m
            for n in range(N):
                c1 = ws[n + N] * prev_m * cos(pw0l * n + prev_phi)
                c3 = 0.0
                for i in range(uvquality):
                    c3 += cos(freqs_c[i] * n + rphase[i])
                    if high_c:
                        c3 += high_c_gain * rand_fn()
                aout_buf[n] += c1 + c3 * c3_gain * ws[n]

        elif cur_v == 1 and prev_v == 0:
            rphase = [rand_phase() for _ in range(uvquality)]
            cur_phi = cur_mp.PHIl[l]
            freqs_p = [pw0 * (l + i * uvstep - uvoffset) for i in range(uvquality)]
            high_p = pw0l > uvthreshold
            high_p_gain = (pw0l - uvthreshold) * uvrand
            c3_gain = uv_scale * prev_m
            for n in range(N):
                c1 = ws[n] * cur_m * cos(cw0l * (n - N) + cur_phi)
                c3 = 0.0
                for i in range(uvquality):
                    c3 += cos(freqs_p[i] * n + rphase[i])
                    if high_p:
                        c3 += high_p_gain * rand_fn()
                aout_buf[n] += c1 + c3 * c3_gain * ws[n + N]

        elif cur_v == 1 or prev_v == 1:
            prev_phi = prev_mp.PHIl[l]
            cur_phi = cur_mp.PHIl[l]
            for n in range(N):
                c1 = ws[n + N] * prev_m * cos(pw0l * n + prev_phi)
                c2 = ws[n] * cur_m * cos(cw0l * (n - N) + cur_phi)
                aout_buf[n] += c1 + c2

        else:
            rphase = [rand_phase() for _ in range(uvquality)]
            rphase2 = [rand_phase() for _ in range(uvquality)]
            freqs_p = [pw0 * (l + i * uvstep - uvoffset) for i in range(uvquality)]
            freqs_c = [cw0 * (l + i * uvstep - uvoffset) for i in range(uvquality)]
            high_p = pw0l > uvthreshold
            high_c = cw0l > uvthreshold
            high_p_gain = (pw0l - uvthreshold) * uvrand
            high_c_gain = (cw0l - uvthreshold) * uvrand
            c3_gain = uv_scale * prev_m
            c4_gain = uv_scale * cur_m
            for n in range(N):
                c3 = 0.0
                for i in range(uvquality):
                    c3 += cos(freqs_p[i] * n + rphase[i])
                    if high_p:
                        c3 += high_p_gain * rand_fn()
                c4 = 0.0
                for i in range(uvquality):
                    c4 += cos(freqs_c[i] * n + rphase2[i])
                    if high_c:
                        c4 += high_c_gain * rand_fn()
                aout_buf[n] += c3 * c3_gain * ws[n + N] + c4 * c4_gain * ws[n]

    return aout_buf


def synthesize_speech(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> list[int]:
    """Synthesize 160 int16 PCM samples (20 ms @ 8 kHz)."""
    float_buf = synthesize_speech_f(cur_mp, prev_mp, uvquality=uvquality, rng=rng)
    return float_to_short(float_buf)
