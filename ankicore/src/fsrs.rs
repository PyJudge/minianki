//! FSRS scalar model, copied from the `fsrs` crate 6.6.2 (the version Anki 26.09.5 links).
//! Copied verbatim: model.rs lines 217-334 and parameter_clipper.rs clip_parameters_in_place.
//! Adapted: check_and_fill_parameters / FSRS::new / next_states use fixed arrays (no allocator).
#![allow(clippy::excessive_precision)]
#[allow(unused_imports)]
use crate::mathx::F32Ext;

pub(crate) const S_MIN: f32 = 0.001;
pub(crate) const S_MAX: f32 = 36500.0;
pub(crate) const D_MIN: f32 = 1.0;
pub(crate) const D_MAX: f32 = 10.0;
pub(crate) const INIT_S_MAX: f32 = 100.0;
pub const FSRS5_DEFAULT_DECAY: f32 = 0.5;
pub const FSRS6_DEFAULT_DECAY: f32 = 0.1542;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MemoryState {
    pub stability: f32,
    pub difficulty: f32,
}
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ItemState {
    pub memory: MemoryState,
    pub interval: f32,
}
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct NextStates {
    pub again: ItemState,
    pub hard: ItemState,
    pub good: ItemState,
    pub easy: ItemState,
}

pub static DEFAULT_PARAMETERS: [f32; 21] = [
    0.212,
    1.2931,
    2.3065,
    8.2956,
    6.4133,
    0.8334,
    3.0194,
    0.001,
    1.8722,
    0.1666,
    0.796,
    1.4835,
    0.0614,
    0.2629,
    1.6483,
    0.6014,
    1.8729,
    0.5425,
    0.0912,
    0.0658,
    FSRS6_DEFAULT_DECAY,
];

// ---- fsrs 6.6.2 model.rs (verbatim) ----
#[inline]
pub(crate) fn power_forgetting_curve(w: &[f32], t: f32, s: f32) -> f32 {
    let decay = -w[20];
    let factor = (0.9f32.ln() / decay).exp() - 1.0;
    (t / s * factor + 1.0).powf(decay)
}

#[inline]
pub(crate) fn next_interval(w: &[f32], stability: f32, desired_retention: f32) -> f32 {
    let decay = -w[20];
    let factor = (0.9f32.ln() / decay).exp() - 1.0;
    stability / factor * (desired_retention.powf(1.0 / decay) - 1.0)
}

#[inline]
pub(crate) fn init_stability(w: &[f32], rating: usize) -> f32 {
    w[rating.saturating_sub(1).min(3)]
}

#[inline]
pub(crate) fn init_difficulty(w: &[f32], rating: usize) -> f32 {
    w[4] - (w[5] * rating.saturating_sub(1) as f32).exp() + 1.0
}

#[inline]
fn mean_reversion(w: &[f32], new_d: f32) -> f32 {
    w[7] * (init_difficulty(w, 4) - new_d) + new_d
}

#[inline]
fn linear_damping(delta_d: f32, old_d: f32) -> f32 {
    (10.0 - old_d) * delta_d / 9.0
}

#[inline]
pub(crate) fn next_difficulty(w: &[f32], difficulty: f32, rating: f32) -> f32 {
    let delta_d = -w[6] * (rating - 3.0);
    difficulty + linear_damping(delta_d, difficulty)
}

#[inline]
fn stability_after_success(w: &[f32], last_s: f32, last_d: f32, r: f32, rating: f32) -> f32 {
    let hard_penalty = if rating == 2.0 { w[15] } else { 1.0 };
    let easy_bonus = if rating == 4.0 { w[16] } else { 1.0 };
    last_s
        * (w[8].exp()
            * (11.0 - last_d)
            * last_s.powf(-w[9])
            * (((1.0 - r) * w[10]).exp() - 1.0)
            * hard_penalty
            * easy_bonus
            + 1.0)
}

#[inline]
fn stability_after_failure(w: &[f32], last_s: f32, last_d: f32, r: f32) -> f32 {
    let new_s = w[11]
        * last_d.powf(-w[12])
        * ((last_s + 1.0).powf(w[13]) - 1.0)
        * ((1.0 - r) * w[14]).exp();
    let new_s_min = last_s / (w[17] * w[18]).exp();
    new_s.min(new_s_min)
}

#[inline]
fn stability_short_term(w: &[f32], last_s: f32, rating: f32) -> f32 {
    let sinc = (w[17] * (rating - 3.0 + w[18])).exp() * last_s.powf(-w[19]);
    last_s * if rating >= 2.0 { sinc.max(1.0) } else { sinc }
}

fn step(w: &[f32], delta_t: f32, rating: f32, state: MemoryState, nth: usize) -> MemoryState {
    let last_s = state.stability.clamp(S_MIN, S_MAX);
    let last_d = state.difficulty.clamp(D_MIN, D_MAX);

    let retrievability = power_forgetting_curve(w, delta_t, last_s);
    let stability_after_success =
        stability_after_success(w, last_s, last_d, retrievability, rating);
    let stability_after_failure = stability_after_failure(w, last_s, last_d, retrievability);
    let stability_short_term = stability_short_term(w, last_s, rating);

    let mut new_s = if rating == 1.0 {
        stability_after_failure
    } else {
        stability_after_success
    };
    if delta_t == 0.0 {
        new_s = stability_short_term;
    }

    let mut new_d = next_difficulty(w, last_d, rating);
    new_d = mean_reversion(w, new_d).clamp(D_MIN, D_MAX);

    if nth == 0 && state.stability == 0.0 {
        let init_rating = (rating as u32).clamp(1, 4) as usize;
        new_s = init_stability(w, init_rating);
        new_d = init_difficulty(w, init_rating).clamp(D_MIN, D_MAX);
    }

    if rating == 0.0 {
        new_s = last_s;
        new_d = last_d;
    }

    MemoryState {
        stability: new_s.clamp(S_MIN, S_MAX),
        difficulty: new_d,
    }
}

