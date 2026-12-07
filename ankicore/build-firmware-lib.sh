#!/bin/sh
# Builds libankicore.a for the X4 Pro (ESP32-S3, Xtensa; needs the esp toolchain
# from `espup install --targets esp32s3`), the X3 (ESP32-C3) and the simulator.
set -e
cd "$(dirname "$0")"
( . "$HOME/export-esp.sh" && cargo +esp rustc --release --features panic-handler \
    --target xtensa-esp32s3-none-elf -Z build-std=core --crate-type staticlib )
cargo rustc --release --features panic-handler --target riscv32imc-unknown-none-elf --crate-type staticlib
# Simulator (host) build
cargo rustc --release --features panic-handler --crate-type staticlib --target-dir target/host
ls -la target/xtensa-esp32s3-none-elf/release/libankicore.a target/riscv32imc-unknown-none-elf/release/libankicore.a
