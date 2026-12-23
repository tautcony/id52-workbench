"""ST7796S / MIPI DCS 16-bit 8080 parallel LCD controller model (DS12: LCD MODULE) for ID-52."""

from __future__ import annotations

from typing import Any

from emu.core.memory import MemoryBus

WIDTH = 320
HEIGHT = 280
FB_SIZE = WIDTH * HEIGHT * 2  # 179,200 bytes (big-endian RGB565)
DISPLAY_IO_BASE = 0x06000000

_MAX_PARAMS = 32


class LcdController:
    """ST7796S / MIPI DCS LCD controller on the 16-bit 8080 parallel bus."""

    width = WIDTH
    height = HEIGHT

    def __init__(self) -> None:
        self._gram = bytearray(FB_SIZE)
        self._cached_frame: bytes = bytes(FB_SIZE)
        self._committed_frame: bytes = self._cached_frame
        self._dirty: bool = False
        self._committed_dirty: bool = False
        self.generation: int = 0
        self.committed_generation: int = 0

        self.display_on: bool = False
        self.sleep_out: bool = False
        self.madctl: int = 0
        self.colmod: int = 0x55

        self._x0: int = 0
        self._y0: int = 0
        self._x1: int = WIDTH - 1
        self._y1: int = HEIGHT - 1
        self._cx: int = 0
        self._cy: int = 0
        self._gram_off: int = 0
        self._win_valid: bool = True

        self._cmd: int = 0
        self._params: bytearray = bytearray()
        self._in_ramwr: bool = False
        self._ramwr_pixels: int = 0
        self._ramwr_expected: int = 0

        self.total_frames: int = 0
        self.total_pixels: int = 0
        self.command_count: int = 0
        self.invalid_writes: int = 0

    def install(self, mem: MemoryBus, _gpio: Any = None) -> None:
        """Bind this controller to the parallel display I/O window."""
        mem.bind_display_io(read=self.read, write=self.write, name="lcd")

    def read(self, addr: int, size: int) -> int:
        """Display bus is write-only in firmware."""
        return 0

    def _reset_registers(self) -> None:
        self.display_on = False
        self.sleep_out = False
        self.madctl = 0
        self.colmod = 0x55
        self._x0 = 0
        self._y0 = 0
        self._x1 = WIDTH - 1
        self._y1 = HEIGHT - 1
        self._cx = 0
        self._cy = 0
        self._gram_off = 0
        self._win_valid = True
        self._in_ramwr = False
        self._ramwr_pixels = 0
        self._ramwr_expected = 0

    def reset(self) -> None:
        """Zero GRAM, reset registers and counters, and advance generation."""
        self._gram[:] = bytes(FB_SIZE)
        self._reset_registers()
        self._cmd = 0
        self._params.clear()
        self.total_frames = 0
        self.total_pixels = 0
        self.command_count = 0
        self.invalid_writes = 0
        self._dirty = False
        self._committed_dirty = False
        self._cached_frame = bytes(FB_SIZE)
        self._committed_frame = self._cached_frame
        self.generation += 1
        self.committed_generation += 1

    def write(self, addr: int, size: int, val: int) -> None:
        if size != 2:
            self.invalid_writes += 1
            return

        if addr & 0x10000:
            # Data write: fast path for RAMWR / RAMWRC pixel streaming.
            if self._in_ramwr:
                cx = self._cx
                cy = self._cy
                if self._win_valid:
                    off = self._gram_off
                    gram = self._gram
                    gram[off] = (val >> 8) & 0xFF
                    gram[off + 1] = val & 0xFF
                    self._dirty = True
                    self._committed_dirty = True
                    cx += 1
                    if cx > self._x1:
                        cx = self._x0
                        cy += 1
                        if cy > self._y1:
                            cy = self._y0
                        self._gram_off = (cy * WIDTH + cx) << 1
                    else:
                        self._gram_off = off + 2
                else:
                    if 0 <= cx < WIDTH and 0 <= cy < HEIGHT:
                        off = (cy * WIDTH + cx) << 1
                        gram = self._gram
                        gram[off] = (val >> 8) & 0xFF
                        gram[off + 1] = val & 0xFF
                        self._dirty = True
                        self._committed_dirty = True
                    cx += 1
                    if cx > self._x1:
                        cx = self._x0
                        cy += 1
                        if cy > self._y1:
                            cy = self._y0
                self._cx = cx
                self._cy = cy
                self.total_pixels += 1
                ramwr_pixels = self._ramwr_pixels + 1
                self._ramwr_pixels = ramwr_pixels
                if ramwr_pixels == self._ramwr_expected and ramwr_pixels > 0:
                    self.total_frames += 1
                    self._commit_frame()
                return

            byte = val & 0xFF
            cmd = self._cmd
            if cmd == 0x2A:  # CASET
                params = self._params
                if len(params) < 4:
                    params.append(byte)
                    if len(params) == 4:
                        self._x0 = (params[0] << 8) | params[1]
                        self._x1 = (params[2] << 8) | params[3]
                        self._win_valid = 0 <= self._x0 <= self._x1 < WIDTH and 0 <= self._y0 <= self._y1 < HEIGHT
            elif cmd == 0x2B:  # PASET
                params = self._params
                if len(params) < 4:
                    params.append(byte)
                    if len(params) == 4:
                        self._y0 = (params[0] << 8) | params[1]
                        self._y1 = (params[2] << 8) | params[3]
                        self._win_valid = 0 <= self._x0 <= self._x1 < WIDTH and 0 <= self._y0 <= self._y1 < HEIGHT
            elif cmd == 0x36:  # MADCTL
                self.madctl = byte
            elif cmd == 0x3A:  # COLMOD
                self.colmod = byte
            else:
                if len(self._params) < _MAX_PARAMS:
                    self._params.append(byte)
            return

        cmd = val & 0xFF
        if self._in_ramwr and self._committed_dirty and cmd not in (0x2C, 0x3C):
            self._commit_frame()
        self.command_count += 1
        self._cmd = cmd
        self._params.clear()
        if cmd == 0x2C:  # RAMWR
            self._cx = self._x0
            self._cy = self._y0
            self._gram_off = (self._y0 * WIDTH + self._x0) << 1
            self._in_ramwr = True
            self._ramwr_pixels = 0
            w = self._x1 - self._x0 + 1
            h = self._y1 - self._y0 + 1
            self._ramwr_expected = (w if w > 0 else 0) * (h if h > 0 else 0)
        elif cmd == 0x3C:  # RAMWRC
            self._gram_off = (self._cy * WIDTH + self._cx) << 1
            self._in_ramwr = True
        elif cmd == 0x01:  # SWRESET
            self._reset_registers()
        elif cmd == 0x10:  # SLPIN
            self.sleep_out = False
            self._in_ramwr = False
        elif cmd == 0x11:  # SLPOUT
            self.sleep_out = True
            self._in_ramwr = False
        elif cmd == 0x28:  # DISPOFF
            self.display_on = False
            self._in_ramwr = False
        elif cmd == 0x29:  # DISPON
            self.display_on = True
            self._in_ramwr = False
        else:
            self._in_ramwr = False

    def write_ramwr_bulk(self, src: bytearray | bytes, src_off: int, count: int) -> int:
        """Copy ``count`` big-endian RGB565 pixels from ``src[src_off:]`` into GRAM.

        Returns the number of pixels actually copied (0 if not in RAMWR fast path).
        """
        if count <= 0 or not self._in_ramwr or not self._win_valid:
            return 0
        x0 = self._x0
        x1 = self._x1
        y0 = self._y0
        y1 = self._y1
        cx = self._cx
        cy = self._cy
        off = self._gram_off
        gram = self._gram
        ramwr_pixels = self._ramwr_pixels
        expected = self._ramwr_expected
        done = 0
        while done < count:
            row_rem = x1 - cx + 1
            take = count - done
            if take > row_rem:
                take = row_rem
            if expected > 0 and ramwr_pixels < expected and ramwr_pixels + take > expected:
                take = expected - ramwr_pixels
            nbytes = take << 1
            gram[off : off + nbytes] = src[src_off : src_off + nbytes]
            src_off += nbytes
            done += take
            cx += take
            ramwr_pixels += take
            if cx > x1:
                cx = x0
                cy += 1
                if cy > y1:
                    cy = y0
                off = (cy * WIDTH + cx) << 1
            else:
                off += nbytes
            if ramwr_pixels == expected and ramwr_pixels > 0:
                self._dirty = True
                self._committed_dirty = True
                self._cx = cx
                self._cy = cy
                self._gram_off = off
                self.total_pixels += done
                self._ramwr_pixels = ramwr_pixels
                self.total_frames += 1
                self._commit_frame()
                return done
        self._dirty = True
        self._committed_dirty = True
        self._cx = cx
        self._cy = cy
        self._gram_off = off
        self.total_pixels += done
        self._ramwr_pixels = ramwr_pixels
        return done

    def _commit_frame(self) -> None:
        """Promote the completed GRAM contents to the front committed snapshot."""
        if self._committed_dirty:
            self._committed_frame = self.frame_bytes()
            self._committed_dirty = False
            self.committed_generation += 1

    def frame_bytes(self) -> bytes:
        """Return a snapshot of the 179,200-byte big-endian RGB565 GRAM."""
        if self._dirty:
            self._cached_frame = bytes(self._gram)
            self._dirty = False
            self.generation += 1
        return self._cached_frame

    def committed_snapshot(self) -> tuple[int, bytes]:
        """Return (committed_generation, frame_bytes) at frame boundaries only."""
        if self._committed_dirty and (
            not self._in_ramwr
            or (self._ramwr_expected > 0 and self._ramwr_pixels >= self._ramwr_expected)
        ):
            self._commit_frame()
        return (self.committed_generation, self._committed_frame)

    def snapshot(self) -> tuple[int, bytes]:
        """Return (generation, frame_bytes) atomically."""
        raw = self.frame_bytes()
        return (self.generation, raw)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "display_on": self.display_on,
            "sleep_out": self.sleep_out,
            "madctl": self.madctl,
            "colmod": self.colmod,
            "window": (self._x0, self._y0, self._x1, self._y1),
            "generation": self.generation,
            "total_frames": self.total_frames,
            "total_pixels": self.total_pixels,
            "command_count": self.command_count,
            "invalid_writes": self.invalid_writes,
        }
