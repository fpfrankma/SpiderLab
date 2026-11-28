"""Set a Spider Lab wake-up rule for a session, from any agent's shell:

    python tools/mc-wake.py <session> --file <done-marker> --message "<what to do next>"
    python tools/mc-wake.py <session> --after 30 --message "..."   |   --every 60   |   --list
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mc.__main__ import main  # noqa: E402

main(["wake", *sys.argv[1:]])
