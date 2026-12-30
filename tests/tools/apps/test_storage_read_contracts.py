"""Check native storage-read return paths in each supported stock firmware."""

import unittest

from tools._id52.dat import word_swap
from tools.analysis.paths import FIXTURES
from tools.apps.fw_resolve import resolve_profile
from tools.apps.sd_loader import abi_spec


class StorageReadContractTests(unittest.TestCase):
    def test_native_return_instructions_all_versions(self):
        for version in (122, 123, 125, 126, 127):
            with self.subTest(version=version):
                component = (FIXTURES / str(version) / "component1.bin").read_bytes()
                profile = resolve_profile(component)
                rx = word_swap(component)
                eeprom = rx[profile.fn_eeprom_read:]
                spi = rx[profile.fn_spi_read:]

                # Zero length branches to MOV #0,R1. The error path preserves
                # the low-level result in R11 across the stop call, then returns
                # its low byte in R1.
                self.assertEqual(eeprom[:6], bytes.fromhex("61 03 6e 6b 20 65"))
                self.assertEqual(eeprom[0x69:0x6d], bytes.fromhex("66 01 2e 20"))
                self.assertEqual(eeprom[0x82:0x8d], bytes.fromhex("ef a1 ef 1b 39 5f fd 5b b1 3f 6b"))
                self.assertEqual(eeprom[0x43:0x48], bytes.fromhex("71 1a 00 21 3c"))

                # Busy status branches to R6=1 after the counter exceeds 5.
                # The read loop follows both outcomes and R6 is returned in R1.
                self.assertEqual(spi[0x16:0x23], bytes.fromhex("7c 01 12 5c 6e 61 5e 2b f6 66 16 0b 66"))
                self.assertEqual(spi[0x23], 0x06)
                self.assertEqual(spi[0x83:0x88], bytes.fromhex("5b 61 f8 b5 00"))
                self.assertEqual(spi[0x92:0x95], bytes.fromhex("3f 6b 07"))

    def test_abi_describes_return_values_without_moving_entries(self):
        entries = {entry.name: entry for entry in abi_spec.HOST_API_SPEC}
        self.assertEqual(entries["API_FN_EEPROM_READ"].offset, 0x70)
        self.assertEqual(entries["API_FN_SPI_READ"].offset, 0x7C)
        self.assertIn("u8 status", entries["API_FN_EEPROM_READ"].signature)
        self.assertIn("0=success,1=timeout", entries["API_FN_SPI_READ"].signature)
        storage = abi_spec.CAP_EEPROM | abi_spec.CAP_SPI_FLASH
        self.assertEqual(abi_spec.min_api_size_for_caps(storage), 0x88)
        self.assertEqual(entries["API_FN_FS_MEDIA_INFO"].offset, 0x88)
        self.assertEqual(entries["API_UTC_OFFSET_ADDR"].offset, 0x9C)
        self.assertEqual(abi_spec.min_api_size_for_caps(abi_spec.CAP_FS_EXT), 0xA0)
        self.assertEqual(abi_spec.HOST_API_SIZE, 0xA0)