/// Checks and fills the parameters with default values if necessary.
///
/// # Examples
///
/// ```
/// use fsrs::check_and_fill_parameters;
///
/// let fsrs = check_and_fill_parameters(&[]).expect("Empty parameters should be valid");
/// ```

// ---- fsrs 6.6.2 parameter_clipper.rs (verbatim) ----
pub(crate) fn clip_parameters_in_place(
    parameters: &mut [f32],
    num_relearning_steps: usize,
    enable_short_term: bool,
) {
    // PLS = w11 * D ^ -w12 * [(S + 1) ^ w13 - 1] * e ^ (w14 * (1 - R))
    // PLS * e ^ (num_relearning_steps * w17 * w18) should be <= S
    // Given D = 1, R = 0.7, S = 1, PLS is equal to w11 * (2 ^ w13 - 1) * e ^ (w14 * 0.3)
    // So num_relearning_steps * w17 * w18 + ln(w11) + ln(2 ^ w13 - 1) + w14 * 0.3 should be <= ln(1)
    // => num_relearning_steps * w17 * w18 <= - ln(w11) - ln(2 ^ w13 - 1) - w14 * 0.3
    // => w17 * w18 <= -[ln(w11) + ln(2 ^ w13 - 1) + w14 * 0.3] / num_relearning_steps
    let w17_w18_ceiling = if num_relearning_steps > 1 {
        (-(parameters[11].ln() + (2.0f32.powf(parameters[13]) - 1.0).ln() + parameters[14] * 0.3)
            / num_relearning_steps as f32)
            .max(0.01)
            .sqrt()
            .min(2.0)
    } else {
        2.0
    };
    let w19_floor = if enable_short_term { 0.01 } else { 0.0 };
    // https://regex101.com/r/21mXNI/1
    let clamps: [(f32, f32); 21] = [
        (S_MIN, INIT_S_MAX),
        (S_MIN, INIT_S_MAX),
        (S_MIN, INIT_S_MAX),
        (S_MIN, INIT_S_MAX),
        (D_MIN, D_MAX),
        (0.001, 4.0),
        (0.001, 4.0),
        (0.001, 0.75),
        (0.0, 4.5),
        (0.0, 0.8),
        (0.001, 3.5),
        (0.001, 5.0),
        (0.001, 0.25),
        (0.001, 0.9),
        (0.0, 4.0),
        (0.0, 1.0),
        (1.0, 6.0),
        (0.0, w17_w18_ceiling),
        (0.0, w17_w18_ceiling),
        (w19_floor, 0.8),
        (0.1, 0.8),
    ];

    parameters
        .iter_mut()
        .zip(clamps)
        .for_each(|(w, (low, high))| *w = w.clamp(low, high));
}

// ---- adapted from model.rs check_and_fill_parameters / FSRS::new (no Vec) ----
/// Returns None for an invalid parameter count or non-finite values, as fsrs does.
pub fn check_and_fill_parameters(parameters: &[f32]) -> Option<[f32; 21]> {
    let mut p = [0.0f32; 21];
    match parameters.len() {
        0 => p = DEFAULT_PARAMETERS,
        17 => {
            p[..17].copy_from_slice(parameters);
            p[4] = p[5].mul_add(2.0, p[4]);
            p[5] = p[5].mul_add(3.0, 1.0).ln() / 3.0;
            p[6] += 0.5;
            p[17] = 0.0;
            p[18] = 0.0;
            p[19] = 0.0;
            p[20] = FSRS5_DEFAULT_DECAY;
        }
        19 => {
            p[..19].copy_from_slice(parameters);
            p[19] = 0.0;
            p[20] = FSRS5_DEFAULT_DECAY;
        }
        21 => p.copy_from_slice(parameters),
        _ => return None,
    }
    if p.iter().any(|w| !w.is_finite()) {
        return None;
    }
    Some(p)
}

#[derive(Debug, Clone)]
pub struct FSRS {
    parameters: [f32; 21],
}

impl FSRS {
    /// FSRS::new: fill, then clip with ModelConfig::default() (1 relearning step, no short-term floor).
    pub fn new(parameters: &[f32]) -> Option<Self> {
        let mut p = check_and_fill_parameters(parameters)?;
        clip_parameters_in_place(&mut p, 1, Default::default());
        Some(Self { parameters: p })
    }

    pub fn parameters(&self) -> &[f32; 21] {
        &self.parameters
    }

    /// inference.rs next_states (6.6.2), returning None where fsrs returns Err.
    pub fn next_states(
        &self,
        current_memory_state: Option<MemoryState>,
        desired_retention: f32,
        days_elapsed: u32,
    ) -> Option<NextStates> {
        let (current_memory_state, nth) = if let Some(state) = current_memory_state {
            (state, 1)
        } else {
            (
                MemoryState {
                    stability: 0.0,
                    difficulty: 0.0,
                },
                0,
            )
        };
        let w = &self.parameters;
        let get = |rating: u32| -> Option<ItemState> {
            let memory = step(w, days_elapsed as f32, rating as f32, current_memory_state, nth);
            if !memory.stability.is_finite() || !memory.difficulty.is_finite() {
                return None;
            }
            let interval = next_interval(w, memory.stability, desired_retention);
            Some(ItemState { memory, interval })
        };
        Some(NextStates {
            again: get(1)?,
            hard: get(2)?,
            good: get(3)?,
            easy: get(4)?,
        })
    }
}
