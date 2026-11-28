"""A lab steward queues a planned step; Spider Lab starts it in the director's order when the limits allow:

    python tools/mc-launch.py <steward session> task <question> --provider codex --brief "<the assignment>"
    python tools/mc-launch.py <steward session> check <question> audit --focus "<what to check>"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mc.__main__ import main  # noqa: E402

main(["launch", *sys.argv[1:]])
