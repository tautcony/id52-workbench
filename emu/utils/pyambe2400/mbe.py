"""MBE parameter state, spectral amplitude enhancement, and speech synthesis (ported from mbelib.c)."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Callable, Optional, Sequence

from .const import WS

MBELIB_VERSION = "1.3.0"
FRAME_SAMPLES = 160
MAX_HARMONICS = 56

_WS_CUR: tuple[float, ...] = tuple(WS[:FRAME_SAMPLES])
_WS_PREV: tuple[float, ...] = tuple(WS[FRAME_SAMPLES : FRAME_SAMPLES * 2])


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
    n = MAX_HARMONICS + 1
    prev_mp.Ml[:] = [0.0] * n
    prev_mp.Vl[:] = [0] * n
    prev_mp.log2Ml[:] = [0.0] * n
    prev_mp.PHIl[:] = [0.0] * n
    prev_mp.PSIl[:] = [half_pi] * n
    prev_mp.repeat = 0
    move_mbe_parms(prev_mp, cur_mp)
    move_mbe_parms(prev_mp, prev_mp_enhanced)


def spectral_amp_enhance(cur_mp: MbeParms) -> None:
    """Apply spectral amplitude enhancement in-place (matches `mbe_spectralAmpEnhance`)."""
    L = cur_mp.L
    w0 = cur_mp.w0
    Ml = cur_mp.Ml
    cos = math.cos
    sqrt = math.sqrt

    # Chebyshev recurrence for cos(w0 * l), l = 1..L
    cw = cos(w0)
    k_cos = 2.0 * cw
    c_prev = 1.0
    c_curr = cw

    rm0 = 0.0
    rm1 = 0.0
    cos_vals = [0.0] * (L + 1)
    for l in range(1, L + 1):
        cos_vals[l] = c_curr
        ml = Ml[l]
        m2 = ml * ml
        rm0 += m2
        rm1 += m2 * c_curr
        c_prev, c_curr = c_curr, k_cos * c_curr - c_prev

    r2m0 = rm0 * rm0
    r2m1 = rm1 * rm1
    denom = w0 * rm0 * (r2m0 - r2m1)
    num_base = r2m0 + r2m1
    num_scale = 2.0 * rm0 * rm1
    c_pi = 0.96 * math.pi
    denom_pos = denom > 0.0
    inv_denom = (c_pi / denom) if denom_pos else 0.0

    for l in range(1, L + 1):
        ml = Ml[l]
        if ml != 0.0 and (8 * l) > L:
            if denom_pos:
                ratio = (num_base - num_scale * cos_vals[l]) * inv_denom
                wl = sqrt(abs(ml)) * (ratio ** 0.25) if ratio > 0.0 else 0.0
            else:
                wl = 1.0

            if wl > 1.2:
                Ml[l] = 1.2 * ml
            elif wl < 0.5:
                Ml[l] = 0.5 * ml
            else:
                Ml[l] = wl * ml

    total = 0.0
    for l in range(1, L + 1):
        m = Ml[l]
        total += m * m

    if total != 0.0:
        gamma = sqrt(rm0 / total)
        for l in range(1, L + 1):
            Ml[l] *= gamma


def synthesize_silence_f() -> list[float]:
    """Return 160 float silence samples (20 ms @ 8 kHz)."""
    return [0.0] * FRAME_SAMPLES


def synthesize_silence() -> list[int]:
    """Return 160 int16 silence samples (20 ms @ 8 kHz)."""
    return [0] * FRAME_SAMPLES


def float_to_short(float_buf: Sequence[float]) -> list[int]:
    """Convert 160 float audio samples to 16-bit signed PCM (matches `mbe_floattoshort`)."""
    return [
        32760
        if (audio := 7.0 * x) > 32760.0
        else (-32760 if audio < -32760.0 else int(audio))
        for x in float_buf[:FRAME_SAMPLES]
    ]


def _add_voiced_single(
    aout_buf: list[float],
    ws: tuple[float, ...],
    amp: float,
    w: float,
    phi0: float,
) -> None:
    """Accumulate `ws[n] * amp * cos(w * n + phi0)` using a 2nd-order Chebyshev oscillator."""
    cos = math.cos
    c0 = amp * cos(phi0)
    c1 = amp * cos(phi0 + w)
    k = 2.0 * cos(w)
    for n, wn in enumerate(ws):
        aout_buf[n] += wn * c0
        c0, c1 = c1, k * c1 - c0


def _add_unvoiced_band(
    aout_buf: list[float],
    ws: tuple[float, ...],
    gain: float,
    freqs: list[float],
    rphase: list[float],
    high: bool,
    high_gain: float,
    rand_fn: Callable[[], float],
) -> None:
    """Accumulate an unvoiced harmonic band using Chebyshev oscillators."""
    if gain == 0.0 and not high:
        return
    cos = math.cos
    q = len(freqs)
    if q == 3:
        f0, f1, f2 = freqs
        p0, p1, p2 = rphase
        a0, b0, k0 = gain * cos(p0), gain * cos(p0 + f0), 2.0 * cos(f0)
        a1, b1, k1 = gain * cos(p1), gain * cos(p1 + f1), 2.0 * cos(f1)
        a2, b2, k2 = gain * cos(p2), gain * cos(p2 + f2), 2.0 * cos(f2)
        if high:
            hg = high_gain * gain
            for n, wn in enumerate(ws):
                aout_buf[n] += (
                    a0 + a1 + a2 + hg * (rand_fn() + rand_fn() + rand_fn())
                ) * wn
                a0, b0 = b0, k0 * b0 - a0
                a1, b1 = b1, k1 * b1 - a1
                a2, b2 = b2, k2 * b2 - a2
        else:
            for n, wn in enumerate(ws):
                aout_buf[n] += (a0 + a1 + a2) * wn
                a0, b0 = b0, k0 * b0 - a0
                a1, b1 = b1, k1 * b1 - a1
                a2, b2 = b2, k2 * b2 - a2
        return

    c0s = [cos(p) for p in rphase]
    c1s = [cos(p + f) for p, f in zip(rphase, freqs)]
    ks = [2.0 * cos(f) for f in freqs]
    if high:
        for n, wn in enumerate(ws):
            c = 0.0
            for i in range(q):
                c += c0s[i] + high_gain * rand_fn()
                c0s[i], c1s[i] = c1s[i], ks[i] * c1s[i] - c0s[i]
            aout_buf[n] += c * gain * wn
    else:
        for n, wn in enumerate(ws):
            c = 0.0
            for i in range(q):
                c += c0s[i]
                c0s[i], c1s[i] = c1s[i], ks[i] * c1s[i] - c0s[i]
            aout_buf[n] += c * gain * wn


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
    ws_cur = _WS_CUR
    ws_prev = _WS_PREV
    N = FRAME_SAMPLES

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

    cur_L = cur_mp.L
    prev_L = prev_mp.L
    cur_Vl = cur_mp.Vl
    prev_Vl = prev_mp.Vl
    cur_Ml = cur_mp.Ml
    prev_Ml = prev_mp.Ml
    cur_PHIl = cur_mp.PHIl
    prev_PHIl = prev_mp.PHIl
    cur_PSIl = cur_mp.PSIl
    prev_PSIl = prev_mp.PSIl

    num_uv = 0
    for l in range(1, cur_L + 1):
        if cur_Vl[l] == 0:
            num_uv += 1

    cw0 = cur_mp.w0
    pw0 = prev_mp.w0

    aout_buf = [0.0] * N

    if cur_L > prev_L:
        maxl = cur_L
        for l in range(prev_L + 1, maxl + 1):
            prev_Ml[l] = 0.0
            prev_Vl[l] = 1
    else:
        maxl = prev_L
        for l in range(cur_L + 1, maxl + 1):
            cur_Ml[l] = 0.0
            cur_Vl[l] = 1

    # Update phases (eq. 139, 140)
    l_quarter = cur_L // 4
    w0_avg_half_n = (pw0 + cw0) * (N / 2.0)
    uv_phase_scale = num_uv / cur_L
    for l in range(1, MAX_HARMONICS + 1):
        psi = prev_PSIl[l] + w0_avg_half_n * l
        cur_PSIl[l] = psi
        if l <= l_quarter:
            cur_PHIl[l] = psi
        else:
            cur_PHIl[l] = psi + uv_phase_scale * (rand_fn() * two_pi - pi)

    uv_scale = uvsine * qfactor
    uv_offsets = [i * uvstep - uvoffset for i in range(uvquality)]

    for l in range(1, maxl + 1):
        cw0l = cw0 * l
        pw0l = pw0 * l
        cur_v = cur_Vl[l]
        prev_v = prev_Vl[l]
        cur_m = cur_Ml[l]
        prev_m = prev_Ml[l]

        if cur_v == 0 and prev_v == 1:
            rphase = [rand_fn() * two_pi - pi for _ in range(uvquality)]
            if prev_m != 0.0:
                _add_voiced_single(aout_buf, ws_prev, prev_m, pw0l, prev_PHIl[l])
            freqs_c = [cw0 * (l + off) for off in uv_offsets]
            high_c = cw0l > uvthreshold
            _add_unvoiced_band(
                aout_buf,
                ws_cur,
                uv_scale * cur_m,
                freqs_c,
                rphase,
                high_c,
                (cw0l - uvthreshold) * uvrand if high_c else 0.0,
                rand_fn,
            )

        elif cur_v == 1 and prev_v == 0:
            rphase = [rand_fn() * two_pi - pi for _ in range(uvquality)]
            if cur_m != 0.0:
                _add_voiced_single(
                    aout_buf, ws_cur, cur_m, cw0l, cur_PHIl[l] - cw0l * N
                )
            freqs_p = [pw0 * (l + off) for off in uv_offsets]
            high_p = pw0l > uvthreshold
            _add_unvoiced_band(
                aout_buf,
                ws_prev,
                uv_scale * prev_m,
                freqs_p,
                rphase,
                high_p,
                (pw0l - uvthreshold) * uvrand if high_p else 0.0,
                rand_fn,
            )

        elif cur_v == 1 or prev_v == 1:
            if prev_m != 0.0 and cur_m != 0.0:
                prev_phi = prev_PHIl[l]
                cur_phi0 = cur_PHIl[l] - cw0l * N
                p0 = prev_m * cos(prev_phi)
                p1 = prev_m * cos(prev_phi + pw0l)
                kp = 2.0 * cos(pw0l)
                c0 = cur_m * cos(cur_phi0)
                c1 = cur_m * cos(cur_phi0 + cw0l)
                kc = 2.0 * cos(cw0l)
                for n in range(N):
                    aout_buf[n] += ws_prev[n] * p0 + ws_cur[n] * c0
                    p0, p1 = p1, kp * p1 - p0
                    c0, c1 = c1, kc * c1 - c0
            elif prev_m != 0.0:
                _add_voiced_single(aout_buf, ws_prev, prev_m, pw0l, prev_PHIl[l])
            elif cur_m != 0.0:
                _add_voiced_single(
                    aout_buf, ws_cur, cur_m, cw0l, cur_PHIl[l] - cw0l * N
                )

        else:
            rphase = [rand_fn() * two_pi - pi for _ in range(uvquality)]
            rphase2 = [rand_fn() * two_pi - pi for _ in range(uvquality)]
            freqs_p = [pw0 * (l + off) for off in uv_offsets]
            freqs_c = [cw0 * (l + off) for off in uv_offsets]
            high_p = pw0l > uvthreshold
            high_c = cw0l > uvthreshold
            high_p_gain = (pw0l - uvthreshold) * uvrand if high_p else 0.0
            high_c_gain = (cw0l - uvthreshold) * uvrand if high_c else 0.0
            c3_gain = uv_scale * prev_m
            c4_gain = uv_scale * cur_m
            if high_p and high_c:
                # Preserve exact per-sample RNG interleaving order (prev then cur)
                if uvquality == 3:
                    fp0, fp1, fp2 = freqs_p
                    pp0, pp1, pp2 = rphase
                    pa0, pb0, pk0 = cos(pp0), cos(pp0 + fp0), 2.0 * cos(fp0)
                    pa1, pb1, pk1 = cos(pp1), cos(pp1 + fp1), 2.0 * cos(fp1)
                    pa2, pb2, pk2 = cos(pp2), cos(pp2 + fp2), 2.0 * cos(fp2)
                    fc0, fc1, fc2 = freqs_c
                    pc0, pc1, pc2 = rphase2
                    ca0, cb0, ck0 = cos(pc0), cos(pc0 + fc0), 2.0 * cos(fc0)
                    ca1, cb1, ck1 = cos(pc1), cos(pc1 + fc1), 2.0 * cos(fc1)
                    ca2, cb2, ck2 = cos(pc2), cos(pc2 + fc2), 2.0 * cos(fc2)
                    for n in range(N):
                        c3 = pa0 + pa1 + pa2 + high_p_gain * (rand_fn() + rand_fn() + rand_fn())
                        c4 = ca0 + ca1 + ca2 + high_c_gain * (rand_fn() + rand_fn() + rand_fn())
                        aout_buf[n] += c3 * c3_gain * ws_prev[n] + c4 * c4_gain * ws_cur[n]
                        pa0, pb0 = pb0, pk0 * pb0 - pa0
                        pa1, pb1 = pb1, pk1 * pb1 - pa1
                        pa2, pb2 = pb2, pk2 * pb2 - pa2
                        ca0, cb0 = cb0, ck0 * cb0 - ca0
                        ca1, cb1 = cb1, ck1 * cb1 - ca1
                        ca2, cb2 = cb2, ck2 * cb2 - ca2
                else:
                    p0s = [cos(p) for p in rphase]
                    p1s = [cos(p + f) for p, f in zip(rphase, freqs_p)]
                    pks = [2.0 * cos(f) for f in freqs_p]
                    c0s = [cos(p) for p in rphase2]
                    c1s = [cos(p + f) for p, f in zip(rphase2, freqs_c)]
                    cks = [2.0 * cos(f) for f in freqs_c]
                    for n in range(N):
                        c3 = 0.0
                        for i in range(uvquality):
                            c3 += p0s[i] + high_p_gain * rand_fn()
                            p0s[i], p1s[i] = p1s[i], pks[i] * p1s[i] - p0s[i]
                        c4 = 0.0
                        for i in range(uvquality):
                            c4 += c0s[i] + high_c_gain * rand_fn()
                            c0s[i], c1s[i] = c1s[i], cks[i] * c1s[i] - c0s[i]
                        aout_buf[n] += c3 * c3_gain * ws_prev[n] + c4 * c4_gain * ws_cur[n]
            else:
                _add_unvoiced_band(
                    aout_buf, ws_prev, c3_gain, freqs_p, rphase, high_p, high_p_gain, rand_fn
                )
                _add_unvoiced_band(
                    aout_buf, ws_cur, c4_gain, freqs_c, rphase2, high_c, high_c_gain, rand_fn
                )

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
