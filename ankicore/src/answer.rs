// Port of Anki 26.09.5 rslib/src/scheduler/answering/{mod,current,learning,review,
// relearning,revlog}.rs for cards in their home deck. Function bodies follow the
// originals; database access is replaced by the values the caller passes in.
#[allow(unused_imports)]
use crate::mathx::F32Ext;

use rand::rngs::StdRng;
use rand::Rng;
use rand::SeedableRng;

use crate::card::{Card, CardQueue, CardType};
use crate::fsrs::{NextStates, FSRS, FSRS5_DEFAULT_DECAY, FSRS6_DEFAULT_DECAY};
use crate::revlog::{RevlogEntry, RevlogReviewKind};
use crate::states::steps::LearningSteps;
use crate::states::{
    CardState, IntervalKind, LearnState, NewState, NormalState, RelearnState, ReviewState,
    SchedulingStates, StateContext,
};
use crate::timing::SchedTimingToday;

/// The deck options (DeckConfig.inner) the scheduler reads.
#[derive(Debug, Clone, Copy)]
pub struct DeckConfig<'a> {
    pub learn_steps: &'a [f32],
    pub relearn_steps: &'a [f32],
    pub graduating_interval_good: u32,
    pub graduating_interval_easy: u32,
    pub initial_ease: f32,
    pub hard_multiplier: f32,
    pub easy_multiplier: f32,
    pub interval_multiplier: f32,
    pub maximum_review_interval: u32,
    pub leech_threshold: u32,
    pub leech_suspend: bool,
    pub lapse_multiplier: f32,
    pub minimum_lapse_interval: u32,
    pub cap_answer_time_to_secs: u32,
    /// config.fsrs_params(): the 6.0 params, else 5.0, else 4.x (0, 17, 19 or 21 values).
    pub fsrs_params: &'a [f32],
    /// home_deck.effective_desired_retention(&config).
    pub desired_retention: f32,
}

