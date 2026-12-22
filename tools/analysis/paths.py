"""Repository-local paths for builds, automated checks and diagnostic runs."""

from pathlib import Path

BUILD = Path(__file__).resolve().parents[2] / "build"
PREVIEW = BUILD / "preview"
ASSET_OUTPUT = BUILD / "assets"
SD_APPS = BUILD / "sd_apps"
FIXTURES = BUILD / "tests" / "fixtures"
PROBES = BUILD / "probes"
DEFAULT_EEPROM = FIXTURES / "eeprom.bin"


def bundle_output(base: Path) -> Path:
    return BUILD / "bundles" / f"{base.stem}-bundle.dat"


def input_name(path: Path) -> str:
    """Keep a file-derived directory name inside its output root."""
    if path.name in {"", ".", ".."}:
        raise ValueError(f"Expected an input filename: {path}")
    return path.name if path.stem in {".", ".."} else path.stem


def translation_output(dat: Path) -> Path:
    return BUILD / "translations" / input_name(dat)
