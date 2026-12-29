"""Hardware timers for Renesas RX64M/RX71M (CMT0..3, TPUA TPU0..5, CMTW0)."""

from __future__ import annotations

from collections.abc import Callable

from emu.core.memory import MemoryBus

PCLKB_HZ = 60_000_000
STEPS_PER_MS = 60_000
CYCLES_PER_STEP = 1

CMT_PRESCALERS: dict[int, int] = {0: 8, 1: 32, 2: 128, 3: 512}
_CMT_PRESCALE_TUPLE = (8, 32, 128, 512)
_CMT_SHIFT_TUPLE = (3, 5, 7, 9)
_CMT_MASK_TUPLE = (7, 31, 127, 511)
TPU_PRESCALERS: dict[int, int] = {
    0: 1,
    1: 4,
    2: 16,
    3: 64,
    4: 256,
    5: 1024,
    6: 256,
    7: 1024,
}
_TPU_PRESCALE_TUPLE = (1, 4, 16, 64, 256, 1024, 256, 1024)
_TPU_SHIFT_TUPLE = (0, 2, 4, 6, 8, 10, 8, 10)
_TPU_MASK_TUPLE = (0, 3, 15, 63, 255, 1023, 255, 1023)
CMTW_PRESCALERS: dict[int, int] = {0: 8, 1: 32, 2: 128, 3: 512}
_CMTW_PRESCALE_TUPLE = (8, 32, 128, 512)
_CMTW_SHIFT_TUPLE = (3, 5, 7, 9)
_CMTW_MASK_TUPLE = (7, 31, 127, 511)

TPU_VECTORS: dict[int, dict[str, int]] = {
    1: {"A": 144, "B": 135},
    2: {"A": 138, "B": 139},
    3: {"A": 142, "B": 143},
    4: {"A": 160},
    5: {"A": 164},
}


class CmtChannel:
    """One 16-bit Compare Match Timer (CMT) channel."""

    __slots__ = ("ch", "vector", "cmcr", "cmcnt", "cmcor", "running", "rem")

    def __init__(self, ch: int) -> None:
        self.ch = ch
        self.vector = 28 + ch
        self.cmcr = 0
        self.cmcnt = 0
        self.cmcor = 0xFFFF
        self.running = False
        self.rem = 0

    @property
    def prescaler(self) -> int:
        return CMT_PRESCALERS[self.cmcr & 0x3]

    def reset(self) -> None:
        self.cmcr = 0
        self.cmcnt = 0
        self.cmcor = 0xFFFF
        self.running = False
        self.rem = 0

    def advance(self, delta_cycles: int, icu) -> None:
        if not self.running or delta_cycles <= 0:
            return
        idx = self.cmcr & 0x3
        total = self.rem + delta_cycles
        ticks = total >> _CMT_SHIFT_TUPLE[idx]
        self.rem = total & _CMT_MASK_TUPLE[idx]
        if not ticks:
            return

        if self.cmcnt <= self.cmcor:
            dist = (self.cmcor - self.cmcnt) + 1
        else:
            dist = (65536 - self.cmcnt) + self.cmcor + 1

        if ticks < dist:
            self.cmcnt = (self.cmcnt + ticks) & 0xFFFF
            return

        rem_ticks = ticks - dist
        period = self.cmcor + 1
        self.cmcnt = rem_ticks % period
        if self.cmcr & 0x40:
            icu.raise_irq(self.vector)

    def ticks_to_next_irq(self) -> int | None:
        if not self.running or not (self.cmcr & 0x40):
            return None
        if self.cmcnt <= self.cmcor:
            return (self.cmcor - self.cmcnt) + 1
        return (65536 - self.cmcnt) + self.cmcor + 1