/// Collection-wide settings.
#[derive(Debug, Clone, Copy)]
pub struct CollectionSched {
    pub fsrs_enabled: bool,
    pub fsrs_short_term_with_steps: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rating {
    Again,
    Hard,
    Good,
    Easy,
}

impl Rating {
    pub fn from_number(n: u8) -> Option<Rating> {
        match n {
            1 => Some(Rating::Again),
            2 => Some(Rating::Hard),
            3 => Some(Rating::Good),
            4 => Some(Rating::Easy),
            _ => None,
        }
    }
    fn as_number(self) -> u8 {
        match self {
            Rating::Again => 1,
            Rating::Hard => 2,
            Rating::Good => 3,
            Rating::Easy => 4,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AnswerError {
    /// FSRS is on but a non-new card has no memory state (Anki would rebuild it
    /// from the review history, which the reader does not have).
    MissingMemoryState,
    InvalidFsrsParams,
}

struct CardStateUpdater<'a> {
    card: Card,
    config: DeckConfig<'a>,
    timing: SchedTimingToday,
    now: i64,
    fuzz_seed: Option<u64>,
    fsrs_next_states: Option<NextStates>,
    desired_retention: Option<f32>,
    fsrs_short_term_with_steps: bool,
    fsrs_allow_short_term: bool,
}

impl<'a> CardStateUpdater<'a> {
    // mod.rs Collection::card_state_updater
    fn new(
        mut card: Card,
        config: DeckConfig<'a>,
        sched: CollectionSched,
        timing: SchedTimingToday,
    ) -> Result<Self, AnswerError> {
        let desired_retention = config.desired_retention;
        let fsrs_enabled = sched.fsrs_enabled;
        let fsrs_next_states = if fsrs_enabled {
            let params = config.fsrs_params;
            let fsrs = FSRS::new(params).ok_or(AnswerError::InvalidFsrsParams)?;
            card.decay = Some(get_decay_from_params(params));
            // Anki computes a missing memory state here from the card's review history,
            // or from its interval and ease (Card::set_memory_state): the exporter does
            // that and sends the state. With no history and no interval Anki leaves it
            // out and FSRS starts the card as new (a new card given a due date, a
            // learning card moved into an FSRS deck): the same here.
            if card.memory_state.is_none() && card.ctype != CardType::New && card.interval != 0 {
                return Err(AnswerError::MissingMemoryState);
            }
            let days_elapsed = if let Some(last_review_time) = card.last_review_time {
                elapsed_days_since(timing.next_day_at, last_review_time) as u32
            } else {
                // Anki falls back to the time of the last revlog entry; the
                // exporter fills last_review_time from it.
                0
            };
            Some(
                fsrs.next_states(card.memory_state.map(Into::into), desired_retention, days_elapsed)
                    .ok_or(AnswerError::InvalidFsrsParams)?,
            )
        } else {
            None
        };
        let desired_retention = fsrs_enabled.then_some(desired_retention);
        let fsrs_short_term_with_steps = sched.fsrs_short_term_with_steps;
        let fsrs_allow_short_term = if fsrs_enabled {
            let params = config.fsrs_params;
            if params.len() >= 19 {
                params[17] > 0.0 && params[18] > 0.0
            } else if params.is_empty() {
                true
            } else {
                false
            }
        } else {
            false
        };
        Ok(CardStateUpdater {
            fuzz_seed: get_fuzz_seed(&card, false),
            card,
            config,
            timing,
            now: timing.now,
            fsrs_next_states,
            desired_retention,
            fsrs_short_term_with_steps,
            fsrs_allow_short_term,
        })
    }

    fn state_context(&self) -> StateContext<'a> {
        StateContext {
            fuzz_factor: get_fuzz_factor(self.fuzz_seed),
            steps: LearningSteps::new(self.config.learn_steps),
            graduating_interval_good: self.config.graduating_interval_good,
            graduating_interval_easy: self.config.graduating_interval_easy,
            initial_ease_factor: self.config.initial_ease,
            hard_multiplier: self.config.hard_multiplier,
            easy_multiplier: self.config.easy_multiplier,
            interval_multiplier: self.config.interval_multiplier,
            maximum_review_interval: self.config.maximum_review_interval,
            leech_threshold: self.config.leech_threshold,
            load_balancer_ctx: None,
            relearn_steps: LearningSteps::new(self.config.relearn_steps),
            lapse_multiplier: self.config.lapse_multiplier,
            minimum_lapse_interval: self.config.minimum_lapse_interval,
            fsrs_next_states: self.fsrs_next_states,
            fsrs_short_term_with_steps_enabled: self.fsrs_short_term_with_steps,
            fsrs_allow_short_term: self.fsrs_allow_short_term,
        }
    }

    fn learn_steps(&self) -> LearningSteps<'a> {
        LearningSteps::new(self.config.learn_steps)
    }

    fn relearn_steps(&self) -> LearningSteps<'a> {
        LearningSteps::new(self.config.relearn_steps)
    }

    fn secs_until_rollover(&self) -> u32 {
        elapsed_secs_since(self.timing.next_day_at, self.now) as u32
    }

    // current.rs (normal decks only)
    fn current_card_state(&self) -> CardState {
        let due = if matches!(self.card.ctype, CardType::Review) {
            self.card.due.min(self.timing.days_elapsed as i32)
        } else {
            self.card.due
        };
        self.normal_study_state(due).into()
    }

