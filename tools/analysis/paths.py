"""Repository-local paths reserved for automated checks and diagnostic runs."""

from pathlib import Path

BUILD = Path(__file__).resolve().parents[2] / "build"
FIXTURES = BUILD / "tests" / "fixtures"
PROBES = BUILD / "probes"
DEFAULT_EEPROM = FIXTURES / "eeprom.bin"
