"""Write release/version.json for the update check: version, download URL, size and SHA-256 of each binary.

python tools/write_version.py          the Windows exe (top level, what older versions read)
python tools/write_version.py linux    the Linux binary, under "linux" (run by CI after the Windows release)
"""
import hashlib
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from gitenough import __version__  # noqa: E402

RAW = "https://github.com/KrustyLeBot/GitEnough/raw/main/release/"
linux = sys.argv[1:] == ["linux"]
name = "GitEnough-linux-x86_64" if linux else "GitEnough.exe"
data = (root / "release" / name).read_bytes()
asset = {"url": RAW + name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

path = root / "release" / "version.json"
info = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
if linux:
    if info.get("version") != __version__:
        sys.exit(f"version.json is {info.get('version')}, the source is {__version__}: build Windows first")
    info["linux"] = asset
else:
    previous = info.get("linux") if info.get("version") == __version__ else None
    # A Linux binary of an older version must not be offered as this one: CI adds the new one.
    info = {"version": __version__, **asset, **({"linux": previous} if previous else {})}
path.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
print(f"version.json: {__version__} ({'linux' if linux else 'windows'}), {len(data)} bytes")