    fn normal_study_state(&self, due: i32) -> NormalState {
        let interval = self.card.interval;
        let lapses = self.card.lapses;
        let ease_factor = self.card.ease_factor();
        let remaining_steps = self.card.remaining_steps();
        let memory_state = self.card.memory_state;
        let elapsed_secs = |last_ivl: u32| match self.card.queue {
            CardQueue::Learn => {
                let last_ivl_with_fuzz = self.learning_ivl_with_fuzz(
                    get_fuzz_seed_for_id_and_reps(self.card.id, self.card.reps.wrapping_sub(1)),
                    last_ivl,
                );
                let last_answered_time = due as i64 - last_ivl_with_fuzz as i64;
                (self.now - last_answered_time) as u32
            }
            CardQueue::DayLearn => {
                let days_since_col_creation = self.timing.days_elapsed as i32;
                let last_ivl_as_days = (last_ivl / 86_400).max(1) as i32;
                let elapsed_days = days_since_col_creation - due + last_ivl_as_days;
                (elapsed_days * 86_400) as u32
            }
            _ => 0,
        };
        match self.card.ctype {
            CardType::New => NormalState::New(NewState { position: due.max(0) as u32 }),
            CardType::Learn => {
                let last_ivl = self.learn_steps().current_delay_secs(remaining_steps);
                LearnState {
                    scheduled_secs: last_ivl,
                    remaining_steps,
                    elapsed_secs: elapsed_secs(last_ivl),
                    memory_state,
                }
            }
            .into(),
            CardType::Review => ReviewState {
                scheduled_days: interval,
                elapsed_days: ((interval as i32) - (due - self.timing.days_elapsed as i32)).max(0) as u32,
                ease_factor,
                lapses,
                leeched: false,
                memory_state,
            }
            .into(),
            CardType::Relearn => {
                let last_ivl = self.relearn_steps().current_delay_secs(remaining_steps);
                RelearnState {
                    learning: LearnState {
                        scheduled_secs: last_ivl,
                        elapsed_secs: elapsed_secs(last_ivl),
                        remaining_steps,
                        memory_state,
                    },
                    review: ReviewState {
                        scheduled_days: interval,
                        elapsed_days: interval,
                        ease_factor,
                        lapses,
                        leeched: false,
                        memory_state,
                    },
                }
            }
            .into(),
        }
    }

    // mod.rs apply_study_state / apply_normal_study_state
    fn apply_study_state(&mut self, current: CardState, next: CardState) -> RevlogEntryPartial {
        let CardState::Normal(next) = next;
        self.card.reps += 1;
        self.card.desired_retention = self.desired_retention;
        let revlog = match next {
            NormalState::New(next) => self.apply_new_state(current, next),
            NormalState::Learning(next) => self.apply_learning_state(current, next),
            NormalState::Review(next) => self.apply_review_state(current, next),
            NormalState::Relearning(next) => self.apply_relearning_state(current, next),
        };
        if next.leeched() && self.config.leech_suspend {
            self.card.queue = CardQueue::Suspended;
        }
        revlog
    }

    // learning.rs
    fn apply_new_state(&mut self, current: CardState, next: NewState) -> RevlogEntryPartial {
        self.card.ctype = CardType::New;
        self.card.queue = CardQueue::New;
        self.card.due = next.position as i32;
        self.card.original_position = None;
        self.card.memory_state = None;
        RevlogEntryPartial::new(
            current,
            next.into(),
            self.card.memory_state.map(|d| d.difficulty_shifted()).unwrap_or_default(),
            self.secs_until_rollover(),
        )
    }

    fn apply_learning_state(&mut self, current: CardState, next: LearnState) -> RevlogEntryPartial {
        self.card.remaining_steps = next.remaining_steps;
        self.card.ctype = CardType::Learn;
        if let Some(position) = current.new_position() {
            self.card.original_position = Some(position)
        }
        self.card.memory_state = next.memory_state;
        let interval = next.interval_kind().maybe_as_days(self.secs_until_rollover());
        match interval {
            IntervalKind::InSecs(secs) => {
                self.card.queue = CardQueue::Learn;
                self.card.due = self.fuzzed_next_learning_timestamp(secs);
            }
            IntervalKind::InDays(days) => {
                self.card.queue = CardQueue::DayLearn;
                self.card.due = (self.timing.days_elapsed + days) as i32;
            }
        }
        RevlogEntryPartial::new(
            current,
            next.into(),
            self.card.memory_state.map(|d| d.difficulty_shifted()).unwrap_or_default(),
            self.secs_until_rollover(),
        )
    }

