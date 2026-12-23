import re
from pathlib import Path

PATTERNS = [r"AIza[0-9A-Za-z_\-]{35}", r"[MNO][A-Za-z\d]{23,}\.[\w-]{6}\.[\w-]{27,}", r"sk-[A-Za-z0-9]{20,}", r"pk-lf-", r"sk-lf-"]


def test_recordings_have_no_secret_shaped_strings():
    root = Path(__file__).parent.parent / "eval"
    for f in [*root.glob("recordings/*.json"), *root.glob("runs/**/*.json"), *root.glob("runs/**/*.jsonl")]:
        text = f.read_text(encoding="utf-8")
        for p in PATTERNS:
            assert not re.search(p, text), f"{f.name} matches {p}"
