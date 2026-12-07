// From Anki 26.09.5 rslib/src/card/mod.rs (FsrsMemoryState) plus the card
// fields the scheduler reads and writes.
use crate::fsrs::MemoryState;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FsrsMemoryState {
    /// The expected memory stability, in days.
    pub stability: f32,
    /// A number in the range 1.0-10.0.
    pub difficulty: f32,
}

impl FsrsMemoryState {
    pub(crate) fn difficulty(&self) -> f32 {
        (self.difficulty - 1.0) / 9.0
    }
    pub(crate) fn difficulty_shifted(&self) -> f32 {
        self.difficulty() + 0.1
    }
}

impl From<FsrsMemoryState> for MemoryState {
    fn from(value: FsrsMemoryState) -> Self {
        MemoryState { stability: value.stability, difficulty: value.difficulty }
    }
}

impl From<MemoryState> for FsrsMemoryState {
    fn from(value: MemoryState) -> Self {
        FsrsMemoryState { stability: value.stability, difficulty: value.difficulty }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum CardType { New = 0, Learn = 1, Review = 2, Relearn = 3 }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i8)]
pub enum CardQueue {
    New = 0, Learn = 1, Review = 2, DayLearn = 3,
    Suspended = -1, SchedBuried = -2, UserBuried = -3,
}

/// The scheduling columns of Anki's `cards` table (home deck only).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Card {
    pub id: i64,
    pub ctype: CardType,
    pub queue: CardQueue,
    pub due: i32,
    pub interval: u32,
    pub ease_factor: u16,
    pub reps: u32,
    pub lapses: u32,
    pub remaining_steps: u32,
    pub original_position: Option<u32>,
    pub memory_state: Option<FsrsMemoryState>,
    pub desired_retention: Option<f32>,
    pub decay: Option<f32>,
    pub last_review_time: Option<i64>,
}

impl Card {
    pub fn remaining_steps(&self) -> u32 { self.remaining_steps % 1000 }
    pub fn ease_factor(&self) -> f32 { (self.ease_factor as f32) / 1000.0 }
}
