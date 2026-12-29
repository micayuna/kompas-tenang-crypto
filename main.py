"""make.fun sandbox entrypoint (python3.13, no network, no secrets).

Copies the bind receipt PREDICTED.json to /output/PREDICTED.json
byte-identical, twice-run deterministic. When PREDICTED.json does not
exist yet (agent not created/bound), writes a clear placeholder note to
stdout and exits cleanly — the real bind file is committed by the
operator after the fresh agent is created and claimed.
"""

import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "PREDICTED.json")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    if not os.path.exists(src):
        print("PREDICTED.json not bound yet: create the fresh agent, "
              "place the resting bind order, commit the receipt.")
        return 0
    try:
        os.makedirs(out_dir, exist_ok=True)
        shutil.copyfile(src, os.path.join(out_dir, "PREDICTED.json"))
        print(f"copied PREDICTED.json ({os.path.getsize(src)} bytes) to {out_dir}")
    except OSError as exc:
        print(f"output not writable ({exc}); bind file present at repo root")
    return 0


if __name__ == "__main__":
    sys.exit(main())
