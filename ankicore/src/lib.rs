//! Anki's scheduler for the Xteink X3: the card state machine of Anki 26.09.5
//! (rslib/src/scheduler/states, copied with minimal path changes) and the FSRS
//! 6.6.2 model, behind a small C interface (include/ankicore.h).
#![no_std]

pub mod answer;
pub mod card;
pub mod fsrs;
mod mathx;
pub mod revlog;
pub(crate) mod states;
pub mod timing;

// Lets upstream tests keep their `crate::scheduler::states::...` paths.
#[cfg(test)]
pub(crate) mod scheduler {
    pub(crate) use crate::states;
}

#[cfg(test)]
extern crate std;

use answer::{CollectionSched, DeckConfig, Rating};
use card::{Card, CardQueue, CardType, FsrsMemoryState};
use timing::{DayCutoff, SchedTimingToday};

#[cfg(feature = "panic-handler")]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    loop {}
}

pub const AK_MAX_STEPS: usize = 16;

/// Card scheduling columns. Optional values use the has_* flags.
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct AkCard {
    pub id: i64,
    pub last_review_time: i64,
    pub due: i32,
    pub interval: u32,
    pub reps: u32,
    pub lapses: u32,
    pub remaining_steps: u32,
    pub original_position: u32,
    pub stability: f32,
    pub difficulty: f32,
    pub desired_retention: f32,
    pub decay: f32,
    pub ease_factor: u16,
    pub ctype: u8,
    pub queue: i8,
    pub has_original_position: u8,
    pub has_memory_state: u8,
    pub has_desired_retention: u8,
    pub has_decay: u8,
    pub has_last_review_time: u8,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct AkConfig {
    pub learn_steps: [f32; AK_MAX_STEPS],
    pub relearn_steps: [f32; AK_MAX_STEPS],
    pub fsrs_params: [f32; 21],
    pub n_learn_steps: u8,
    pub n_relearn_steps: u8,
    pub n_fsrs_params: u8,
    pub fsrs_enabled: u8,
    pub fsrs_short_term_with_steps: u8,
    pub leech_suspend: u8,
    pub graduating_interval_good: u32,
    pub graduating_interval_easy: u32,
    pub maximum_review_interval: u32,
    pub leech_threshold: u32,
    pub minimum_lapse_interval: u32,
    pub cap_answer_time_to_secs: u32,
    pub initial_ease: f32,
    pub hard_multiplier: f32,
    pub easy_multiplier: f32,
    pub interval_multiplier: f32,
    pub lapse_multiplier: f32,
    pub desired_retention: f32,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct AkDayCutoff {
    pub creation_secs: i64,
    pub creation_mins_west: i32,
    pub has_creation_mins_west: u8,
    pub rollover_hour: u8,
    pub has_rollover_hour: u8,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct AkTiming {
    pub now: i64,
    pub next_day_at: i64,
    pub days_elapsed: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct AkRevlog {
    pub id: i64,
    pub cid: i64,
    pub interval: i32,
    pub last_interval: i32,
    pub ease_factor: u32,
    pub taken_millis: u32,
    pub button_chosen: u8,
    pub review_kind: u8,
    pub leeched: u8,
}

pub const AK_OK: i32 = 0;
pub const AK_ERR_ARG: i32 = 1;
pub const AK_ERR_MISSING_MEMORY_STATE: i32 = 2;
pub const AK_ERR_INVALID_FSRS_PARAMS: i32 = 3;

fn card_from_c(c: &AkCard) -> Option<Card> {
    let ctype = match c.ctype {
        0 => CardType::New,
        1 => CardType::Learn,
        2 => CardType::Review,
        3 => CardType::Relearn,
        _ => return None,
    };
    let queue = match c.queue {
        0 => CardQueue::New,
        1 => CardQueue::Learn,
        2 => CardQueue::Review,
        3 => CardQueue::DayLearn,
        -1 => CardQueue::Suspended,
        -2 => CardQueue::SchedBuried,
        -3 => CardQueue::UserBuried,
        _ => return None,
    };
    Some(Card {
        id: c.id,
        ctype,
        queue,
        due: c.due,
        interval: c.interval,
        ease_factor: c.ease_factor,
        reps: c.reps,
        lapses: c.lapses,
        remaining_steps: c.remaining_steps,
        original_position: (c.has_original_position != 0).then_some(c.original_position),
        memory_state: (c.has_memory_state != 0).then_some(FsrsMemoryState {
            stability: c.stability,
            difficulty: c.difficulty,
        }),
        desired_retention: (c.has_desired_retention != 0).then_some(c.desired_retention),
        decay: (c.has_decay != 0).then_some(c.decay),
        last_review_time: (c.has_last_review_time != 0).then_some(c.last_review_time),
    })
}

fn card_to_c(c: &Card) -> AkCard {
    AkCard {
        id: c.id,
        last_review_time: c.last_review_time.unwrap_or(0),
        due: c.due,
        interval: c.interval,
        reps: c.reps,
        lapses: c.lapses,
        remaining_steps: c.remaining_steps,
        original_position: c.original_position.unwrap_or(0),
        stability: c.memory_state.map(|m| m.stability).unwrap_or(0.0),
        difficulty: c.memory_state.map(|m| m.difficulty).unwrap_or(0.0),
        desired_retention: c.desired_retention.unwrap_or(0.0),
        decay: c.decay.unwrap_or(0.0),
        ease_factor: c.ease_factor,
        ctype: c.ctype as u8,
        queue: c.queue as i8,
        has_original_position: c.original_position.is_some() as u8,
        has_memory_state: c.memory_state.is_some() as u8,
        has_desired_retention: c.desired_retention.is_some() as u8,
        has_decay: c.decay.is_some() as u8,
        has_last_review_time: c.last_review_time.is_some() as u8,
    }
}

fn config_from_c(c: &AkConfig) -> Option<(DeckConfig<'_>, CollectionSched)> {
    let nl = c.n_learn_steps as usize;
    let nr = c.n_relearn_steps as usize;
    let nf = c.n_fsrs_params as usize;
    if nl > AK_MAX_STEPS || nr > AK_MAX_STEPS || !matches!(nf, 0 | 17 | 19 | 21) {
        return None;
    }
    Some((
        DeckConfig {
            learn_steps: &c.learn_steps[..nl],
            relearn_steps: &c.relearn_steps[..nr],
            graduating_interval_good: c.graduating_interval_good,
            graduating_interval_easy: c.graduating_interval_easy,
            initial_ease: c.initial_ease,
            hard_multiplier: c.hard_multiplier,
            easy_multiplier: c.easy_multiplier,
            interval_multiplier: c.interval_multiplier,
            maximum_review_interval: c.maximum_review_interval,
            leech_threshold: c.leech_threshold,
            leech_suspend: c.leech_suspend != 0,
            lapse_multiplier: c.lapse_multiplier,
            minimum_lapse_interval: c.minimum_lapse_interval,
            cap_answer_time_to_secs: c.cap_answer_time_to_secs,
            fsrs_params: &c.fsrs_params[..nf],
            desired_retention: c.desired_retention,
        },
        CollectionSched {
            fsrs_enabled: c.fsrs_enabled != 0,
            fsrs_short_term_with_steps: c.fsrs_short_term_with_steps != 0,
        },
    ))
}

fn timing_from_c(t: &AkTiming) -> SchedTimingToday {
    SchedTimingToday { now: t.now, days_elapsed: t.days_elapsed, next_day_at: t.next_day_at }
}

fn err_code(e: answer::AnswerError) -> i32 {
    match e {
        answer::AnswerError::MissingMemoryState => AK_ERR_MISSING_MEMORY_STATE,
        answer::AnswerError::InvalidFsrsParams => AK_ERR_INVALID_FSRS_PARAMS,
    }
}

/// Anki's "today" for the collection at `now` (seconds), with the reader's UTC
/// offset in minutes west.
#[no_mangle]
pub extern "C" fn ak_timing(cutoff: *const AkDayCutoff, now: i64, current_mins_west: i32, out: *mut AkTiming) -> i32 {
    let (Some(c), Some(out)) = (unsafe { cutoff.as_ref() }, unsafe { out.as_mut() }) else {
        return AK_ERR_ARG;
    };
    let cutoff = DayCutoff {
        creation_secs: c.creation_secs,
        creation_mins_west: (c.has_creation_mins_west != 0).then_some(c.creation_mins_west),
        rollover_hour: (c.has_rollover_hour != 0).then_some(c.rollover_hour),
    };
    let t = timing::sched_timing_today(&cutoff, now, current_mins_west);
    *out = AkTiming { now: t.now, next_day_at: t.next_day_at, days_elapsed: t.days_elapsed };
    AK_OK
}

/// Answer a card with rating 1-4 at `answered_at_ms`. `timing` must be for the
/// same instant. Writes the new card and its revlog row.
#[no_mangle]
pub extern "C" fn ak_answer(
    card: *const AkCard,
    config: *const AkConfig,
    timing: *const AkTiming,
    rating: u8,
    answered_at_ms: i64,
    milliseconds_taken: u32,
    out_card: *mut AkCard,
    out_revlog: *mut AkRevlog,
) -> i32 {
    let (Some(card), Some(config), Some(timing), Some(out_card), Some(out_revlog)) = (
        unsafe { card.as_ref() },
        unsafe { config.as_ref() },
        unsafe { timing.as_ref() },
        unsafe { out_card.as_mut() },
        unsafe { out_revlog.as_mut() },
    ) else {
        return AK_ERR_ARG;
    };
    let (Some(card), Some((deck, sched)), Some(rating)) =
        (card_from_c(card), config_from_c(config), Rating::from_number(rating))
    else {
        return AK_ERR_ARG;
    };
    match answer::answer_card(card, deck, sched, timing_from_c(timing), rating, answered_at_ms, milliseconds_taken) {
        Ok(a) => {
            *out_card = card_to_c(&a.card);
            *out_revlog = AkRevlog {
                id: a.revlog.id,
                cid: a.revlog.cid,
                interval: a.revlog.interval,
                last_interval: a.revlog.last_interval,
                ease_factor: a.revlog.ease_factor,
                taken_millis: a.revlog.taken_millis,
                button_chosen: a.revlog.button_chosen,
                review_kind: a.revlog.review_kind as u8,
                leeched: a.leeched as u8,
            };
            AK_OK
        }
        Err(e) => err_code(e),
    }
}

/// Seconds until the card would show again for Again/Hard/Good/Easy (button labels).
#[no_mangle]
pub extern "C" fn ak_next_intervals(
    card: *const AkCard,
    config: *const AkConfig,
    timing: *const AkTiming,
    out_secs: *mut u32,
) -> i32 {
    let (Some(card), Some(config), Some(timing)) =
        (unsafe { card.as_ref() }, unsafe { config.as_ref() }, unsafe { timing.as_ref() })
    else {
        return AK_ERR_ARG;
    };
    if out_secs.is_null() {
        return AK_ERR_ARG;
    }
    let (Some(card), Some((deck, sched))) = (card_from_c(card), config_from_c(config)) else {
        return AK_ERR_ARG;
    };
    match answer::next_intervals(card, deck, sched, timing_from_c(timing)) {
        Ok(v) => {
            let out = unsafe { core::slice::from_raw_parts_mut(out_secs, 4) };
            out.copy_from_slice(&v);
            AK_OK
        }
        Err(e) => err_code(e),
    }
}
