"""Dynamic configuration for legislature URL patterns and endpoints.

All legislature configs (LX-LXVI, num 60-66) are derived from a single
integer.  No hardcoded dictionaries or period lists -- everything is
computable via LegislaturaConfig.from_num(n).
"""

from __future__ import annotations

from dataclasses import dataclass


# ---------------------------------------------------------------------------
# Roman numeral conversion (range LVIII-LXX, i.e. 58-70)
# ---------------------------------------------------------------------------

def num_to_roman(num: int) -> str:
    """Convert integer to Roman numeral.  60 -> 'LX', 66 -> 'LXVI'."""
    if not 58 <= num <= 70:
        raise ValueError(f"Number {num} out of supported range (58-70)")

    result = "L"  # 50
    remaining = num - 50

    # Tens place (X = 10)
    if remaining >= 10:
        tens = remaining // 10
        result += "X" * tens
        remaining -= tens * 10

    # Units with subtractive notation (IV=4, IX=9)
    if remaining == 9:
        result += "IX"
    elif remaining == 4:
        result += "IV"
    elif remaining >= 5:
        result += "V" + "I" * (remaining - 5)
    else:
        result += "I" * remaining

    return result


def roman_to_num(roman: str) -> int:
    """Convert Roman numeral to integer.  'LXVI' -> 66."""
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    prev = 0
    for char in reversed(roman.upper()):
        if char not in values:
            raise ValueError(f"Invalid Roman numeral character: {char}")
        value = values[char]
        if value < prev:
            total -= value
        else:
            total += value
        prev = value
    return total


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PORTAL_ROOT_URL = "https://sitl.diputados.gob.mx/"

_LEGISLATURA_MIN = 60
_LEGISLATURA_MAX = 66


# ---------------------------------------------------------------------------
# LegislaturaConfig -- fully derivable from num
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LegislaturaConfig:
    """URL configuration for a single legislature.  Derivable from num alone.

    Fields:
        num          Legislature number (60-66).
        roman        Upper-case Roman numeral ("LX", "LXI", ..., "LXVI").
        roman_lower  Lower-case variant ("lx", "lxi", ..., "lxvi").
        pattern      "subdomain" for LX-LXIII, "path" for LXIV-LXVI.
        base_url     Full base URL with trailing slash.
        suffix       Endpoint suffix -- "np.php" for LX, "npl{xi}.php" for
                     the rest (leading "l" stripped from roman_lower to avoid
                     double-l in "npl" + roman).
    """

    num: int
    roman: str
    roman_lower: str
    pattern: str
    base_url: str
    suffix: str

    @classmethod
    def from_num(cls, num: int) -> LegislaturaConfig:
        """Create config derived from legislature number alone."""
        roman = num_to_roman(num)
        roman_lower = roman.lower()
        pattern = "subdomain" if num <= 63 else "path"

        # Subdomain-based (LX-LXIII): sitl{roman_lower}.diputados.gob.mx
        # Path-based     (LXIV-LXVI): sitl.diputados.gob.mx/{ROMAN}_leg
        if num <= 63:
            base_url = f"https://sitl{roman_lower}.diputados.gob.mx/"
        else:
            base_url = f"https://sitl.diputados.gob.mx/{roman}_leg/"

        # Suffix: "np.php" for LX; "npl{xi}.php" for LXI-LXVI
        # The "l" in roman_lower is stripped so that "npl" + "xi" = "nplxi",
        # not "npl" + "lxi" = "npllxi".
        suffix = "np.php" if num == 60 else f"npl{roman_lower[1:]}.php"

        return cls(
            num=num,
            roman=roman,
            roman_lower=roman_lower,
            pattern=pattern,
            base_url=base_url,
            suffix=suffix,
        )

    # -- URL properties -----------------------------------------------------

    @property
    def periodos_index_url(self) -> str:
        """URL of the page that lists all periods with ``pert=N`` links."""
        return f"{self.base_url}votaciones_por_periodo{self.suffix}"

    @property
    def votaciones_url(self) -> str:
        """Base URL for listing votaciones by period (append ``?pert=N``)."""
        return f"{self.base_url}votacionesxperiodo{self.suffix}"

    @property
    def agregado_url(self) -> str:
        """Base URL for voting statistics (append ``?votaciont=N``)."""
        return f"{self.base_url}estadistico_votacion{self.suffix}"

    @property
    def nominal_url(self) -> str:
        """Base URL for nominal votes (append ``?partidot=N&votaciont=N``)."""
        return f"{self.base_url}listados_votaciones{self.suffix}"

    @property
    def directorio_url(self) -> str:
        """URL del directorio completo de diputados (listado_diputados_gpnp.php)."""
        return f"{self.base_url}listado_diputados_gpnp.php?tipot=TOTAL"

    @property
    def curricula_url(self) -> str:
        """Base URL for curricula pages (append ?dipt=N)."""
        return f"{self.base_url}curricula.php"


# ---------------------------------------------------------------------------
# Access functions
# ---------------------------------------------------------------------------

def get_legislatura(num: int) -> LegislaturaConfig:
    """Create config for a legislature (60-66).  Everything is derivable."""
    if not _LEGISLATURA_MIN <= num <= _LEGISLATURA_MAX:
        raise ValueError(
            f"Legislatura {num} fuera de rango. "
            f"Usa {_LEGISLATURA_MIN}-{_LEGISLATURA_MAX}."
        )
    return LegislaturaConfig.from_num(num)


def resolve_legislatura(name: str) -> int:
    """Convert legislature name to number.  'LXVI' -> 66, '66' -> 66."""
    upper = name.upper().strip()

    # Try Roman numeral first
    try:
        num = roman_to_num(upper)
        if _LEGISLATURA_MIN <= num <= _LEGISLATURA_MAX:
            return num
    except ValueError:
        pass

    # Try plain integer
    try:
        num = int(name)
        if _LEGISLATURA_MIN <= num <= _LEGISLATURA_MAX:
            return num
    except ValueError:
        pass

    raise ValueError(
        f"Legislatura '{name}' no reconocida. "
        f"Usa LX-LXVI o {_LEGISLATURA_MIN}-{_LEGISLATURA_MAX}."
    )
