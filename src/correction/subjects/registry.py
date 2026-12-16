"""Registry mapping subject_code / unit_code to the matching SubjectAdapter."""

from src.correction.subjects.base import SubjectAdapter
from src.correction.subjects.math_adapter import MathAdapter
from src.correction.subjects.science_adapter import ScienceAdapter

_MATH_ADAPTER = MathAdapter()
_CHEM_ADAPTER = ScienceAdapter("chemistry")
_PHYS_ADAPTER = ScienceAdapter("physics")
_BIO_ADAPTER = ScienceAdapter("biology")


def get_subject_adapter(subject_code: str = "", unit_code: str = "") -> SubjectAdapter:
    combined = f"{subject_code} {unit_code}".upper()
    if any(tok in combined for tok in ("WCH", "CHEM", "0620", "9701")):
        return _CHEM_ADAPTER
    if any(tok in combined for tok in ("WPH", "PHYS", "0625", "9702")):
        return _PHYS_ADAPTER
    if any(tok in combined for tok in ("WBI", "BIO", "0610", "9700")):
        return _BIO_ADAPTER
    return _MATH_ADAPTER
