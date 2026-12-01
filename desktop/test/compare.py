"""Compare a same-host baseline, or paired Chrome/Electron element captures.

Whole-window parity supplies a baseline because native title bars differ.
"""

import json
import sys
from pathlib import Path
from PIL import Image, ImageChops
from functools import reduce

rows = []
baseline = Path(sys.argv[2]) if len(sys.argv) > 2 else None
for p in sorted(Path(sys.argv[1]).glob("*.png" if baseline else "*-Chrome-*.png")):
    counterpart = baseline / p.name if baseline else p.with_name(p.name.replace("-Chrome-", "-Electron-"))
    with Image.open(p) as left, Image.open(counterpart) as right:
        assert left.size == right.size, (p.name, left.size, right.size)
        delta = ImageChops.difference(left.convert("RGB"), right.convert("RGB"))
        histogram = reduce(ImageChops.lighter, delta.split()).histogram()
        rows.append(
            {
                "screen": p.stem if baseline else p.stem.replace("-Chrome-", "-"),
                "size": left.size,
                "fractionChannelDeltaOver24": round(sum(histogram[25:]) / sum(histogram), 6),
            }
        )
print(json.dumps(rows))
