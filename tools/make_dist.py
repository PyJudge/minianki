"""Puts the release files in dist/, named with the miniAnki version (VERSION):

    dist/miniAnki-<version>-crosspoint<CROSSPOINT>-<device>.bin    firmware/.pio/build/<env>/firmware.bin
                                            (see DEVICES; CROSSPOINT is the CrossPoint base it is built on)
    dist/minianki-<version>.ankiaddon       the add-on (tracked files of addon/x4proanki)

    python tools/make_dist.py      (after `pio run -e <env>` in firmware/ for every device)

Refuses when the firmware was built from another VERSION, so a file name never
claims a version its contents do not have.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Host-only files the installed add-on does not need.
ADDON_SKIP = {"libankicore_host.dylib"}
# Release file name -> PlatformIO environment. The X3 and X4 (ESP32-C3) run one
# binary, `default`, which tells the two apart at boot.
DEVICES = {"x4pro": "x4pro", "x4c": "x4c", "x3": "default", "x4": "default"}
# The CrossPoint release the firmware is built on, in the file names. It must
# match firmware/platformio.ini ([crosspoint] version = CROSSPOINT_INI).
CROSSPOINT = "2.1.0rc"
CROSSPOINT_INI = "2.1.0"


def main() -> int:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    manifest = json.loads((ROOT / "addon/x4proanki/manifest.json").read_text(encoding="utf-8"))
    if manifest.get("human_version") != version:
        print(f"manifest.json human_version {manifest.get('human_version')!r} is not VERSION {version!r}")
        return 1

    ini = re.search(r"^\[crosspoint\]\s*\nversion\s*=\s*(\S+)",
                    (ROOT / "firmware/platformio.ini").read_text(encoding="utf-8"), re.M)
    if not ini or ini.group(1) != CROSSPOINT_INI:
        print(f"firmware/platformio.ini has CrossPoint version {ini and ini.group(1)!r}, not {CROSSPOINT_INI!r}: "
              "update CROSSPOINT and CROSSPOINT_INI in tools/make_dist.py")
        return 1

    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    out = []
    for device, env in DEVICES.items():
        fw = ROOT / f"firmware/.pio/build/{env}/firmware.bin"
        data = fw.read_bytes()
        if f"-minianki{version}-".encode() not in data:
            print(f"{fw} was not built from VERSION {version}: run `pio run -e {env}` in firmware/ first")
            return 1
        out.append(dist / f"miniAnki-{version}-crosspoint{CROSSPOINT}-{device}.bin")
        out[-1].write_bytes(data)

    tracked = subprocess.run(["git", "ls-files", "addon/x4proanki"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.split()
    out_addon = dist / f"minianki-{version}.ankiaddon"
    with zipfile.ZipFile(out_addon, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in tracked:
            name = Path(rel).relative_to("addon/x4proanki")
            if name.name in ADDON_SKIP:
                continue
            z.write(ROOT / rel, str(name))
    print(*(f.relative_to(ROOT) for f in out + [out_addon]), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