    fn fuzzed_next_learning_timestamp(&self, secs: u32) -> i32 {
        self.now as i32 + self.learning_ivl_with_fuzz(self.fuzz_seed, secs) as i32
    }

    fn learning_ivl_with_fuzz(&self, input_seed: Option<u64>, secs: u32) -> u32 {
        if let Some(seed) = input_seed {
            let mut rng = StdRng::seed_from_u64(seed);
            let upper_exclusive = secs + ((secs as f32) * 0.25).min(300.0).floor() as u32;
            if secs >= upper_exclusive {
                secs
            } else {
                rng.random_range(secs..upper_exclusive)
            }
        } else {
            secs
        }
    }

    // review.rs
    fn apply_review_state(&mut self, current: CardState, next: ReviewState) -> RevlogEntryPartial {
        self.card.queue = CardQueue::Review;
        self.card.ctype = CardType::Review;
        self.card.interval = next.scheduled_days;
        self.card.due = (self.timing.days_elapsed + next.scheduled_days) as i32;
        self.card.ease_factor = (next.ease_factor * 1000.0).round() as u16;
        self.card.lapses = next.lapses;
        self.card.remaining_steps = 0;
        if let Some(position) = current.new_position() {
            self.card.original_position = Some(position)
        }
        self.card.memory_state = next.memory_state;
        RevlogEntryPartial::new(
            current,
            next.into(),
            self.card.memory_state.map(|d| d.difficulty_shifted()).unwrap_or(next.ease_factor),
            self.secs_until_rollover(),
        )
    }

    // relearning.rs
    fn apply_relearning_state(&mut self, current: CardState, next: RelearnState) -> RevlogEntryPartial {
        self.card.interval = next.review.scheduled_days;
        self.card.remaining_steps = next.learning.remaining_steps;
        self.card.ctype = CardType::Relearn;
        self.card.lapses = next.review.lapses;
        self.card.ease_factor = (next.review.ease_factor * 1000.0).round() as u16;
        if let Some(position) = current.new_position() {
            self.card.original_position = Some(position)
        }
        self.card.memory_state = next.learning.memory_state;
        let interval = next.interval_kind().maybe_as_days(self.secs_until_rollover());
        match interval {
            IntervalKind::InSecs(secs) => {
                self.card.queue = CardQueue::Learn;
                self.card.due = self.fuzzed_next_learning_timestamp(secs);
            }
            IntervalKind::InDays(days) => {
                self.card.queue = CardQueue::DayLearn;
                self.card.due = (self.timing.days_elapsed + days) as i32;
            }
        }
        RevlogEntryPartial::new(
            current,
            next.into(),
            self.card.memory_state.map(|d| d.difficulty_shifted()).unwrap_or(next.review.ease_factor),
            self.secs_until_rollover(),
        )
    }
}

// revlog.rs
struct RevlogEntryPartial {
    interval: IntervalKind,
    last_interval: IntervalKind,
    ease_factor: f32,
    review_kind: RevlogReviewKind,
}

impl RevlogEntryPartial {
    fn new(current: CardState, next: CardState, ease_factor: f32, secs_until_rollover: u32) -> Self {
        let next_interval = next.interval_kind().maybe_as_days(secs_until_rollover);
        let current_interval = current.interval_kind().maybe_as_days(secs_until_rollover);
        RevlogEntryPartial {
            interval: next_interval,
            last_interval: current_interval,
            ease_factor,
            review_kind: current.revlog_kind(),
        }
    }

    fn into_revlog_entry(self, cid: i64, button_chosen: u8, answered_at_ms: i64, taken_millis: u32) -> RevlogEntry {
        RevlogEntry {
            id: answered_at_ms,
            cid,
            button_chosen,
            interval: self.interval.as_revlog_interval(),
            last_interval: self.last_interval.as_revlog_interval(),
            ease_factor: (self.ease_factor * 1000.0).round() as u32,
            taken_millis,
            review_kind: self.review_kind,
        }
    }
}

