// From Anki 26.09.5 rslib/src/revlog/mod.rs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
#[repr(u8)]
pub enum RevlogReviewKind {
    #[default]
    Learning = 0,
    Review = 1,
    Relearning = 2,
    Filtered = 3,
    Manual = 4,
    Rescheduled = 5,
}

/// One row of Anki's `revlog` table, without usn.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct RevlogEntry {
    pub id: i64,
    pub cid: i64,
    pub button_chosen: u8,
    pub interval: i32,
    pub last_interval: i32,
    pub ease_factor: u32,
    pub taken_millis: u32,
    pub review_kind: RevlogReviewKind,
}