class TpuChannel:
    """One 16-bit Timer Pulse Unit (TPUA) channel."""

    __slots__ = (
        "ch",
        "has_cd",
        "_vec_a",
        "_vec_b",
        "tcr",
        "tmdr",
        "tior",
        "tiorl",
        "tier",
        "tsr",
        "tcnt",
        "tgra",
        "tgrb",
        "tgrc",
        "tgrd",
        "running",
        "rem",
    )

    def __init__(self, ch: int) -> None:
        self.ch = ch
        self.has_cd = ch in (0, 3)
        vecs = TPU_VECTORS.get(ch)
        self._vec_a = vecs.get("A", 0) if vecs else 0
        self._vec_b = vecs.get("B", 0) if vecs else 0
        self.tcr = 0
        self.tmdr = 0
        self.tior = 0
        self.tiorl = 0
        self.tier = 0
        self.tsr = 0
        self.tcnt = 0
        self.tgra = 0xFFFF
        self.tgrb = 0xFFFF
        self.tgrc = 0xFFFF
        self.tgrd = 0xFFFF
        self.running = False
        self.rem = 0

    @property
    def prescaler(self) -> int:
        return TPU_PRESCALERS[self.tcr & 0x7]

    @property
    def cclr(self) -> int:
        return (self.tcr >> 5) & 0x7

    def reset(self) -> None:
        self.tcr = 0
        self.tmdr = 0
        self.tior = 0
        self.tiorl = 0
        self.tier = 0
        self.tsr = 0
        self.tcnt = 0
        self.tgra = 0xFFFF
        self.tgrb = 0xFFFF
        self.tgrc = 0xFFFF
        self.tgrd = 0xFFFF
        self.running = False
        self.rem = 0

    def advance(self, delta_cycles: int, icu) -> None:
        if not self.running or delta_cycles <= 0:
            return
        idx = self.tcr & 0x7
        total = self.rem + delta_cycles
        ticks = total >> _TPU_SHIFT_TUPLE[idx]
        self.rem = total & _TPU_MASK_TUPLE[idx]
        if not ticks:
            return

        cclr = (self.tcr >> 5) & 0x7
        old_tcnt = self.tcnt
        matched_a = False
        matched_b = False

        if cclr == 1:
            period = self.tgra + 1
            dist_a = (
                (self.tgra - old_tcnt) + 1
                if old_tcnt <= self.tgra
                else (65536 - old_tcnt) + self.tgra + 1
            )
            if ticks >= dist_a:
                matched_a = True
                rem_ticks = ticks - dist_a
                new_tcnt = rem_ticks % period
                dist_b_first = ((self.tgrb - old_tcnt) & 0xFFFF) or 65536
                if dist_b_first <= dist_a:
                    matched_b = True
                elif self.tgrb <= self.tgra:
                    if rem_ticks >= period or (self.tgrb > 0 and rem_ticks >= self.tgrb):
                        matched_b = True
                self.tcnt = new_tcnt
            else:
                dist_b = ((self.tgrb - old_tcnt) & 0xFFFF) or 65536
                if dist_b <= ticks:
                    matched_b = True
                self.tcnt = (old_tcnt + ticks) & 0xFFFF
        elif cclr == 2:
            period = self.tgrb + 1
            dist_b = (
                (self.tgrb - old_tcnt) + 1
                if old_tcnt <= self.tgrb
                else (65536 - old_tcnt) + self.tgrb + 1
            )
            if ticks >= dist_b:
                matched_b = True
                rem_ticks = ticks - dist_b
                new_tcnt = rem_ticks % period
                dist_a_first = ((self.tgra - old_tcnt) & 0xFFFF) or 65536
                if dist_a_first <= dist_b:
                    matched_a = True
                elif self.tgra <= self.tgrb:
                    if rem_ticks >= period or (self.tgra > 0 and rem_ticks >= self.tgra):
                        matched_a = True
                self.tcnt = new_tcnt
            else:
                dist_a = ((self.tgra - old_tcnt) & 0xFFFF) or 65536
                if dist_a <= ticks:
                    matched_a = True
                self.tcnt = (old_tcnt + ticks) & 0xFFFF
        else:
            dist_a = ((self.tgra - old_tcnt) & 0xFFFF) or 65536
            dist_b = ((self.tgrb - old_tcnt) & 0xFFFF) or 65536
            if dist_a <= ticks:
                matched_a = True
            if dist_b <= ticks:
                matched_b = True
            self.tcnt = (old_tcnt + ticks) & 0xFFFF

        if matched_a:
            self.tsr |= 0x01
            if (self.tier & 0x01) and self._vec_a:
                icu.raise_irq(self._vec_a)
        if matched_b:
            self.tsr |= 0x02
            if (self.tier & 0x02) and self._vec_b:
                icu.raise_irq(self._vec_b)

    def ticks_to_next_irq(self) -> int | None:
        if not self.running:
            return None
        vec_a = self._vec_a
        vec_b = self._vec_b
        if not (vec_a or vec_b):
            return None
        best: int | None = None
        cclr = (self.tcr >> 5) & 0x7
        if (self.tier & 0x01) and vec_a:
            if cclr == 1:
                d = (
                    (self.tgra - self.tcnt) + 1
                    if self.tcnt <= self.tgra
                    else (65536 - self.tcnt) + self.tgra + 1
                )
            else:
                d = ((self.tgra - self.tcnt) & 0xFFFF) or 65536
            best = d if best is None or d < best else best
        if (self.tier & 0x02) and vec_b:
            if cclr == 2:
                d = (
                    (self.tgrb - self.tcnt) + 1
                    if self.tcnt <= self.tgrb
                    else (65536 - self.tcnt) + self.tgrb + 1
                )
            else:
                d = ((self.tgrb - self.tcnt) & 0xFFFF) or 65536
            best = d if best is None or d < best else best
        return best


