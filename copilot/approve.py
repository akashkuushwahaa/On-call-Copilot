"""Operator CLI: python -m copilot.approve <incident_id> approve|reject"""
import sys
import time

from copilot.approvals import claim
from copilot.config import Settings
from copilot.main import build_runtime


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("approve", "reject"):
        print(__doc__)
        return 2
    rt = build_runtime(Settings.from_env())
    got = claim(rt.r, argv[0], time.time())
    if got != "ok":
        print(f"not claimed: {got}")
        return 1
    print(rt.run_resume(argv[0], argv[1], "cli"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
