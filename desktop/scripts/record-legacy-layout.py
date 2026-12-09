"""Generate the exact immutable-file list for retirement of the original flat installer."""

import gzip
import hashlib
import sys
import zipfile
from pathlib import Path


def record(archive: Path, destination: Path) -> None:
    # The final flat 4.0.0 ZIP accompanying PR #9. Pin the input, not its filename.
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != (
            "87cc63ee9f318c83090fdf3c2e29ba0eef3a70c48caeb04283bd1fbc6c03defe"
        ):
            raise ValueError("Expected the original flat 4.0.0 release")
    rows = []
    with zipfile.ZipFile(archive) as payload:
        for member in sorted(payload.infolist(), key=lambda item: item.filename):
            name = member.filename.replace("\\", "/")
            if member.is_dir() or name in {"微风的工具包.exe", "custom_options.json"}:
                continue
            if name.startswith("/") or any(p in {"", "..", "."} for p in name.split("/")):
                raise ValueError(name)
            if "/" in name and name.partition("/")[0] not in {"resources", "locales"}:
                raise ValueError(name)
            with payload.open(member) as source:
                rows.append(hashlib.file_digest(source, "sha256").hexdigest() + "\t" + name + "\n")
    with destination.open("wb") as out, gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as gz:
        gz.write("".join(rows).encode("utf-8"))


if __name__ == "__main__":
    record(*(Path(arg) for arg in sys.argv[1:]))
