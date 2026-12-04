"""ШТРИХ-ПРИНТ 4.5 constructions listed in Appendix 8."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    construction: int
    shortcuts: int
    direct_shortcut_codes: bool = False
    pack_printer: bool = False


PROFILES = {
    "standard": Profile(0, 90),
    "c": Profile(1, 240, direct_shortcut_codes=True),
    "m": Profile(2, 90),
    "f": Profile(3, 36),
    "pv": Profile(4, 36),
    "pack110": Profile(0, 0, pack_printer=True),
}
