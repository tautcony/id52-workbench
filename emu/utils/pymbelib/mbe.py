"""MBE vocoder parameter state, spectral amplitude enhancement, and synthesis."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import math
import random

from .const import WS

MBELIB_VERSION = "1.3.0"
FRAME_SAMPLES = 160
MAX_HARMONICS = 56

_STATE_LEN = MAX_HARMONICS + 1
_DEFAULT_W0 = 0.09378
_DEFAULT_HARMONICS = 30
_DEFAULT_K = 10
_HALF_PI = math.pi / 2.0
_TWO_PI = 2.0 * math.pi

_ENHANCE_PI_SCALE = 0.96 * math.pi

_PCM_SCALE = 7.0
_PCM_LIMIT = 32760.0

_WS_CUR: tuple[float, ...] = tuple(WS[:FRAME_SAMPLES])
_WS_PREV: tuple[float, ...] = tuple(WS[FRAME_SAMPLES : FRAME_SAMPLES * 2])
_WS_START = 56
_WS_MID = 105


def _zeros_int() -> list[int]:
    return [0] * _STATE_LEN


def _zeros_float() -> list[float]:
    return [0.0] * _STATE_LEN


def _default_psil() -> list[float]:
    return [_HALF_PI] * _STATE_LEN


@dataclass(slots=True)
class MbeParms:
    """Mutable MBE vocoder frame parameter state (1-indexed harmonics 1..L)."""

    w0: float = _DEFAULT_W0
    L: int = _DEFAULT_HARMONICS
    K: int = _DEFAULT_K
    Vl: list[int] = field(default_factory=_zeros_int)
    Ml: list[float] = field(default_factory=_zeros_float)
    log2Ml: list[float] = field(default_factory=_zeros_float)
    PHIl: list[float] = field(default_factory=_zeros_float)
    PSIl: list[float] = field(default_factory=_default_psil)
    gamma: float = 0.0
    un: int = 0
    repeat: int = 0

    def reset(self) -> None:
        """Reset all harmonic parameters to initial vocoder defaults."""
        self.w0 = _DEFAULT_W0
        self.L = _DEFAULT_HARMONICS
        self.K = _DEFAULT_K
        self.gamma = 0.0
        self.repeat = 0
        self.Ml[:] = [0.0] * _STATE_LEN
        self.Vl[:] = [0] * _STATE_LEN
        self.log2Ml[:] = [0.0] * _STATE_LEN
        self.PHIl[:] = [0.0] * _STATE_LEN
        self.PSIl[:] = [_HALF_PI] * _STATE_LEN

    def copy_from(self, other: MbeParms) -> None:
        """Copy all frame parameters from `other` into this instance in-place."""
        self.w0 = other.w0
        self.L = other.L
        self.K = other.K
        self.gamma = other.gamma
        self.repeat = other.repeat
        self.Ml[:] = other.Ml
        self.Vl[:] = other.Vl
        self.log2Ml[:] = other.log2Ml
        self.PHIl[:] = other.PHIl
        self.PSIl[:] = other.PSIl


def move_mbe_parms(cur_mp: MbeParms, prev_mp: MbeParms) -> None:
    """Copy vocoder parameters from ``cur_mp`` into ``prev_mp`` in-place.

    Args:
        cur_mp: Source parameter state (current frame).
        prev_mp: Destination parameter state (previous frame).
    """
    prev_mp.copy_from(cur_mp)


def use_last_mbe_parms(cur_mp: MbeParms, prev_mp: MbeParms) -> None:
    """Restore vocoder parameters from ``prev_mp`` into ``cur_mp`` in-place.

    Used during frame repetition / error concealment when the current frame is
    invalid or exceeds the codec's ECC error threshold.

    Args:
        cur_mp: Destination parameter state (current frame).
        prev_mp: Source parameter state (previous frame).
    """
    cur_mp.copy_from(prev_mp)


def init_mbe_parms(
    cur_mp: MbeParms, prev_mp: MbeParms, prev_mp_enhanced: MbeParms
) -> None:
    """Reset all three MBE parameter state buffers to initial vocoder defaults.

    Args:
        cur_mp: Current frame parameter state.
        prev_mp: Previous raw frame parameter state.
        prev_mp_enhanced: Previous enhanced frame parameter state.
    """
    prev_mp.reset()
    cur_mp.copy_from(prev_mp)
    prev_mp_enhanced.copy_from(prev_mp)


def spectral_amp_enhance(cur_mp: MbeParms) -> None:
    """Apply MBE spectral amplitude enhancement to ``cur_mp.Ml`` in-place.

    Weights higher harmonics based on the smoothed spectral envelope while
    rescaling the entire frame to preserve total harmonic energy.

    Args:
        cur_mp: Frame parameter state whose ``Ml[1..L]`` entries are updated.
    """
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
    inv_denom = (_ENHANCE_PI_SCALE / denom) if denom > 0.0 else 0.0

    for l in range(1, L + 1):
        ml = Ml[l]
        if ml == 0.0 or (8 * l) <= L:
            continue
        if inv_denom > 0.0:
            ratio = (num_base - num_scale * cos_vals[l]) * inv_denom
            wl = sqrt(abs(ml)) * (ratio ** 0.25) if ratio > 0.0 else 0.0
        else:
            wl = 1.0
        Ml[l] = min(1.2, max(0.5, wl)) * ml

    total = sum(Ml[l] * Ml[l] for l in range(1, L + 1))
    if total != 0.0:
        gamma = sqrt(rm0 / total)
        for l in range(1, L + 1):
            Ml[l] *= gamma


def synthesize_silence_f() -> list[float]:
    """Return 160 float silence samples (20 ms @ 8 kHz)."""
    return [0.0] * FRAME_SAMPLES


def synthesize_silence() -> list[int]:
    """Return 160 signed 16-bit PCM silence samples (20 ms @ 8 kHz)."""
    return [0] * FRAME_SAMPLES


def float_to_short(float_buf: Sequence[float]) -> list[int]:
    """Scale and clamp 160 float audio samples into signed 16-bit PCM.

    Matches ``mbe_floattoshort`` in C ``mbelib`` (scale factor ``7.0``,
    clamped to ``[-32760, 32760]``).

    Args:
        float_buf: Sequence containing at least 160 float samples.

    Returns:
        List of 160 integer PCM samples in ``[-32760, 32760]``.
    """
    limit = _PCM_LIMIT
    scale = _PCM_SCALE
    return [
        32760
        if (audio := scale * x) > limit
        else (-32760 if audio < -limit else int(audio))
        for x in float_buf[:FRAME_SAMPLES]
    ]


def _update_harmonic_phases(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    num_uv: int,
    rand_fn: Callable[[], float],
) -> None:
    """Advance continuous harmonic phases PSIl and randomized unvoiced PHIl."""
    l_quarter = cur_mp.L // 4
    w0_avg_half_n = (prev_mp.w0 + cur_mp.w0) * (FRAME_SAMPLES / 2.0)
    uv_phase_scale = num_uv / cur_mp.L
    cur_psi = cur_mp.PSIl
    prev_psi = prev_mp.PSIl
    cur_phi = cur_mp.PHIl
    two_pi = _TWO_PI
    pi = math.pi

    for l in range(1, MAX_HARMONICS + 1):
        psi = prev_psi[l] + w0_avg_half_n * l
        cur_psi[l] = psi
        if l <= l_quarter:
            cur_phi[l] = psi
        else:
            cur_phi[l] = psi + uv_phase_scale * (rand_fn() * two_pi - pi)


def _add_voiced_single(
    aout_buf: list[float],
    ws: tuple[float, ...],
    amp: float,
    w: float,
    phi0: float,
) -> None:
    """Accumulate `ws[n] * amp * cos(w * n + phi0)` over the non-zero window region."""
    cos = math.cos
    if ws is _WS_CUR:
        p = phi0 + _WS_START * w
        c0 = amp * cos(p)
        c1 = amp * cos(p + w)
        k = 2.0 * cos(w)
        for n in range(_WS_START, _WS_MID):
            aout_buf[n] += ws[n] * c0
            c0, c1 = c1, k * c1 - c0
        for n in range(_WS_MID, FRAME_SAMPLES):
            aout_buf[n] += c0
            c0, c1 = c1, k * c1 - c0
    else:
        c0 = amp * cos(phi0)
        c1 = amp * cos(phi0 + w)
        k = 2.0 * cos(w)
        for n in range(_WS_START):
            aout_buf[n] += c0
            c0, c1 = c1, k * c1 - c0
        for n in range(_WS_START, _WS_MID):
            aout_buf[n] += ws[n] * c0
            c0, c1 = c1, k * c1 - c0


def _add_voiced_pair(
    aout_buf: list[float],
    prev_m: float,
    pw0l: float,
    prev_phi: float,
    cur_m: float,
    cw0l: float,
    cur_phi0: float,
) -> None:
    """Accumulate overlapping previous and current voiced harmonics over active regions."""
    cos = math.cos
    p0 = prev_m * cos(prev_phi)
    p1 = prev_m * cos(prev_phi + pw0l)
    kp = 2.0 * cos(pw0l)
    for n in range(_WS_START):
        aout_buf[n] += p0
        p0, p1 = p1, kp * p1 - p0
    cp = cur_phi0 + _WS_START * cw0l
    c0 = cur_m * cos(cp)
    c1 = cur_m * cos(cp + cw0l)
    kc = 2.0 * cos(cw0l)
    ws_prev = _WS_PREV
    ws_cur = _WS_CUR
    for n in range(_WS_START, _WS_MID):
        aout_buf[n] += ws_prev[n] * p0 + ws_cur[n] * c0
        p0, p1 = p1, kp * p1 - p0
        c0, c1 = c1, kc * c1 - c0
    for n in range(_WS_MID, FRAME_SAMPLES):
        aout_buf[n] += c0
        c0, c1 = c1, kc * c1 - c0


_UV_FFT_SIZE = 256
_UV_FFT_HALF = _UV_FFT_SIZE // 2
_UV_BINS_PER_RAD = _UV_FFT_SIZE / _TWO_PI
_UV_BIN_INV_SQRT: tuple[float, ...] = tuple(
    0.0 if n == 0 else (0.5 / math.sqrt(n)) for n in range(_UV_FFT_HALF + 1)
)


def _build_bitrev(n: int) -> tuple[int, ...]:
    bits = n.bit_length() - 1
    return tuple(int(f"{i:0{bits}b}"[::-1], 2) for i in range(n))


_IFFT256_BITREV: tuple[int, ...] = _build_bitrev(_UV_FFT_SIZE)
_IFFT256_STAGES: tuple[tuple[int, tuple[float, ...], tuple[float, ...]], ...] = tuple(
    (
        half,
        tuple(math.cos(math.pi * k / half) for k in range(half)),
        tuple(math.sin(math.pi * k / half) for k in range(half)),
    )
    for half in (1, 2, 4, 8, 16, 32, 64, 128)
)


def _ifft256_inplace(re: list[float], im: list[float]) -> None:
    """Compute an unnormalized 256-point radix-2 complex IFFT in-place."""
    n = _UV_FFT_SIZE
    bitrev = _IFFT256_BITREV
    for i in range(n):
        j = bitrev[i]
        if i < j:
            re[i], re[j] = re[j], re[i]
            im[i], im[j] = im[j], im[i]

    for half, wr_tab, wi_tab in _IFFT256_STAGES:
        step = half * 2
        if half == 1:
            for start in range(0, n, 2):
                tr, ti = re[start + 1], im[start + 1]
                ur, ui = re[start], im[start]
                re[start] = ur + tr
                im[start] = ui + ti
                re[start + 1] = ur - tr
                im[start + 1] = ui - ti
        else:
            for start in range(0, n, step):
                mid = start + half
                for k in range(half):
                    wr = wr_tab[k]
                    wi = wi_tab[k]
                    idx1 = start + k
                    idx2 = mid + k
                    vr = re[idx2]
                    vi = im[idx2]
                    tr = vr * wr - vi * wi
                    ti = vr * wi + vi * wr
                    ur = re[idx1]
                    ui = im[idx1]
                    re[idx1] = ur + tr
                    im[idx1] = ui + ti
                    re[idx2] = ur - tr
                    im[idx2] = ui - ti


def _fill_unvoiced_bins(
    re: list[float],
    im: list[float],
    bands: list[tuple[int, int, float]],
    is_cur: bool,
    rand_fn: Callable[[], float],
) -> None:
    """Populate conjugate-symmetric random-phase unvoiced bins into a packed complex spectrum."""
    cos = math.cos
    sin = math.sin
    two_pi = _TWO_PI
    n = _UV_FFT_SIZE
    if is_cur:
        for a, b, scale in bands:
            for k in range(a, b + 1):
                phi = rand_fn() * two_pi
                xr = scale * cos(phi)
                xi = scale * sin(phi)
                re[k] -= xi
                im[k] += xr
                nk = n - k
                re[nk] += xi
                im[nk] += xr
    else:
        for a, b, scale in bands:
            for k in range(a, b + 1):
                phi = rand_fn() * two_pi
                xr = scale * cos(phi)
                xi = scale * sin(phi)
                re[k] += xr
                im[k] += xi
                nk = n - k
                re[nk] += xr
                im[nk] -= xi


def _synthesize_unvoiced_pair_ifft(
    aout_buf: list[float],
    prev_bands: list[tuple[int, int, float]],
    cur_bands: list[tuple[int, int, float]],
    rand_fn: Callable[[], float],
) -> None:
    """Synthesize both previous and current unvoiced spectra via one 256-point complex IFFT."""
    re = [0.0] * _UV_FFT_SIZE
    im = [0.0] * _UV_FFT_SIZE
    if prev_bands:
        _fill_unvoiced_bins(re, im, prev_bands, False, rand_fn)
    if cur_bands:
        _fill_unvoiced_bins(re, im, cur_bands, True, rand_fn)

    _ifft256_inplace(re, im)

    ws_prev = _WS_PREV
    ws_cur = _WS_CUR
    if prev_bands and cur_bands:
        for n in range(_WS_START):
            aout_buf[n] += re[n]
        for n in range(_WS_START, _WS_MID):
            aout_buf[n] += ws_prev[n] * re[n] + ws_cur[n] * im[n]
        for n in range(_WS_MID, FRAME_SAMPLES):
            aout_buf[n] += im[n]
    elif prev_bands:
        for n in range(_WS_START):
            aout_buf[n] += re[n]
        for n in range(_WS_START, _WS_MID):
            aout_buf[n] += ws_prev[n] * re[n]
    else:
        for n in range(_WS_START, _WS_MID):
            aout_buf[n] += ws_cur[n] * im[n]
        for n in range(_WS_MID, FRAME_SAMPLES):
            aout_buf[n] += im[n]


def synthesize_speech_f(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> list[float]:
    """Synthesize 160 float PCM samples (20 ms @ 8 kHz) from MBE frame parameters.

    Voiced harmonics are synthesized in the time domain with 2nd-order Chebyshev
    oscillators over the active trapezoidal window regions. All unvoiced bands
    from both ``prev_mp`` and ``cur_mp`` are synthesized in the frequency domain
    via a single packed 256-point complex IFFT (TIA-102.BABA style).

    Args:
        cur_mp: Current frame MBE parameter state (updated in-place with new
            harmonic phases ``PSIl``/``PHIl`` and zero-padded up to ``prev_mp.L``
            when ``cur_mp.L < prev_mp.L``).
        prev_mp: Previous frame MBE parameter state (zero-padded up to
            ``cur_mp.L`` when ``cur_mp.L > prev_mp.L``).
        uvquality: Retained for API compatibility with MBE callers (unused by
            the 256-point IFFT unvoiced synthesizer).
        rng: Optional ``random.Random`` instance for deterministic synthesis.

    Returns:
        List of 160 float audio samples.
    """
    del uvquality
    rand_fn = rng.random if rng is not None else random.random

    cur_L = cur_mp.L
    prev_L = prev_mp.L
    cur_Vl = cur_mp.Vl
    prev_Vl = prev_mp.Vl
    cur_Ml = cur_mp.Ml
    prev_Ml = prev_mp.Ml
    cur_PHIl = cur_mp.PHIl
    prev_PHIl = prev_mp.PHIl

    num_uv = sum(1 for l in range(1, cur_L + 1) if cur_Vl[l] == 0)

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

    _update_harmonic_phases(cur_mp, prev_mp, num_uv, rand_fn)

    aout_buf = [0.0] * FRAME_SAMPLES
    cw0 = cur_mp.w0
    pw0 = prev_mp.w0
    bins_per_rad = _UV_BINS_PER_RAD
    inv_sqrt = _UV_BIN_INV_SQRT
    max_bin = _UV_FFT_HALF - 1
    prev_uv_bands: list[tuple[int, int, float]] = []
    cur_uv_bands: list[tuple[int, int, float]] = []

    for l in range(1, maxl + 1):
        cw0l = cw0 * l
        pw0l = pw0 * l
        cur_v = cur_Vl[l]
        prev_v = prev_Vl[l]
        cur_m = cur_Ml[l]
        prev_m = prev_Ml[l]

        if cur_v == 1 and prev_v == 1:
            if prev_m != 0.0 and cur_m != 0.0:
                _add_voiced_pair(
                    aout_buf,
                    prev_m,
                    pw0l,
                    prev_PHIl[l],
                    cur_m,
                    cw0l,
                    cur_PHIl[l] - cw0l * FRAME_SAMPLES,
                )
            elif prev_m != 0.0:
                _add_voiced_single(aout_buf, _WS_PREV, prev_m, pw0l, prev_PHIl[l])
            elif cur_m != 0.0:
                _add_voiced_single(
                    aout_buf,
                    _WS_CUR,
                    cur_m,
                    cw0l,
                    cur_PHIl[l] - cw0l * FRAME_SAMPLES,
                )
        else:
            if prev_v == 1:
                if prev_m != 0.0:
                    _add_voiced_single(aout_buf, _WS_PREV, prev_m, pw0l, prev_PHIl[l])
            elif prev_m != 0.0:
                a = int((l - 0.5) * pw0 * bins_per_rad + 0.5)
                b = int((l + 0.5) * pw0 * bins_per_rad + 0.5)
                if a < 1:
                    a = 1
                elif a > max_bin:
                    a = max_bin
                if b < a:
                    b = a
                elif b > max_bin:
                    b = max_bin
                prev_uv_bands.append((a, b, prev_m * inv_sqrt[b - a + 1]))

            if cur_v == 1:
                if cur_m != 0.0:
                    _add_voiced_single(
                        aout_buf,
                        _WS_CUR,
                        cur_m,
                        cw0l,
                        cur_PHIl[l] - cw0l * FRAME_SAMPLES,
                    )
            elif cur_m != 0.0:
                a = int((l - 0.5) * cw0 * bins_per_rad + 0.5)
                b = int((l + 0.5) * cw0 * bins_per_rad + 0.5)
                if a < 1:
                    a = 1
                elif a > max_bin:
                    a = max_bin
                if b < a:
                    b = a
                elif b > max_bin:
                    b = max_bin
                cur_uv_bands.append((a, b, cur_m * inv_sqrt[b - a + 1]))

    if prev_uv_bands or cur_uv_bands:
        _synthesize_unvoiced_pair_ifft(aout_buf, prev_uv_bands, cur_uv_bands, rand_fn)

    return aout_buf


def synthesize_speech(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> list[int]:
    """Synthesize 160 signed 16-bit PCM samples (20 ms @ 8 kHz).

    Thin wrapper around :func:`synthesize_speech_f` followed by
    :func:`float_to_short`.

    Args:
        cur_mp: Current frame MBE parameter state.
        prev_mp: Previous frame MBE parameter state.
        uvquality: Retained for API compatibility with MBE callers (unused by
            the 256-point IFFT unvoiced synthesizer).
        rng: Optional ``random.Random`` instance for deterministic synthesis.

    Returns:
        List of 160 integer PCM samples clamped to ``[-32760, 32760]``.
    """
    return float_to_short(
        synthesize_speech_f(cur_mp, prev_mp, uvquality=uvquality, rng=rng)
    )
