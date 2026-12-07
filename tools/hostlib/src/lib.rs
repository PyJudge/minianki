//! Host build of ankicore for tests from Python (ctypes).
use ankicore::*;

#[no_mangle]
pub extern "C" fn h_timing(c: *const AkDayCutoff, now: i64, west: i32, out: *mut AkTiming) -> i32 {
    ak_timing(c, now, west, out)
}
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub extern "C" fn h_answer(card: *const AkCard, cfg: *const AkConfig, t: *const AkTiming, rating: u8,
    at_ms: i64, taken: u32, oc: *mut AkCard, or: *mut AkRevlog) -> i32 {
    ak_answer(card, cfg, t, rating, at_ms, taken, oc, or)
}
#[no_mangle]
pub extern "C" fn h_next_intervals(card: *const AkCard, cfg: *const AkConfig, t: *const AkTiming, out: *mut u32) -> i32 {
    ak_next_intervals(card, cfg, t, out)
}
