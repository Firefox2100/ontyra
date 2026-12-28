"""Run the source-checkout CANARD benchmark with the repository's uv environment."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from external_benchmark_test.canard import main

    sys.exit(main())