class CmtwChannel:
    """32-bit Compare Match Timer W (CMTW0) channel."""

    __slots__ = (
        "cmwstr",
        "cmwcr",
        "cmwior",
        "cmwcnt",
        "cmwcor",
        "cmwicr0",
        "cmwicr1",
        "cmwocr0",
        "cmwocr1",
        "rem",
    )

    def __init__(self) -> None:
        self.cmwstr = 0
        self.cmwcr = 0
        self.cmwior = 0
        self.cmwcnt = 0
        self.cmwcor = 0xFFFFFFFF
        self.cmwicr0 = 0
        self.cmwicr1 = 0
        self.cmwocr0 = 0
        self.cmwocr1 = 0
        self.rem = 0

    @property
    def running(self) -> bool:
        return bool(self.cmwstr & 0x01)

    @property
    def prescaler(self) -> int:
        return CMTW_PRESCALERS[self.cmwcr & 0x3]

    def reset(self) -> None:
        self.cmwstr = 0
        self.cmwcr = 0
        self.cmwior = 0
        self.cmwcnt = 0
        self.cmwcor = 0xFFFFFFFF
        self.cmwicr0 = 0
        self.cmwicr1 = 0
        self.cmwocr0 = 0
        self.cmwocr1 = 0
        self.rem = 0

    def advance(self, delta_cycles: int) -> None:
        if not (self.cmwstr & 0x01) or delta_cycles <= 0:
            return
        idx = self.cmwcr & 0x3
        total = self.rem + delta_cycles
        ticks = total >> _CMTW_SHIFT_TUPLE[idx]
        self.rem = total & _CMTW_MASK_TUPLE[idx]
        if ticks:
            self.cmwcnt = (self.cmwcnt + ticks) & 0xFFFFFFFF


class TmrPair:
    """TMR0/1 in the cascaded compare-A mode used by the power monitor."""

    BASE = 0x88200
    VECTOR = 146
    DIVISOR = 1024

    def __init__(self) -> None:
        self.regs = bytearray(12)
        self.rem = 0

    def running(self) -> bool:
        return (self.regs[10] == 0x18 and self.regs[11] == 0x0D
                and self.regs[0] & 0x18 == 0x08)

    def distance(self) -> int:
        compare = self.regs[4] << 8 | self.regs[5]
        count = self.regs[8] << 8 | self.regs[9]
        return ((compare - count) & 0xFFFF) + 1

    def _advance_ticks(self, ticks: int, icu) -> None:
        regs = self.regs
        compare = (regs[4] << 8) | regs[5]
        count = (regs[8] << 8) | regs[9]
        distance = ((compare - count) & 0xFFFF) + 1
        if ticks >= distance:
            count = (ticks - distance) % (compare + 1)
            if regs[0] & 0x40:
                icu.raise_irq(self.VECTOR)
        else:
            count = (count + ticks) & 0xFFFF
        regs[8] = count >> 8
        regs[9] = count & 0xFF

    def advance(self, cycles: int, icu) -> None:
        if not self.running():
            return
        total = self.rem + cycles
        ticks = total >> 10
        self.rem = total & 1023
        if ticks:
            self._advance_ticks(ticks, icu)


