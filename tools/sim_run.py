"""Drive the X4 Pro simulator (SIM_ENV=simulator_x4_pro) with keys, taps and named screenshots.

Steps: PREV / NEXT (the two side keys), HOME, TAP:x,y, SWIPE:x1,y1,x2,y2 in
480x800 portrait pixels, ENTER/BACK/... keys, and @name for a screenshot.

    python tools/sim_run.py SD_DIR OUT_DIR "ENTER DOWN ENTER @decks ENTER @q1 RIGHT @a1 ..."
Keys are pressed 1.5 s apart (2.5 s after an @shot); '@name' saves OUT_DIR/name.png.
"""
import os
import subprocess
import sys
from pathlib import Path

FW = Path(__file__).resolve().parents[1] / "firmware"


def main(sd: str, out: str, steps: str) -> None:
    os.makedirs(out, exist_ok=True)
    t, keys, shots = 2500, [], []
    for s in steps.split():
        if s.startswith("@"):
            t += 1200
            shots.append(f"{t}:qa-shots/{s[1:]}.bmp")
            t += 300
        else:
            keys.append(f"{t}:{s}")
            t += 1500
    keys.append(f"{t + 500}:QUIT")
    env = dict(os.environ, CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys), CROSSPOINT_SIM_SCREENSHOTS=";".join(shots))
    if not shots:
        # No window: keys typed while a window has focus reach the simulator (P is
        # the power key). Screenshots need the window.
        env["SDL_VIDEODRIVER"] = "dummy"
    (FW / "qa-shots").mkdir(exist_ok=True)
    sim = os.environ.get("SIM_ENV", "simulator_x4_pro")
    r = subprocess.run([str(FW / f".pio/build/{sim}/program")], cwd=FW, env=env, capture_output=True, text=True)
    for line in (r.stdout + r.stderr).splitlines():
        if "SCREEN:" in line or "[ERR]" in line:
            print(line[:220])
    from PIL import Image
    for s in shots:
        name = s.split("/")[-1][:-4]
        Image.open(FW / "qa-shots" / f"{name}.bmp").convert("L").save(os.path.join(out, name + ".png"))


if __name__ == "__main__":
    main(*sys.argv[1:4])
