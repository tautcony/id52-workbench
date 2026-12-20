"""TI TLV320AIC3105 audio codec (IC25, GPIO bit-bang I2C slave on PORT8.0/PORT8.2)."""

from __future__ import annotations

from enum import IntEnum
from typing import Any

from emu.hardware.onchip.gpio import PORT8, GpioController

SCL_PORT = PORT8
SCL_PIN = 0
SDA_PORT = PORT8
SDA_PIN = 2

AIC3105_ADDR = 0x18  # 7-bit I2C address (0x30 write / 0x31 read)
NUM_PAGES = 2
REGS_PER_PAGE = 128

# Page 0 register offsets (TI TLV320AIC3105 datasheet, SLAS513)
REG_PAGE_SELECT = 0x00
REG_SW_RESET = 0x01
REG_CODEC_DATAPATH = 0x07
REG_ASD_INTF_CTRLA = 0x08
REG_DIGITAL_FILTER = 0x0C
REG_LEFT_ADC_PGA = 0x0F
REG_RIGHT_ADC_PGA = 0x10
REG_LINE1L_LEFT_ADC = 0x13
REG_LINE2L_LEFT_ADC = 0x14
REG_LINE1R_RIGHT_ADC = 0x16
REG_LINE2R_RIGHT_ADC = 0x17
REG_LEFT_AGC_CTRLA = 0x1A
REG_LEFT_AGC_CTRLB = 0x1B
REG_RIGHT_AGC_CTRLA = 0x1D
REG_RIGHT_AGC_CTRLB = 0x1E
REG_DAC_POWER = 0x25
REG_LEFT_DAC_VOL = 0x2B
REG_RIGHT_DAC_VOL = 0x2C
REG_DAC_L1_LEFT_LOP = 0x52
REG_LEFT_LOP_LEVEL = 0x56
REG_DAC_R1_RIGHT_LOP = 0x5C
REG_RIGHT_LOP_LEVEL = 0x5D


class _I2cState(IntEnum):
    IDLE = 0
    ADDR = 1
    ADDR_ACK_WAIT_FALL = 2
    ADDR_ACK_WAIT_RISE = 3
    ADDR_ACK_END = 4
    RX_DATA = 5
    RX_ACK_WAIT_FALL = 6
    RX_ACK_WAIT_RISE = 7
    RX_ACK_END = 8
    TX_DATA = 9
    TX_ACK_WAIT_RISE = 10
    TX_ACK_WAIT_FALL = 11


def _db_to_linear(db: float) -> float:
    return 10.0 ** (db / 20.0)


def _decode_input_source(line1_reg: int, line2_reg: int) -> str:
    # Bits 6:3 = 0xF means disconnected; 0x0..0x8 means connected (0 dB .. -12 dB).
    line1_conn = ((line1_reg >> 3) & 0x0F) != 0x0F
    line2_conn = ((line2_reg >> 3) & 0x0F) != 0x0F
    if line1_conn and line2_conn:
        return "LINE1+LINE2"
    if line1_conn:
        return "LINE1"
    if line2_conn:
        return "LINE2"
    return "NONE"


