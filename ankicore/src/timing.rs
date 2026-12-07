// Port of Anki 26.09.5 rslib/src/scheduler/timing.rs without chrono.
// A fixed UTC offset is given as minutes west of UTC, as Anki stores it.

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct SchedTimingToday {
    pub now: i64,
    pub days_elapsed: u32,
    pub next_day_at: i64,
}

/// Collection settings that decide where "today" starts.
#[derive(Debug, Clone, Copy)]
pub struct DayCutoff {
    /// Collection creation time (col.crt), seconds.
    pub creation_secs: i64,
    /// creationOffset config, minutes west; None if the collection has none.
    pub creation_mins_west: Option<i32>,
    /// rollover config hour; None means the v1 scheduler.
    pub rollover_hour: Option<u8>,
}

const DAY: i64 = 86_400;

fn clamp_mins_west(minutes_west: i32) -> i64 {
    minutes_west.clamp(-23 * 60, 23 * 60) as i64 * 60
}

/// Days since 0001-01-01 of the local date of `secs` (chrono num_days_from_ce - 1;
/// only differences are used).
fn local_day_number(secs: i64, offset_west_secs: i64) -> i64 {
    (secs - offset_west_secs).div_euclid(DAY)
}

/// rollover_datetime(): the instant at `hour`:00 on the local date of `secs`.
fn rollover_instant(secs: i64, offset_west_secs: i64, hour: u8) -> i64 {
    local_day_number(secs, offset_west_secs) * DAY + (hour % 24) as i64 * 3600 + offset_west_secs
}

fn sched_timing_today_v2_new(
    creation_secs: i64,
    creation_west: i64,
    current_secs: i64,
    current_west: i64,
    rollover_hour: u8,
) -> SchedTimingToday {
    let rollover_today = rollover_instant(current_secs, current_west, rollover_hour);
    let rollover_passed = rollover_today <= current_secs;
    let next_day_at = if rollover_passed { rollover_today + DAY } else { rollover_today };
    let days = local_day_number(current_secs, current_west) - local_day_number(creation_secs, creation_west);
    let days = if rollover_passed { days } else { days - 1 };
    SchedTimingToday {
        now: current_secs,
        days_elapsed: days.max(0) as u32,
        next_day_at,
    }
}

fn sched_timing_today_v1(crt: i64, now: i64) -> SchedTimingToday {
    let days_elapsed = (now - crt) / DAY;
    let next_day_at = crt + (days_elapsed + 1) * DAY;
    SchedTimingToday { now, days_elapsed: days_elapsed as u32, next_day_at }
}

fn sched_timing_today_v2_legacy(crt: i64, rollover: u8, now: i64, current_west: i64) -> SchedTimingToday {
    let crt_at_rollover = rollover_instant(crt, current_west, rollover);
    let days_elapsed = (now - crt_at_rollover) / DAY;
    let mut next_day_at = rollover_instant(now, current_west, rollover);
    if next_day_at < now {
        next_day_at += DAY;
    }
    SchedTimingToday { now, days_elapsed: days_elapsed as u32, next_day_at }
}

/// sched_timing_today(); `current_mins_west` is the reader's own UTC offset.
pub fn sched_timing_today(cutoff: &DayCutoff, now: i64, current_mins_west: i32) -> SchedTimingToday {
    let current_west = clamp_mins_west(current_mins_west);
    match (cutoff.rollover_hour, cutoff.creation_mins_west) {
        (None, _) => sched_timing_today_v1(cutoff.creation_secs, now),
        (Some(rollover), None) => sched_timing_today_v2_legacy(cutoff.creation_secs, rollover, now, current_west),
        (Some(rollover), Some(creation)) => sched_timing_today_v2_new(
            cutoff.creation_secs,
            clamp_mins_west(creation),
            now,
            current_west,
            rollover,
        ),
    }
}

#[cfg(test)]
mod test {
    use super::*;

    #[test]
    fn matches_anki_v2_new() {
        // Anki's own test: created 2019-12-23 04:00 local (AEST, -600 west),
        // now 2019-12-24 03:59 local => day 0, next day at 04:00.
        let crt = 1_577_037_600; // 2019-12-22 18:00 UTC = 2019-12-23 04:00 +10
        let cutoff = DayCutoff { creation_secs: crt, creation_mins_west: Some(-600), rollover_hour: Some(4) };
        let now = crt + DAY - 60;
        let t = sched_timing_today(&cutoff, now, -600);
        assert_eq!(t.days_elapsed, 0);
        assert_eq!(t.next_day_at, crt + DAY);
        let t = sched_timing_today(&cutoff, crt + DAY, -600);
        assert_eq!(t.days_elapsed, 1);
        assert_eq!(t.next_day_at, crt + 2 * DAY);
    }
}
