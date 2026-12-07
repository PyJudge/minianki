# Building miniAnki

```sh
git clone https://github.com/PyJudge/minianki.git
cd minianki
```

`firmware/` is [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader) 2.1.0 (develop `3393b179`)
with the miniAnki screens (`src/activities/anki/`, `src/anki/`), and its `freeink-sdk/` the
[FreeInk SDK](https://github.com/Free-Ink/freeink-sdk) it uses (MIT both).

## 1. Scheduler (Rust)

The Anki scheduler in `ankicore/` is built for the reader chips, and for the computer for the tests.

```sh
cargo install espup --locked && espup install --targets esp32s3   # Xtensa Rust for the ESP32-S3 readers
rustup target add riscv32imc-unknown-none-elf                     # ESP32-C3 readers (X3, X4)
sh ankicore/build-firmware-lib.sh
(cd tools/hostlib && cargo build --release)
cp tools/hostlib/target/release/libankicore_host.dylib addon/x4proanki/   # for the tests; .so on Linux
```

## 2. Firmware

```sh
cd firmware
python3.13 -m venv .venv && .venv/bin/pip install "pioarduino==6.1.19"
.venv/bin/pio run -e <env>
```

| Reader | `<env>` |
|---|---|
| X4 Pro | `x4pro` |
| X4 Classic | `x4c` |
| X3 and X4 (one binary; it detects the board at boot) | `default` |

Simulators for checking screens on a Mac: `simulator_x4_pro` (touch), `simulator_x4_classic`, `simulator_x3`, `simulator` (X4).

## 3. Release files

```sh
python tools/make_dist.py
```

It writes `dist/miniAnki-<VERSION>-crosspoint<base>-<device>.bin` for every reader and
`dist/minianki-<VERSION>.ankiaddon`, and refuses a firmware built from another `VERSION`.
The version shown on the reader is `<CrossPoint version>-minianki<VERSION>-<commit>`.

## Tests

The tests use Python with the `anki` package (Anki 26.09.5) and the simulator build
(`simulator_x4_pro` by default; `SIM_BIN=<program>` picks another, `SIM_BUTTONS=1` drives a button board).
Run the Qt ones with `QT_QPA_PLATFORM=offscreen`.

```sh
python tools/oracle_compare.py --n 300    # intervals and card states against Anki's engine
python tools/test_merge.py                # export and merge (Anki sync rules)
python tools/test_queue_order.py          # card order against Anki
python tools/test_practice.py             # New and missed practice
```

All tests are in `tools/test_*.py`. The add-on folder is still named `x4proanki` so existing installs keep their settings.
