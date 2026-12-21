"""Firmware DAT packaging, font, rendering, and localization tool tests."""

# Discovery with "-s tests" imports this package as top-level tools.
if __name__ == "tools":
    from pathlib import Path

    __path__.append(str(Path(__file__).resolve().parents[2] / "tools"))
