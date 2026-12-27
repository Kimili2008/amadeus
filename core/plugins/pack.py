"""Make a plugin package: `uv run --no-sync python -m core.plugins.pack <plugin folder> <out.zip>`.

The folder is validated first, and the finished zip is unpacked and validated again. Writes `<out.zip>` and
`<out.zip>.sha256`; an existing file is never overwritten. The same folder always gives the same bytes.
"""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import zipfile
from pathlib import Path

from core.plugins.loader import IGNORED_NAMES, PluginError, validate_plugin_dir
from core.plugins.packages import PackageError, PluginInstaller


def pack(folder: str | Path, out: str | Path) -> str:
    """The SHA-256 of the package. Raises PluginError, PackageError or OSError."""
    root, target = Path(folder), Path(out)
    p = validate_plugin_dir(root)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(x for x in root.rglob("*") if x.is_file() and x.name not in IGNORED_NAMES):
            info = zipfile.ZipInfo(f.relative_to(root).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f.read_bytes())
    data = buf.getvalue()
    with tempfile.TemporaryDirectory(prefix="pack-") as d:
        if PluginInstaller(d).install(data).id != p.id:
            raise PackageError("invalid_plugin", "the finished package is not the same plugin")
    sha = hashlib.sha256(data).hexdigest()
    with target.open("xb") as fh:
        fh.write(data)
    with target.with_name(target.name + ".sha256").open("x", encoding="ascii") as fh:
        fh.write(f"{sha}  {target.name}\n")
    return sha


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        sha = pack(argv[0], argv[1])
    except (PluginError, PackageError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{sha}  {argv[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
