# Copied code

Source: Anki 26.09.5 (commit c2d0ab0), fsrs crate 6.6.2. Licences: AGPL-3.0-or-later (Anki), BSD-3-Clause (fsrs).

| file here | origin | changes |
|---|---|---|
| src/states/{steps,fuzz,learning,review,relearning,normal,new,interval_kind}.rs | rslib/src/scheduler/states/ | `use crate::mathx::F32Ext` added on top; review.rs/relearning.rs `fsrs::` -> `crate::fsrs::`; fuzz.rs `impl Collection` (get_fuzz_delta) removed |
| src/states/mod.rs | rslib/src/scheduler/states/mod.rs | filtered-deck states removed; load balancer stubbed (never moves a card) |
| src/answer.rs | rslib/src/scheduler/answering/{mod,current,learning,review,relearning,revlog}.rs, storage/card/data.rs (rounding) | database access replaced by arguments; home decks only |
| src/timing.rs | rslib/src/scheduler/timing.rs | chrono replaced by fixed-offset day arithmetic |
| src/fsrs.rs | fsrs model.rs lines 217-334, parameter_clipper.rs, inference.rs next_states | Vec replaced by fixed arrays |
| firmware src/activities/anki/AnkiReviewActivity.cpp `fnvHash`, `mixQueues`, `LearnOrder`, `buildQueue`, `nextQueue`, `undo` | rslib/src/scheduler/queue/builder/{mod,gathering,sorting,intersperser}.rs, queue/{learning,undo}.rs, storage/card/mod.rs (`review_order_sql`, `NewCardSorting`), the `fnvhash` SQL function | C++ port of the study queue: default gather/sort options only (`Deck`, `Template`, `Day`); no sibling burying at build; leftover learning cards shown at once. Checked by `tools/test_queue_order.py` |

To update for a new Anki version: diff the origin files between tags, apply, then run
`cargo test` and `python tools/oracle_compare.py` with that Anki version installed.
