from src.correction.subjects.assets import SubjectAssets, load_subject_assets
from src.correction.subjects.base import SubjectAdapter
from src.correction.subjects.math_adapter import MathAdapter
from src.correction.subjects.registry import get_subject_adapter
from src.correction.subjects.science_adapter import ScienceAdapter

__all__ = [
    "SubjectAssets",
    "SubjectAdapter",
    "MathAdapter",
    "ScienceAdapter",
    "load_subject_assets",
    "get_subject_adapter",
]
