"""Every setting in .env.example does something."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READ_BY_LIBRARIES = {"MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "TOKENIZERS_PARALLELISM"}


def test_every_setting_is_read_somewhere() -> None:
    """The spending limits for pictures stood here for months, and nothing read them."""
    code = "".join(path.read_text(encoding="utf-8") for folder in ("bot", "utils") for path in (ROOT / folder).rglob("*.py"))
    documented = re.findall(r"^#?\s?([A-Z][A-Z0-9_]{2,})=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.MULTILINE)
    assert documented
    assert sorted(set(documented) - set(re.findall(r"[A-Z][A-Z0-9_]+", code)) - READ_BY_LIBRARIES) == []
