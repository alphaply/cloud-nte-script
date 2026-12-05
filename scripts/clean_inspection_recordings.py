"""Preview or apply the three-day cleanup for the local diagnostic recorder."""

import argparse
import json
import time
from pathlib import Path

from filelock import FileLock

from cloud_nte.orchestration.preferences import DAY
from cloud_nte.orchestration.recording_cleanup import expire_inspection_recordings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.data_dir.resolve(strict=True)
    cutoff = time.time() - 3 * DAY
    if args.apply:
        with FileLock(str(root / ".controller.lock"), timeout=0):
            files = list(expire_inspection_recordings(root / "game-inspection", cutoff, remove=True))
    else:
        files = list(expire_inspection_recordings(root / "game-inspection", cutoff))
    print(json.dumps({"directory": str(root), "applied": args.apply, "count": len(files),
                      "bytes": sum(size for _, size in files), "files": files}, indent=2))


if __name__ == "__main__":
    main()