class TimerUnit:
    """Lazy-synced Renesas RX timer peripheral unit (CMT0..3, TPU0..5, CMTW0)."""

    def __init__(
        self,
        icu,
        get_steps: Callable[[], int],
        *,
        on_deadline_changed: Callable[[], None] | None = None,
    ) -> None:
        self._icu = icu
        self._get_steps = get_steps
        self._on_deadline_changed = on_deadline_changed
        self._last_steps = 0

        self._cmt = tuple(CmtChannel(i) for i in range(4))
        self._tpu = tuple(TpuChannel(i) for i in range(6))
        self._tstr = 0
        self._tsyr = 0
        self._tmr = TmrPair()
        self._cmtw = CmtwChannel()
        self._active_cmt: tuple[CmtChannel, ...] = ()
        self._active_tpu: tuple[TpuChannel, ...] = ()
        self._tmr_active = False
        self._cmtw_active = False
        self._deadline_valid = False
        self._cached_deadline: int | None = None
        self._sched_deadline_valid = False
        self._cached_sched_deadline: int | None = None
        self._sched_route_gen = -1
        self._slice_limit = 0
        self._cmt_start_cbs: dict[int, list[Callable[[bool], None]]] = {
            i: [] for i in range(4)
        }

    def rebuild_caches(self) -> None:
        self._active_cmt = tuple(ch for ch in self._cmt if ch.running)
        self._active_tpu = tuple(ch for ch in self._tpu if ch.running)
        self._tmr_active = self._tmr.running()
        self._cmtw_active = bool(self._cmtw.cmwstr & 0x01)
        self._deadline_valid = False
        self._cached_deadline = None
        self._sched_deadline_valid = False
        self._cached_sched_deadline = None

    @staticmethod
    def _tpu_channel_deadline(ch: TpuChannel, now: int, active_mask: int) -> int | None:
        if not ch.running:
            return None
        cclr = (ch.tcr >> 5) & 0x7
        best: int | None = None
        if (ch.tier & 0x01) and ch._vec_a and ((active_mask >> ch._vec_a) & 1):
            if cclr == 1:
                d = (ch.tgra - ch.tcnt) + 1 if ch.tcnt <= ch.tgra else (65536 - ch.tcnt) + ch.tgra + 1
            else:
                d = ((ch.tgra - ch.tcnt) & 0xFFFF) or 65536
            best = d
        if (ch.tier & 0x02) and ch._vec_b and ((active_mask >> ch._vec_b) & 1):
            if cclr == 2:
                d = (ch.tgrb - ch.tcnt) + 1 if ch.tcnt <= ch.tgrb else (65536 - ch.tcnt) + ch.tgrb + 1
            else:
                d = ((ch.tgrb - ch.tcnt) & 0xFFFF) or 65536
            best = d if best is None or d < best else best
        if best is None:
            return None
        cycles_needed = (best << _TPU_SHIFT_TUPLE[ch.tcr & 0x7]) - ch.rem
        if CYCLES_PER_STEP == 1:
            return now + (cycles_needed if cycles_needed > 1 else 1)
        steps_needed = (cycles_needed + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
        return now + (steps_needed if steps_needed > 1 else 1)

    def _notify_tpu_channel(self, ch: TpuChannel, vec_a: int, vec_b: int = 0) -> None:
        self._deadline_valid = False
        self._sched_deadline_valid = False
        cb = self._on_deadline_changed
        if cb is None or not ch.running:
            return
        active_mask = self._icu._active_mask
        if not ((vec_a and ((active_mask >> vec_a) & 1)) or (vec_b and ((active_mask >> vec_b) & 1))):
            return
        limit = self._slice_limit
        if limit > 0:
            dl = self._tpu_channel_deadline(ch, self._last_steps, active_mask)
            if dl is None or dl >= limit:
                return
        cb()

    def _notify_deadline(self, vec_a: int | None = None, vec_b: int | None = None) -> None:
        self._deadline_valid = False
        self._sched_deadline_valid = False
        cb = self._on_deadline_changed
        if cb is None:
            return
        if vec_a is not None:
            active_mask = self._icu._active_mask
            if not (
                (vec_a and ((active_mask >> vec_a) & 1))
                or (vec_b and ((active_mask >> vec_b) & 1))
            ):
                return
        limit = self._slice_limit
        if limit > 0:
            next_irq = self.next_interrupt_steps(self._last_steps, sync_first=False)
            if next_irq is None or next_irq >= limit:
                return
        cb()

    def check_deadline_after_route_change(self) -> None:
        self._sched_deadline_valid = False
        cb = self._on_deadline_changed
        if cb is None:
            return
        limit = self._slice_limit
        if limit > 0:
            now = self._get_steps()
            next_irq = self.next_interrupt_steps(now, sync_first=True)
            if next_irq is None or next_irq >= limit:
                return
        cb()

    def cmt_channel(self, ch: int) -> CmtChannel:
        return self._cmt[ch]

    def on_cmt_start(self, ch: int, callback: Callable[[bool], None]) -> None:
        self._cmt_start_cbs[ch].append(callback)

    def reset(self) -> None:
        self._last_steps = 0
        for ch in self._cmt:
            ch.reset()
        for ch in self._tpu:
            ch.reset()
        self._tstr = 0
        self._tsyr = 0
        self._tmr = TmrPair()
        self._cmtw.reset()
        self._active_cmt = ()
        self._active_tpu = ()
        self._tmr_active = False
        self._cmtw_active = False
        self._deadline_valid = False
        self._cached_deadline = None
        self._sched_deadline_valid = False
        self._cached_sched_deadline = None
        self._sched_route_gen = -1

    def sync(self, current_steps: int | None = None) -> None:
        now = self._get_steps() if current_steps is None else current_steps
        delta_steps = now - self._last_steps
        if delta_steps <= 0:
            return
        self._last_steps = now
        delta_cycles = delta_steps if CYCLES_PER_STEP == 1 else delta_steps * CYCLES_PER_STEP
        icu = self._icu
        if self._tmr_active:
            tmr = self._tmr
            total = tmr.rem + delta_cycles
            tmr.rem = total & 1023
            ticks = total >> 10
            if ticks:
                tmr._advance_ticks(ticks, icu)
        for ch in self._active_cmt:
            ch.advance(delta_cycles, icu)
        for ch in self._active_tpu:
            ch.advance(delta_cycles, icu)
        if self._cmtw_active:
            cmtw = self._cmtw
            idx = cmtw.cmwcr & 0x3
            total = cmtw.rem + delta_cycles
            cmtw.rem = total & _CMTW_MASK_TUPLE[idx]
            ticks = total >> _CMTW_SHIFT_TUPLE[idx]
            if ticks:
                cmtw.cmwcnt = (cmtw.cmwcnt + ticks) & 0xFFFFFFFF
        if self._deadline_valid and self._cached_deadline is not None and now >= self._cached_deadline:
            self._deadline_valid = False
        if self._sched_deadline_valid and self._cached_sched_deadline is not None and now >= self._cached_sched_deadline:
            self._sched_deadline_valid = False

    def sync_irqs(self, current_steps: int | None = None) -> None:
        """Fast sync for ICU IR polling: skip full sync before the next timer IRQ deadline."""
        if self._deadline_valid:
            deadline = self._cached_deadline
            if deadline is None:
                return
            now = self._get_steps() if current_steps is None else current_steps
            if now < deadline:
                return
            self.sync(now)
            return
        self.sync(current_steps)

    def next_event_steps(self, current_steps: int | None = None, *, sync_first: bool = True) -> int | None:
        now = self._get_steps() if current_steps is None else current_steps
        if sync_first:
            self.sync(now)
        if self._deadline_valid:
            deadline = self._cached_deadline
            if deadline is None or now < deadline:
                return deadline
        earliest: int | None = None

        for ch in self._active_cmt:
            if not (ch.cmcr & 0x40):
                continue
            ticks = ch.ticks_to_next_irq()
            if ticks is not None:
                cycles_needed = ticks * _CMT_PRESCALE_TUPLE[ch.cmcr & 0x3] - ch.rem
                steps_needed = max(
                    1, (cycles_needed + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
                )
                cand = now + steps_needed
                if earliest is None or cand < earliest:
                    earliest = cand

        for ch in self._active_tpu:
            ticks = ch.ticks_to_next_irq()
            if ticks is not None:
                cycles_needed = ticks * _TPU_PRESCALE_TUPLE[ch.tcr & 0x7] - ch.rem
                steps_needed = max(
                    1, (cycles_needed + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
                )
                cand = now + steps_needed
                if earliest is None or cand < earliest:
                    earliest = cand

        if self._tmr_active and self._tmr.regs[0] & 0x40:
            cycles = self._tmr.distance() * self._tmr.DIVISOR - self._tmr.rem
            deadline = now + (cycles + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
            if earliest is None or deadline < earliest:
                earliest = deadline
        if now == self._last_steps:
            self._cached_deadline = earliest
            self._deadline_valid = True
        return earliest

    def next_interrupt_steps(
        self, current_steps: int | None = None, *, sync_first: bool = True
    ) -> int | None:
        """Earliest step where a timer with an enabled ICU IRQ or DMAC route fires."""
        now = self._get_steps() if current_steps is None else current_steps
        if sync_first:
            self.sync(now)
        icu = self._icu
        route_gen = icu._route_gen
        if self._sched_deadline_valid and self._sched_route_gen == route_gen:
            deadline = self._cached_sched_deadline
            if deadline is None or now < deadline:
                return deadline
        earliest: int | None = None
        active_mask = icu._active_mask
        cps = CYCLES_PER_STEP

        for ch in self._active_cmt:
            if not (ch.cmcr & 0x40) or not ((active_mask >> ch.vector) & 1):
                continue
            ticks = (ch.cmcor - ch.cmcnt) + 1 if ch.cmcnt <= ch.cmcor else (65536 - ch.cmcnt) + ch.cmcor + 1
            cycles_needed = (ticks << _CMT_SHIFT_TUPLE[ch.cmcr & 0x3]) - ch.rem
            steps_needed = (cycles_needed if cycles_needed > 1 else 1) if cps == 1 else max(1, (cycles_needed + cps - 1) // cps)
            cand = now + steps_needed
            if earliest is None or cand < earliest:
                earliest = cand

        for ch in self._active_tpu:
            cclr = (ch.tcr >> 5) & 0x7
            best: int | None = None
            if (ch.tier & 0x01) and ch._vec_a and ((active_mask >> ch._vec_a) & 1):
                if cclr == 1:
                    d = (ch.tgra - ch.tcnt) + 1 if ch.tcnt <= ch.tgra else (65536 - ch.tcnt) + ch.tgra + 1
                else:
                    d = ((ch.tgra - ch.tcnt) & 0xFFFF) or 65536
                best = d
            if (ch.tier & 0x02) and ch._vec_b and ((active_mask >> ch._vec_b) & 1):
                if cclr == 2:
                    d = (ch.tgrb - ch.tcnt) + 1 if ch.tcnt <= ch.tgrb else (65536 - ch.tcnt) + ch.tgrb + 1
                else:
                    d = ((ch.tgrb - ch.tcnt) & 0xFFFF) or 65536
                best = d if best is None or d < best else best
            if best is not None:
                cycles_needed = (best << _TPU_SHIFT_TUPLE[ch.tcr & 0x7]) - ch.rem
                steps_needed = (cycles_needed if cycles_needed > 1 else 1) if cps == 1 else max(1, (cycles_needed + cps - 1) // cps)
                cand = now + steps_needed
                if earliest is None or cand < earliest:
                    earliest = cand

        if self._tmr_active:
            tmr = self._tmr
            regs = tmr.regs
            if (regs[0] & 0x40) and ((active_mask >> 146) & 1):
                dist = (((regs[4] << 8) | regs[5]) - ((regs[8] << 8) | regs[9]) & 0xFFFF) + 1
                cycles = (dist << 10) - tmr.rem
                deadline = now + (cycles if cps == 1 else (cycles + cps - 1) // cps)
                if earliest is None or deadline < earliest:
                    earliest = deadline
        if now == self._last_steps:
            self._cached_sched_deadline = earliest
            self._sched_route_gen = route_gen
            self._sched_deadline_valid = True
        return earliest

    # -- Register installation -----------------------------------------------

    def install(self, mem: MemoryBus) -> None:
        self._install_cmt(mem)
        self._install_tpu(mem)
        self._install_cmtw(mem)

        def read_tmr(addr: int, size: int) -> int:
            self.sync()
            offset = addr - TmrPair.BASE
            return int.from_bytes(self._tmr.regs[offset:offset + size], "big")

        def write_tmr(addr: int, size: int, value: int) -> None:
            self.sync()
            offset = addr - TmrPair.BASE
            self._tmr.regs[offset:offset + size] = value.to_bytes(size, "big")
            self._tmr_active = self._tmr.running()
            self._notify_deadline()

        mem.bind_region(TmrPair.BASE, 12, read=read_tmr, write=write_tmr, name="TMR0/1")

    def _install_cmt(self, mem: MemoryBus) -> None:
        def _bind_cmstr(addr: int, base_ch: int, name: str) -> None:
            def _get() -> int:
                self.sync()
                val = 0
                if self._cmt[base_ch].running:
                    val |= 0x01
                if self._cmt[base_ch + 1].running:
                    val |= 0x02
                return val

            def _set(val: int) -> None:
                self.sync()
                changed = False
                for offset in (0, 1):
                    idx = base_ch + offset
                    ch = self._cmt[idx]
                    new_run = bool(val & (1 << offset))
                    old_run = ch.running
                    ch.running = new_run
                    if new_run != old_run:
                        changed = True
                        for cb in self._cmt_start_cbs[idx]:
                            cb(new_run)
                if changed:
                    self._active_cmt = tuple(c for c in self._cmt if c.running)
                self._notify_deadline()

            mem.bind_register(addr, 2, _get, _set, name=name)

        _bind_cmstr(0x00088000, 0, "CMSTR0")
        _bind_cmstr(0x00088010, 2, "CMSTR1")

        cmt_bases = (0x00088002, 0x00088008, 0x00088012, 0x00088018)
        for idx, base in enumerate(cmt_bases):
            ch = self._cmt[idx]

            def _make_cmt_regs(c: CmtChannel, b: int, i: int) -> None:
                def get_cmcr() -> int:
                    self.sync()
                    return c.cmcr

                def set_cmcr(v: int) -> None:
                    self.sync()
                    c.cmcr = v & 0xFFFF
                    self._notify_deadline()

                def get_cmcnt() -> int:
                    self.sync()
                    return c.cmcnt

                def set_cmcnt(v: int) -> None:
                    self.sync()
                    c.cmcnt = v & 0xFFFF
                    self._notify_deadline()

                def get_cmcor() -> int:
                    self.sync()
                    return c.cmcor

                def set_cmcor(v: int) -> None:
                    self.sync()
                    c.cmcor = v & 0xFFFF
                    self._notify_deadline()

                mem.bind_register(b + 0, 2, get_cmcr, set_cmcr, name=f"CMT{i}.CMCR")
                mem.bind_register(b + 2, 2, get_cmcnt, set_cmcnt, name=f"CMT{i}.CMCNT")
                mem.bind_register(b + 4, 2, get_cmcor, set_cmcor, name=f"CMT{i}.CMCOR")

            _make_cmt_regs(ch, base, idx)

    def _install_tpu(self, mem: MemoryBus) -> None:
        def get_tstr() -> int:
            self.sync()
            return self._tstr

        def set_tstr(v: int) -> None:
            self.sync()
            new_tstr = v & 0x3F
            old_tstr = self._tstr
            if new_tstr == old_tstr:
                return
            self._tstr = new_tstr
            for i, ch in enumerate(self._tpu):
                ch.running = bool(new_tstr & (1 << i))
            self._active_tpu = tuple(c for c in self._tpu if c.running)
            self._deadline_valid = False
            self._sched_deadline_valid = False
            newly_started = new_tstr & ~old_tstr
            if not newly_started:
                return
            cb = self._on_deadline_changed
            if cb is None:
                return
            limit = self._slice_limit
            if limit > 0:
                active_mask = self._icu._active_mask
                now = self._last_steps
                for i, ch in enumerate(self._tpu):
                    if newly_started & (1 << i):
                        dl = self._tpu_channel_deadline(ch, now, active_mask)
                        if dl is not None and dl < limit:
                            cb()
                            return
                return
            cb()

        def get_tsyr() -> int:
            self.sync()
            return self._tsyr

        def set_tsyr(v: int) -> None:
            self.sync()
            self._tsyr = v & 0xFF

        mem.bind_register(0x00088100, 1, get_tstr, set_tstr, name="TPUA.TSTR")
        mem.bind_register(0x00088101, 1, get_tsyr, set_tsyr, name="TPUA.TSYR")

        for idx, ch in enumerate(self._tpu):
            base = 0x00088110 + 0x10 * idx

            def _make_tpu_regs(c: TpuChannel, b: int, i: int) -> None:
                def get_tcr() -> int:
                    if c.running:
                        self.sync()
                    return c.tcr

                def set_tcr(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tcr = v & 0xFF
                    self._notify_tpu_channel(c, c._vec_a, c._vec_b)

                def get_tmdr() -> int:
                    if c.running:
                        self.sync()
                    return c.tmdr

                def set_tmdr(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tmdr = v & 0xFF

                def get_tior() -> int:
                    if c.running:
                        self.sync()
                    return c.tior

                def set_tior(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tior = v & 0xFF

                def get_tier() -> int:
                    if c.running:
                        self.sync()
                    return c.tier

                def set_tier(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tier = v & 0xFF
                    self._notify_tpu_channel(c, c._vec_a, c._vec_b)

                def get_tsr() -> int:
                    if c.running:
                        self.sync()
                    return c.tsr

                def set_tsr(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tsr = v & 0xFF

                def get_tcnt() -> int:
                    if c.running:
                        self.sync()
                    return c.tcnt

                def set_tcnt(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tcnt = v & 0xFFFF
                    self._notify_tpu_channel(c, c._vec_a, c._vec_b)

                def get_tgra() -> int:
                    if c.running:
                        self.sync()
                    return c.tgra

                def set_tgra(v: int) -> None:
                    if c.running:
                        self.sync()
                    val = v & 0xFFFF
                    if c.running and ((c.tcr >> 5) & 0x7) == 0:
                        ahead = (val - c.tcnt) & 0xFFFF
                        behind = (c.tcnt - val) & 0xFFFF
                        if ahead <= 1 or behind <= 64:
                            if ahead != 1:
                                val = (c.tcnt + 1) & 0xFFFF
                            c.rem = 0
                    c.tgra = val
                    self._notify_tpu_channel(c, c._vec_a)

                def get_tgrb() -> int:
                    if c.running:
                        self.sync()
                    return c.tgrb

                def set_tgrb(v: int) -> None:
                    if c.running:
                        self.sync()
                    c.tgrb = v & 0xFFFF
                    self._notify_tpu_channel(c, c._vec_b)

                mem.bind_register(b + 0x00, 1, get_tcr, set_tcr, name=f"TPU{i}.TCR")
                mem.bind_register(b + 0x01, 1, get_tmdr, set_tmdr, name=f"TPU{i}.TMDR")
                mem.bind_register(b + 0x02, 1, get_tior, set_tior, name=f"TPU{i}.TIOR")
                if c.has_cd:
                    def get_tiorl() -> int:
                        self.sync()
                        return c.tiorl

                    def set_tiorl(v: int) -> None:
                        self.sync()
                        c.tiorl = v & 0xFF

                    mem.bind_register(
                        b + 0x03, 1, get_tiorl, set_tiorl, name=f"TPU{i}.TIORL"
                    )
                mem.bind_register(b + 0x04, 1, get_tier, set_tier, name=f"TPU{i}.TIER")
                mem.bind_register(
                    b + 0x05,
                    1,
                    get_tsr,
                    set_tsr,
                    name=f"TPU{i}.TSR",
                    write_mask=0,
                    zero_clear_mask=0xFF,
                )
                mem.bind_register(b + 0x06, 2, get_tcnt, set_tcnt, name=f"TPU{i}.TCNT")
                mem.bind_register(b + 0x08, 2, get_tgra, set_tgra, name=f"TPU{i}.TGRA")
                mem.bind_register(b + 0x0A, 2, get_tgrb, set_tgrb, name=f"TPU{i}.TGRB")
                if c.has_cd:
                    def get_tgrc() -> int:
                        self.sync()
                        return c.tgrc

                    def set_tgrc(v: int) -> None:
                        self.sync()
                        c.tgrc = v & 0xFFFF

                    def get_tgrd() -> int:
                        self.sync()
                        return c.tgrd

                    def set_tgrd(v: int) -> None:
                        self.sync()
                        c.tgrd = v & 0xFFFF

                    mem.bind_register(
                        b + 0x0C, 2, get_tgrc, set_tgrc, name=f"TPU{i}.TGRC"
                    )
                    mem.bind_register(
                        b + 0x0E, 2, get_tgrd, set_tgrd, name=f"TPU{i}.TGRD"
                    )

            _make_tpu_regs(ch, base, idx)

    def _install_cmtw(self, mem: MemoryBus) -> None:
        c = self._cmtw

        def get_cmwstr() -> int:
            self.sync()
            return c.cmwstr

        def set_cmwstr(v: int) -> None:
            self.sync()
            c.cmwstr = v & 0xFFFF
            self._cmtw_active = bool(c.cmwstr & 0x01)
            self._notify_deadline()

        def get_cmwcr() -> int:
            self.sync()
            return c.cmwcr

        def set_cmwcr(v: int) -> None:
            self.sync()
            c.cmwcr = v & 0xFFFF
            self._notify_deadline()

        def get_cmwior() -> int:
            self.sync()
            return c.cmwior

        def set_cmwior(v: int) -> None:
            self.sync()
            c.cmwior = v & 0xFFFF

        def get_cmwcnt() -> int:
            self.sync()
            return c.cmwcnt

        def set_cmwcnt(v: int) -> None:
            self.sync()
            c.cmwcnt = v & 0xFFFFFFFF
            self._notify_deadline()

        def get_cmwcor() -> int:
            self.sync()
            return c.cmwcor

        def set_cmwcor(v: int) -> None:
            self.sync()
            c.cmwcor = v & 0xFFFFFFFF

        def get_cmwicr0() -> int:
            self.sync()
            return c.cmwicr0

        def set_cmwicr0(v: int) -> None:
            self.sync()
            c.cmwicr0 = v & 0xFFFFFFFF

        def get_cmwicr1() -> int:
            self.sync()
            return c.cmwicr1

        def set_cmwicr1(v: int) -> None:
            self.sync()
            c.cmwicr1 = v & 0xFFFFFFFF

        def get_cmwocr0() -> int:
            self.sync()
            return c.cmwocr0

        def set_cmwocr0(v: int) -> None:
            self.sync()
            c.cmwocr0 = v & 0xFFFFFFFF

        def get_cmwocr1() -> int:
            self.sync()
            return c.cmwocr1

        def set_cmwocr1(v: int) -> None:
            self.sync()
            c.cmwocr1 = v & 0xFFFFFFFF

        mem.bind_register(0x00094280, 2, get_cmwstr, set_cmwstr, name="CMTW0.CMWSTR")
        mem.bind_register(0x00094284, 2, get_cmwcr, set_cmwcr, name="CMTW0.CMWCR")
        mem.bind_register(0x00094288, 2, get_cmwior, set_cmwior, name="CMTW0.CMWIOR")
        mem.bind_register(0x00094290, 4, get_cmwcnt, set_cmwcnt, name="CMTW0.CMWCNT")
        mem.bind_register(0x00094294, 4, get_cmwcor, set_cmwcor, name="CMTW0.CMWCOR")
        mem.bind_register(0x00094298, 4, get_cmwicr0, set_cmwicr0, name="CMTW0.CMWICR0")
        mem.bind_register(0x0009429C, 4, get_cmwicr1, set_cmwicr1, name="CMTW0.CMWICR1")
        mem.bind_register(0x000942A0, 4, get_cmwocr0, set_cmwocr0, name="CMTW0.CMWOCR0")
        mem.bind_register(0x000942A4, 4, get_cmwocr1, set_cmwocr1, name="CMTW0.CMWOCR1")