class Tlv320Aic3105:
    """TI TLV320AIC3105 stereo audio codec on PORT8.0 (SCL) and PORT8.2 (SDA)."""

    def __init__(self) -> None:
        self._gpio: GpioController | None = None
        self._scl = 1
        self._sda = 1
        self._in_slave_drive = False

        self._state = _I2cState.IDLE
        self._bit_count = 0
        self._shift_reg = 0
        self._rw = 0
        self._expect_reg_addr = False
        self._reg_addr = 0
        self._tx_byte = 0
        self._master_ack = False

        self._pages = [bytearray(REGS_PER_PAGE), bytearray(REGS_PER_PAGE)]
        self._reset_registers()

        self.i2c_writes = 0
        self.i2c_reads = 0
        self.page0_writes = 0
        self.page1_writes = 0

    def _reset_registers(self) -> None:
        for page in self._pages:
            for i in range(REGS_PER_PAGE):
                page[i] = 0
        # Datasheet reset defaults for key audio control registers (Page 0):
        # ADC PGA muted (0x80), DAC volume muted (0x80), LINE1/2 disconnected (0x78).
        p0 = self._pages[0]
        p0[REG_LEFT_ADC_PGA] = 0x80
        p0[REG_RIGHT_ADC_PGA] = 0x80
        p0[REG_LINE1L_LEFT_ADC] = 0x78
        p0[REG_LINE2L_LEFT_ADC] = 0x78
        p0[REG_LINE1R_RIGHT_ADC] = 0x78
        p0[REG_LINE2R_RIGHT_ADC] = 0x78
        p0[REG_LEFT_DAC_VOL] = 0x80
        p0[REG_RIGHT_DAC_VOL] = 0x80

    def reset(self) -> None:
        """Reset I2C bus state and codec registers."""
        self._state = _I2cState.IDLE
        self._bit_count = 0
        self._shift_reg = 0
        self._rw = 0
        self._expect_reg_addr = False
        self._reg_addr = 0
        self._tx_byte = 0
        self._master_ack = False
        self._reset_registers()
        self._drive_sda(None)
        if self._gpio is not None:
            self._scl = self._gpio.read_pin(SCL_PORT, SCL_PIN)
            self._sda = self._gpio.read_pin(SDA_PORT, SDA_PIN)

    def install(self, gpio: GpioController) -> None:
        """Bind to PORT8.0 (CODEC_CLK) and PORT8.2 (CODEC_DATA)."""
        self._gpio = gpio
        gpio.set_default_pull(SDA_PORT, 1 << SDA_PIN, True)
        self._scl = gpio.read_pin(SCL_PORT, SCL_PIN)
        self._sda = gpio.read_pin(SDA_PORT, SDA_PIN)
        gpio.watch_pin(SCL_PORT, SCL_PIN, self._on_scl_change)
        gpio.watch_pin(SDA_PORT, SDA_PIN, self._on_sda_change)

    # ------------------------------------------------------------------
    # Register access & decoded hardware state
    # ------------------------------------------------------------------

    @property
    def page(self) -> int:
        return self._pages[0][REG_PAGE_SELECT] & 1

    @property
    def initialized(self) -> bool:
        return self.i2c_writes > 0

    def read_reg(self, page: int, addr: int) -> int:
        return self._pages[page & 1][addr & 0x7F]

    def write_reg(self, page: int, addr: int, value: int) -> None:
        p = page & 1
        r = addr & 0x7F
        v = value & 0xFF
        if r == REG_PAGE_SELECT:
            sel = v & 1
            self._pages[0][REG_PAGE_SELECT] = sel
            self._pages[1][REG_PAGE_SELECT] = sel
            return
        if p == 0 and r == REG_SW_RESET and (v & 0x80):
            self._reset_registers()
            return
        self._pages[p][r] = v

    @property
    def left_dac_power(self) -> bool:
        return bool(self._pages[0][REG_DAC_POWER] & 0x80)

    @property
    def right_dac_power(self) -> bool:
        return bool(self._pages[0][REG_DAC_POWER] & 0x40)

    @property
    def left_adc_power(self) -> bool:
        return bool(self._pages[0][REG_LINE1L_LEFT_ADC] & 0x04)

    @property
    def right_adc_power(self) -> bool:
        return bool(self._pages[0][REG_LINE1R_RIGHT_ADC] & 0x04)

    @property
    def left_adc_mute(self) -> bool:
        return bool(self._pages[0][REG_LEFT_ADC_PGA] & 0x80)

    @property
    def right_adc_mute(self) -> bool:
        return bool(self._pages[0][REG_RIGHT_ADC_PGA] & 0x80)

    @property
    def left_adc_gain_db(self) -> float:
        return min(self._pages[0][REG_LEFT_ADC_PGA] & 0x7F, 119) * 0.5

    @property
    def right_adc_gain_db(self) -> float:
        return min(self._pages[0][REG_RIGHT_ADC_PGA] & 0x7F, 119) * 0.5

    @property
    def left_dac_mute(self) -> bool:
        return bool(self._pages[0][REG_LEFT_DAC_VOL] & 0x80)

    @property
    def right_dac_mute(self) -> bool:
        return bool(self._pages[0][REG_RIGHT_DAC_VOL] & 0x80)

    @property
    def left_dac_gain_db(self) -> float:
        return -(self._pages[0][REG_LEFT_DAC_VOL] & 0x7F) * 0.5

    @property
    def right_dac_gain_db(self) -> float:
        return -(self._pages[0][REG_RIGHT_DAC_VOL] & 0x7F) * 0.5

    @property
    def left_input_source(self) -> str:
        p0 = self._pages[0]
        return _decode_input_source(p0[REG_LINE1L_LEFT_ADC], p0[REG_LINE2L_LEFT_ADC])

    @property
    def right_input_source(self) -> str:
        p0 = self._pages[0]
        return _decode_input_source(p0[REG_LINE1R_RIGHT_ADC], p0[REG_LINE2R_RIGHT_ADC])

    def dac_linear_gains(self) -> tuple[float, float]:
        """Return (left, right) DAC linear output gains; unity until initialized."""
        if not self.initialized:
            return (1.0, 1.0)
        left = 0.0 if (not self.left_dac_power or self.left_dac_mute) else _db_to_linear(self.left_dac_gain_db)
        right = 0.0 if (not self.right_dac_power or self.right_dac_mute) else _db_to_linear(self.right_dac_gain_db)
        return (left, right)

    def adc_linear_gains(self) -> tuple[float, float]:
        """Return (left, right) ADC linear input gains; unity until initialized."""
        if not self.initialized:
            return (1.0, 1.0)
        left = 0.0 if (not self.left_adc_power or self.left_adc_mute) else _db_to_linear(self.left_adc_gain_db)
        right = 0.0 if (not self.right_adc_power or self.right_adc_mute) else _db_to_linear(self.right_adc_gain_db)
        return (left, right)

    def diagnostics(self) -> dict[str, Any]:
        p0 = self._pages[0]
        return {
            "initialized": self.initialized,
            "page": self.page,
            "i2c_writes": self.i2c_writes,
            "i2c_reads": self.i2c_reads,
            "page0_writes": self.page0_writes,
            "page1_writes": self.page1_writes,
            "left_dac_power": self.left_dac_power,
            "right_dac_power": self.right_dac_power,
            "left_dac_mute": self.left_dac_mute,
            "right_dac_mute": self.right_dac_mute,
            "left_dac_gain_db": self.left_dac_gain_db,
            "right_dac_gain_db": self.right_dac_gain_db,
            "left_adc_power": self.left_adc_power,
            "right_adc_power": self.right_adc_power,
            "left_adc_mute": self.left_adc_mute,
            "right_adc_mute": self.right_adc_mute,
            "left_adc_gain_db": self.left_adc_gain_db,
            "right_adc_gain_db": self.right_adc_gain_db,
            "left_input": self.left_input_source,
            "right_input": self.right_input_source,
            "left_lop_power": bool(p0[REG_LEFT_LOP_LEVEL] & 0x01),
            "left_lop_unmuted": bool(p0[REG_LEFT_LOP_LEVEL] & 0x08),
            "right_lop_power": bool(p0[REG_RIGHT_LOP_LEVEL] & 0x01),
            "right_lop_unmuted": bool(p0[REG_RIGHT_LOP_LEVEL] & 0x08),
            "datapath": p0[REG_CODEC_DATAPATH],
            "serial_ctrl_a": p0[REG_ASD_INTF_CTRLA],
            "digital_filter": p0[REG_DIGITAL_FILTER],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "scl": int(self._scl),
            "sda": int(self._sda),
            "in_slave_drive": bool(self._in_slave_drive),
            "state": self._state.name,
            "bit_count": int(self._bit_count),
            "shift_reg": int(self._shift_reg),
            "rw": int(self._rw),
            "expect_reg_addr": bool(self._expect_reg_addr),
            "reg_addr": int(self._reg_addr),
            "tx_byte": int(self._tx_byte),
            "master_ack": bool(self._master_ack),
            "page0": bytes(self._pages[0]).hex(),
            "page1": bytes(self._pages[1]).hex(),
            "i2c_writes": int(self.i2c_writes),
            "i2c_reads": int(self.i2c_reads),
            "page0_writes": int(self.page0_writes),
            "page1_writes": int(self.page1_writes),
        }

    def restore(self, state: dict[str, Any]) -> None:
        self._scl = int(state["scl"])
        self._sda = int(state["sda"])
        self._in_slave_drive = bool(state["in_slave_drive"])
        self._state = _I2cState[state["state"]]
        self._bit_count = int(state["bit_count"])
        self._shift_reg = int(state["shift_reg"])
        self._rw = int(state["rw"])
        self._expect_reg_addr = bool(state["expect_reg_addr"])
        self._reg_addr = int(state["reg_addr"])
        self._tx_byte = int(state["tx_byte"])
        self._master_ack = bool(state["master_ack"])
        p0 = bytes.fromhex(state["page0"])
        p1 = bytes.fromhex(state["page1"])
        if len(p0) != REGS_PER_PAGE or len(p1) != REGS_PER_PAGE:
            raise ValueError("TLV320AIC3105 快照寄存器页长度无效")
        self._pages[0][:] = p0
        self._pages[1][:] = p1
        self.i2c_writes = int(state.get("i2c_writes", 0))
        self.i2c_reads = int(state.get("i2c_reads", 0))
        self.page0_writes = int(state.get("page0_writes", 0))
        self.page1_writes = int(state.get("page1_writes", 0))

    # ------------------------------------------------------------------
    # I2C bit-bang slave state machine
    # ------------------------------------------------------------------

    def _drive_sda(self, level: int | None) -> None:
        if self._gpio is None:
            return
        self._in_slave_drive = True
        try:
            self._gpio.set_external_input(SDA_PORT, SDA_PIN, level)
        finally:
            self._in_slave_drive = False

    def _drive_tx_bit(self, bit: int) -> None:
        self._drive_sda(0 if bit == 0 else None)

    def _on_sda_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        del port, pin
        self._sda = new_lvl
        if self._in_slave_drive:
            return
        if self._scl == 1:
            if old_lvl == 1 and new_lvl == 0:
                self._drive_sda(None)
                self._state = _I2cState.ADDR
                self._bit_count = 0
                self._shift_reg = 0
            elif old_lvl == 0 and new_lvl == 1:
                self._drive_sda(None)
                self._state = _I2cState.IDLE

    def _on_scl_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        del port, pin
        self._scl = new_lvl
        if old_lvl == 0 and new_lvl == 1:
            self._on_scl_rise()
        elif old_lvl == 1 and new_lvl == 0:
            self._on_scl_fall()

    def _on_scl_rise(self) -> None:
        state = self._state
        if state == _I2cState.ADDR:
            self._shift_reg = ((self._shift_reg << 1) | self._sda) & 0xFF
            self._bit_count += 1
            if self._bit_count == 8:
                if (self._shift_reg >> 1) == AIC3105_ADDR:
                    self._rw = self._shift_reg & 1
                    self._state = _I2cState.ADDR_ACK_WAIT_FALL
                else:
                    self._state = _I2cState.IDLE
        elif state == _I2cState.ADDR_ACK_WAIT_RISE:
            self._state = _I2cState.ADDR_ACK_END
        elif state == _I2cState.RX_DATA:
            self._shift_reg = ((self._shift_reg << 1) | self._sda) & 0xFF
            self._bit_count += 1
            if self._bit_count == 8:
                if self._expect_reg_addr:
                    self._reg_addr = self._shift_reg & 0x7F
                    self._expect_reg_addr = False
                else:
                    page = self.page
                    reg = self._reg_addr
                    self.write_reg(page, reg, self._shift_reg)
                    self.i2c_writes += 1
                    if reg != REG_PAGE_SELECT:
                        if page == 0:
                            self.page0_writes += 1
                        else:
                            self.page1_writes += 1
                    self._reg_addr = (self._reg_addr + 1) & 0x7F
                self._state = _I2cState.RX_ACK_WAIT_FALL
        elif state == _I2cState.RX_ACK_WAIT_RISE:
            self._state = _I2cState.RX_ACK_END
        elif state == _I2cState.TX_DATA:
            self._bit_count += 1
        elif state == _I2cState.TX_ACK_WAIT_RISE:
            self._master_ack = self._sda == 0
            self._state = _I2cState.TX_ACK_WAIT_FALL

    def _on_scl_fall(self) -> None:
        state = self._state
        if state == _I2cState.ADDR_ACK_WAIT_FALL:
            self._drive_sda(0)
            self._state = _I2cState.ADDR_ACK_WAIT_RISE
        elif state == _I2cState.ADDR_ACK_END:
            self._drive_sda(None)
            if self._rw == 0:
                self._expect_reg_addr = True
                self._bit_count = 0
                self._shift_reg = 0
                self._state = _I2cState.RX_DATA
            else:
                self._tx_byte = self.read_reg(self.page, self._reg_addr)
                self.i2c_reads += 1
                self._bit_count = 0
                self._drive_tx_bit((self._tx_byte >> 7) & 1)
                self._state = _I2cState.TX_DATA
        elif state == _I2cState.RX_ACK_WAIT_FALL:
            self._drive_sda(0)
            self._state = _I2cState.RX_ACK_WAIT_RISE
        elif state == _I2cState.RX_ACK_END:
            self._drive_sda(None)
            self._bit_count = 0
            self._shift_reg = 0
            self._state = _I2cState.RX_DATA
        elif state == _I2cState.TX_DATA:
            if self._bit_count < 8:
                self._drive_tx_bit((self._tx_byte >> (7 - self._bit_count)) & 1)
            else:
                self._drive_sda(None)
                self._state = _I2cState.TX_ACK_WAIT_RISE
        elif state == _I2cState.TX_ACK_WAIT_FALL:
            if self._master_ack:
                self._reg_addr = (self._reg_addr + 1) & 0x7F
                self._tx_byte = self.read_reg(self.page, self._reg_addr)
                self.i2c_reads += 1
                self._bit_count = 0
                self._drive_tx_bit((self._tx_byte >> 7) & 1)
                self._state = _I2cState.TX_DATA
            else:
                self._drive_sda(None)
                self._state = _I2cState.IDLE