fn elapsed_days_since(this: i64, other: i64) -> u64 {
    (this - other).max(0) as u64 / 86_400
}

fn elapsed_secs_since(this: i64, other: i64) -> i64 {
    this - other
}

pub(crate) fn get_decay_from_params(params: &[f32]) -> f32 {
    if params.is_empty() {
        FSRS6_DEFAULT_DECAY
    } else if params.len() < 21 {
        FSRS5_DEFAULT_DECAY
    } else {
        params[20]
    }
}

fn get_fuzz_seed(card: &Card, for_reschedule: bool) -> Option<u64> {
    let reps = if for_reschedule { card.reps.saturating_sub(1) } else { card.reps };
    get_fuzz_seed_for_id_and_reps(card.id, reps)
}

fn get_fuzz_seed_for_id_and_reps(card_id: i64, card_reps: u32) -> Option<u64> {
    Some((card_id as u64).wrapping_add(card_reps as u64))
}

fn get_fuzz_factor(seed: Option<u64>) -> Option<f32> {
    seed.map(|s| StdRng::seed_from_u64(s).random_range(0.0..1.0))
}

fn pick(states: &SchedulingStates, rating: Rating) -> CardState {
    match rating {
        Rating::Again => states.again,
        Rating::Hard => states.hard,
        Rating::Good => states.good,
        Rating::Easy => states.easy,
    }
}

pub struct Answered {
    pub card: Card,
    pub revlog: RevlogEntry,
    pub leeched: bool,
}

/// Collection::answer_card_inner for one card, answered at `answered_at_ms`.
/// `timing` must be sched_timing_today() for the same instant.
pub fn answer_card(
    card: Card,
    config: DeckConfig,
    sched: CollectionSched,
    timing: SchedTimingToday,
    rating: Rating,
    answered_at_ms: i64,
    milliseconds_taken: u32,
) -> Result<Answered, AnswerError> {
    let mut updater = CardStateUpdater::new(card, config, sched, timing)?;
    let taken = milliseconds_taken.min(config.cap_answer_time_to_secs.saturating_mul(1000));
    let current = updater.current_card_state();
    let states = current.next_states(&updater.state_context());
    let next = pick(&states, rating);
    let partial = updater.apply_study_state(current, next);
    let revlog = partial.into_revlog_entry(updater.card.id, rating.as_number(), answered_at_ms, taken);
    let mut card = updater.card;
    card.last_review_time = Some(answered_at_ms.div_euclid(1000));
    round_as_stored(&mut card);
    Ok(Answered { card, revlog, leeched: next.leeched() })
}

// storage/card/data.rs CardData::convert_to_json: what a saved card holds.
fn round_as_stored(card: &mut Card) {
    if let Some(m) = &mut card.memory_state {
        round_to_places(&mut m.stability, 4);
        round_to_places(&mut m.difficulty, 3);
    }
    if let Some(v) = &mut card.desired_retention {
        round_to_places(v, 2);
    }
    if let Some(v) = &mut card.decay {
        round_to_places(v, 3);
    }
}

fn round_to_places(value: &mut f32, decimal_places: u32) {
    let factor = 10_f32.powi(decimal_places as i32);
    *value = (*value * factor).round() / factor;
}

/// The time until each button's next showing, in seconds, as Anki shows on the
/// answer buttons (learning steps that pass the day cutoff count as days).
pub fn next_intervals(
    card: Card,
    config: DeckConfig,
    sched: CollectionSched,
    timing: SchedTimingToday,
) -> Result<[u32; 4], AnswerError> {
    let updater = CardStateUpdater::new(card, config, sched, timing)?;
    let states = updater.current_card_state().next_states(&updater.state_context());
    let r = updater.secs_until_rollover();
    let s = |c: CardState| c.interval_kind().maybe_as_days(r).as_seconds();
    Ok([s(states.again), s(states.hard), s(states.good), s(states.easy)])
}

