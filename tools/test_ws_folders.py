"""The reader's WebSocket upload makes the folder a file goes to (the firmware's own
web server, run by the simulator): the add-on sends many files to a folder per deck
without asking for each folder first. A folder with a protected name (hidden: it
starts with a dot, or a system folder) is never made this way, as /mkdir never makes
one; a file can still go to one that is there.

The simulator's storage makes the folders above a file by itself when the file is
opened, so the reader's "open fails, make the folder, open again" steps only run on a
real reader: this test shows the result (the file is there) and the protected-folder
rule, which is checked before the open.

    python tools/test_ws_folders.py      (needs the X4 Pro simulator built)
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from x4proanki import wifi  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def free_port_pair() -> int:
    """A port whose next one is free too (HTTP, then the WebSocket upload)."""
    for port in range(18200, 18400, 2):
        try:
            for p in (port, port + 1):
                with socket.socket() as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(("127.0.0.1", p))
            return port
        except OSError:
            continue
    raise RuntimeError("no free port pair")


def main() -> int:
    fw = ROOT / "firmware"
    sim = os.environ.get("SIM_BIN") or str(fw / ".pio/build/simulator_x4_pro/program")
    sd = tempfile.mkdtemp()
    os.makedirs(os.path.join(sd, ".kept"))  # a hidden folder that is there
    port = free_port_pair()
    # Home > File Transfer > Create Hotspot: the web server and its upload port come up.
    keys = "2500:DOWN;3000:DOWN;3500:DOWN;4000:ENTER;5500:DOWN;6000:DOWN;6500:ENTER;60000:QUIT"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CROSSPOINT_SIM_")}
    env.update(SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_HTTP_PORT=str(port),
               CROSSPOINT_SIM_INPUT_SCRIPT=keys)
    proc = subprocess.Popen([sim], cwd=fw, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        dev = wifi.Device(f"127.0.0.1:{port}", timeout=5, retries=0, ws_port=port + 1)
        for _ in range(200):
            try:
                dev.status()
                break
            except wifi.WifiError:
                time.sleep(0.1)
        else:
            raise RuntimeError("the simulator's web server did not start")
        up = wifi.Uploader(dev)
        asked: list[str] = []  # folders the add-on was told to make by HTTP

        def put(folder: str, name: str, data: bytes = b"data") -> str | None:
            """None when the file went, else the reader's answer."""
            try:
                up._connect() if up.sock is None else None
                up._put(folder, name, data, asked.append)
                return None
            except wifi.WifiError as e:
                up.close()
                return str(e)

        deck = "/anki/decks/1234567890123/ab"
        check(put(deck, "0123456789abcdef.png") is None and put(deck, "0123456789abcdef.pxc", b"") is None
              and open(os.path.join(sd, deck[1:], "0123456789abcdef.png"), "rb").read() == b"data"
              and os.path.isfile(os.path.join(sd, deck[1:], "0123456789abcdef.pxc")) and not asked,
              "a file to a folder that is not there: the reader makes the folder (three levels)", asked)
        check(put("/anki/decks/1234567890123", "cards.bin", b"x" * 9000) is None
              and os.path.getsize(os.path.join(sd, "anki/decks/1234567890123/cards.bin")) == 9000 and not asked,
              "and one to a folder that is there", asked)
        for folder, protected in (("/.made", ".made"), ("/anki/.made/sub", "anki/.made"), ("/XTCache/sub", "XTCache")):
            asked.clear()
            answer = put(folder, "file.bin")
            # The add-on then asks for the folder by HTTP (twice at most), where /mkdir refuses it.
            check(answer is not None and "Failed to create file" in answer and asked == [folder, folder]
                  and not os.path.exists(os.path.join(sd, protected)),
                  f"{folder}: a folder with a protected name is not made", (answer, asked))
        asked.clear()
        check(put("/.kept", "file.bin") is None and os.path.isfile(os.path.join(sd, ".kept", "file.bin")) and not asked,
              "a hidden folder that is there still takes a file", asked)
        up.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
