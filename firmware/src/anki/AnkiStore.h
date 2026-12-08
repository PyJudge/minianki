#pragma once

#include <HalStorage.h>
#include <ankicore.h>

#include <cstdint>
#include <string>
#include <vector>

// Data of an Anki export on the SD card (see miniAnki docs/DESIGN.md, format 5):
//   /anki/export.json            what does not change: collection settings, presets, the deck list
//   /anki/state.json             all of today's data: the day, study counts, practice lists, buried notes
//                                (written by the add-on with the export, then by the reader)
//   /anki/decks/<deck id>/cards.bin   CardRecord (96 bytes) per card of the deck
//   /anki/decks/<deck id>/text.bin    question/answer XHTML, addressed by textOffset
//   /anki/decks/<deck id>/<2 hex>/<hash>.png and .pxc
//                                the deck's card images (<2 hex>: the first two characters of the image's name)
//   /anki/reviews.log            answers, flag changes and deletions since the last sync (append only)
// A card's index counts through the decks in export order (Deck::first + its place in the deck).
// Scheduling itself is done by ankicore (Anki's own Rust code).
namespace anki {

constexpr const char* LAUNCHER_EXT = ".x3anki";
constexpr const char* LAUNCHER_PATH = "/Anki.x3anki";

// Writes the launcher file when it is missing, so the decks open without an export.
void ensureLauncher();
// Makes the next "reader" restart (and a wake) open the decks: File Transfer and
// the USB drive reboot when they end.
void returnToDecksAfterRestart();
// At boot, after the reader went down inside a deck (a power cut can leave cards.bin
// behind reviews.log): loads the decks once, which redoes the log's last change
// (Store::repairLastWrite) before File Transfer or the USB drive can hand the files out.
void repairAfterRestart();
// Join Network reboots first on boards without touch (X3, X4, X4C) for a fresh heap:
// whether File Transfer was opened from the decks survives that reboot here.
void setReturnAfterJoin(bool toDecks);
bool takeReturnAfterJoin();
// Memory: boards with PSRAM (X4 Pro, X4C) keep their behaviour; without it (X3,
// X4) a large allocation is checked first, since a failed one stops the device.
bool hasPsram();
// True with PSRAM, else when `bytes` fit the largest internal block with room
// left for a card layout.
bool canAllocate(size_t bytes);
constexpr uint16_t FLAG_MARKED = 1;  // CardRecord::flags: the card carries an Anki flag
// CardRecord::flags: the card's note was deleted on the reader (Undo clears it;
// the add-on deletes the note in Anki when it merges the log).
constexpr uint16_t FLAG_DELETED = 2;

// Naturally aligned (no packing): AkCard is 8-aligned and passed to ankicore.
struct CardRecord {
  AkCard card;
  int64_t noteId;
  uint16_t deck;  // index in export.json "decks": set when the record is read (the file's value is not used)
  uint16_t flags;
  uint32_t textOffset;
  uint32_t mtime;  // Anki's card mod (s): orders reviews due the same day
  uint16_t ord;    // template index: orders new cards
  uint16_t padding;
};
static_assert(sizeof(AkCard) == 72, "AkCard layout must match ankicore");
static_assert(sizeof(CardRecord) == 96, "cards.bin record size");

// A card in a deck's practice list.
struct MistakeRef {
  size_t deck;
  uint32_t card;
};

// Anki's ReviewMix (deck options > Display order): how new cards, or interday
// learning, are ordered against reviews. Unknown values count as Mix.
enum class ReviewMix : uint8_t { Mix = 0, AfterReviews = 1, BeforeReviews = 2 };

struct Preset {
  AkConfig config{};
  uint16_t newPerDay = 20;
  uint16_t reviewsPerDay = 200;
  bool buryNew = false;
  bool buryReviews = false;
  bool buryInterday = false;
  ReviewMix newMix = ReviewMix::Mix;       // New/review order
  ReviewMix interdayMix = ReviewMix::Mix;  // Interday learning/review order
};

struct Deck {
  std::string name;
  int64_t id = 0;  // Anki's deck id: its folder is /anki/decks/<id>
  uint16_t preset = 0;
  uint32_t first = 0;  // index of its first card: the cards of the decks before it
  uint32_t count = 0;
  uint32_t day = 0;  // Anki's day its card files were made: cards exported buried wait until it is over
  // Studied today (state.json). Negative after Anki's custom
  // study "increase today's limit" (rslib/src/decks/stats.rs extend_limits).
  int32_t newDone = 0;
  int32_t reviewsDone = 0;
  // The deck's own limits ("This deck" / "Today only" in Anki), -1 = none.
  int32_t newLimit = -1;
  int32_t reviewLimit = -1;
  int32_t newLimitToday = -1;  // valid on the export's day only (export.json "today")
  int32_t reviewLimitToday = -1;
  // The practice list ("New and missed"): card indices answered Again today or
  // new cards studied today, in the order they joined (key "mistakes").
  std::vector<uint32_t> mistakes;
  // Those of them answered Good in practice since their round began:
  // left out of practice until the round starts over.
  std::vector<uint32_t> practiced;
};

struct DueCounts {
  uint32_t newCards = 0;
  uint32_t learning = 0;
  uint32_t reviews = 0;
};

// What a deck may still show today (rslib/src/decks/limits.rs RemainingLimits).
struct Remaining {
  uint32_t review = UINT32_MAX;
  uint32_t newCards = UINT32_MAX;
  bool capNewToReview = false;
  void capTo(const Remaining& o) {
    review = review < o.review ? review : o.review;
    newCards = newCards < o.newCards ? newCards : o.newCards;
  }
  // Takes one card; a review also lowers the new limit when new cards follow the review limit.
  void takeReview() {
    if (review) review--;
    if (capNewToReview && newCards > review) newCards = review;
  }
  void takeNew() {
    if (newCards) newCards--;
  }
};

class Store {
 public:
  // Reads export.json and today's state (state.json). False with lastError() set on failure.
  bool load();
  const char* lastError() const { return error_; }
  bool clockUsable() const { return clockUsable_; }

  const std::vector<Deck>& decks() const { return decks_; }
  Deck& deck(size_t i) { return decks_[i]; }
  const Preset& presetFor(const Deck& d) const { return presets_[d.preset]; }

  // Anki's "today" for the collection at the current time.
  AkTiming timingNow() const;
  int64_t nowMs() const;

  bool readCard(uint32_t index, CardRecord& out) const;
  // Every card of one deck in file order, through one open file (a whole-deck
  // pass with readCard() would reopen cards.bin for each card). False when
  // the deck's cards.bin cannot be read.
  template <typename Visit>
  bool forEachCard(size_t deckIndex, Visit&& visit) const {
    const Deck& d = decks_[deckIndex];
    if (d.count == 0) return true;  // a parent deck without cards has no folder
    HalFile f;
    if (!openCards(deckIndex, f)) return false;
    const bool unbury = unburyExported(deckIndex, timingNow());
    CardRecord r;
    for (uint32_t k = 0; k < d.count; k++) {
      if (f.read(&r, sizeof(r)) != static_cast<int>(sizeof(r))) return false;
      r.deck = static_cast<uint16_t>(deckIndex);
      if (unbury) restoreBuried(r.card);
      visit(d.first + k, r);
    }
    return true;
  }
  bool writeCard(uint32_t index, const CardRecord& rec) const;
  bool readSides(const CardRecord& rec, std::string& question, std::string& answer) const;
  // The answer below Anki's divider, without the question (empty when the
  // template has no divider).
  bool readAnswerOnly(const CardRecord& rec, std::string& out) const;
  // The folder the card's <img src> paths are relative to (/anki/decks/<deck id>/); empty for a card of no deck.
  std::string imageDir(uint32_t index) const;

  // Stands for every deck in subtree() and subtreeMistakes(); practice only.
  static constexpr size_t ALL_DECKS = 0xFFFF;
  // The deck and its subdecks ("Name" and "Name::..."), in export order, without
  // the decks deleted on the reader.
  std::vector<size_t> subtree(size_t deckIndex) const;
  // Deleted on the reader (an X line in reviews.log, or under such a deck),
  // or a deck with no cards of its own whose subdecks all are.
  bool hidden(size_t deckIndex) const { return hidden_[deckIndex]; }
  // Lines of reviews.log (A, F, D, not undone) for cards or notes of the deck's subtree:
  // what deleting it drops before the PC merges it. -1 when the SD card cannot be read,
  // NOT_COUNTED when the deck's ids do not fit in the free heap.
  static constexpr int NOT_COUNTED = -2;
  int unmergedLines(size_t deckIndex) const;
  // Deletes the deck and its subdecks from the reader: logs an X line, then hides them.
  bool deleteDeck(size_t deckIndex);
  // Counts Anki's deck list shows, per deck of the export (its subdecks included;
  // zero for a hidden deck), with every daily limit applied as rslib/src/decks/tree.rs
  // does. One pass: each deck's cards.bin is read once.
  std::vector<DueCounts> deckCounts(const AkTiming& t) const;
  // The deck's own limits left today (rslib/src/decks/limits.rs new_for_normal_deck_v3).
  Remaining remaining(size_t deckIndex, const AkTiming& t) const;
  // Limits for studying `deckIndex`: per deck of its subtree, each capped by its
  // parents (and by the decks above it with "apply all parent limits").
  std::vector<Remaining> sessionLimits(size_t deckIndex, const AkTiming& t) const;
  // Index of the deck's parent in the export, or -1.
  int parentOf(size_t deckIndex) const { return parent_[deckIndex]; }
  // Anki's learn-ahead: intraday learning due before now + this counts as due.
  uint32_t learnAheadSecs() const { return learnAheadSecs_; }

  // reviews.log: every line carries the next seq of this export.
  bool appendAnswer(const CardRecord& after, uint8_t rating, int64_t answeredMs, uint32_t takenMs, const AkRevlog& rl);
  bool appendFlag(int64_t cardId, bool marked);
  bool appendDelete(int64_t noteId);
  // Cancels the answer or note deletion logged with `seq` (the add-on drops it).
  bool appendUndo(uint32_t seq);
  uint32_t lastSeq() const { return seq_; }

  // Today's counts and mistakes; each call rolls the state over at a new day.
  // One answer: counts it as a new card or a review (when `counted`) and, on Again,
  // adds the card to the mistakes, with one state save when either changes (plus the
  // day rollover's). A new card is added too. Returns whether the card was newly added.
  // `buried`: the answer buried siblings (buryNote()), saved here too.
  bool noteAnswer(size_t deckIndex, bool counted, bool wasNew, bool mistake, uint32_t cardIndex, bool buried,
                  const AkTiming& t);
  // Takes back what noteAnswer() did for an answer of that `day` (its counts only
  // while it is still today), with one state save when anything changes
  // (`unburied`: unburyNote() was called for it).
  void takeBackAnswer(size_t deckIndex, bool counted, bool wasNew, bool addedToPractice, uint32_t cardIndex,
                      uint32_t day, bool unburied);
  // Anki's "bury siblings" (rslib/src/scheduler/bury_and_suspend.rs): after an
  // answer, the note's other cards of some kinds wait until tomorrow. Anki buries
  // them in the collection; cards.bin stays as exported, so here they are kept per
  // note for the day in state.json: leaving the deck or sleeping keeps them buried.
  static constexpr uint8_t BURY_NEW = 1, BURY_REVIEW = 2, BURY_INTERDAY = 4;
  // The kinds a deck's options bury (Anki's BuryMode::from_deck_config).
  static uint8_t buryMode(const Preset& p) {
    return (p.buryNew ? BURY_NEW : 0) | (p.buryReviews ? BURY_REVIEW : 0) | (p.buryInterday ? BURY_INTERDAY : 0);
  }
  // The kind of a card in `queue` that burying hides (0: never, e.g. learning).
  static uint8_t buryKind(int8_t queue) {
    return queue == 0 ? BURY_NEW : queue == 2 ? BURY_REVIEW : queue == 3 ? BURY_INTERDAY : 0;
  }
  static constexpr size_t MAX_BURIED_NOTES = 500;
  // Buries the note's cards of `kinds` (memory only: the answer's noteAnswer() saves
  // it). Returns the kinds newly buried: 0 when all were, or the day's list is full.
  uint8_t buryNote(int64_t noteId, uint8_t kinds, const AkTiming& t);
  // Takes back `kinds` that buryNote() added on that `day` (saved by takeBackAnswer();
  // on Undo, called once its write succeeded).
  void unburyNote(int64_t noteId, uint8_t kinds, uint32_t day);
  // Whether the note's card in `queue` is buried today (a list from before a new
  // day `t` buries nothing).
  bool buried(int64_t noteId, int8_t queue, const AkTiming& t) const;
  // Takes the cards out of the practice list with one state save, keeps in `cards`
  // only those that were there, and returns the reader's day of that list.
  uint32_t removeMistakes(std::vector<MistakeRef>& cards, const AkTiming& t);
  // Puts them back (one save), when the list is still that `day`'s.
  void restoreMistakes(const std::vector<MistakeRef>& cards, uint32_t day, const AkTiming& t);
  const std::vector<uint32_t>& mistakes(size_t deckIndex, const AkTiming& t);
  // Practice cards in the deck and its subdecks (ALL_DECKS: in every deck).
  size_t subtreeMistakes(size_t deckIndex, const AkTiming& t);
  // Marks a practice card as answered Good in practice (or no longer),
  // with one state save when that changes. A card not in the practice list is
  // not marked.
  void setPracticed(size_t deckIndex, uint32_t cardIndex, bool done, const AkTiming& t);
  // A new practice round of the deck and its subdecks: no card is practiced (one save).
  void clearPracticed(size_t deckIndex);

  // Card text size and font mode (0 = deck font, 1 = reader font), kept
  // outside /anki so a new export keeps them.
  static uint8_t cardFontPt();
  static void setCardFontPt(uint8_t pt);
  static uint8_t cardFontMode();
  static void setCardFontMode(uint8_t mode);
  // Shuffle new & missed: each practice round starts in random order (off by default).
  static bool practiceShuffle();
  static void setPracticeShuffle(bool on);
  // The deck being studied and its card on screen, so waking from sleep reopens them (-1 = none).
  struct Resume {
    int deck = -1;
    bool practice = false;
    std::string exportId;
    int card = -1;  // the card on screen when the reader went to sleep
  };
  static Resume resumePoint();
  static void setResumePoint(const Resume& r);
  const std::string& exportId() const { return exportId_; }

 private:
  // The deck holding card `index`, or -1.
  int deckOf(uint32_t index) const;
  // "/anki/decks/<deck id>/<name>" into `out`.
  void deckFile(size_t deckIndex, const char* name, char* out, size_t len) const;
  bool openCards(size_t deckIndex, HalFile& f) const;
  // Anki unburies every buried card when the day rolls over (rslib/src/scheduler/
  // bury_and_suspend.rs unbury_on_day_rollover): a card exported buried (queue -2
  // or -3) is read with its queue restored once the day its deck was written is over.
  bool unburyExported(size_t deckIndex, const AkTiming& t) const { return t.days_elapsed > decks_[deckIndex].day; }
  static void restoreBuried(AkCard& c);
  void rollDay(const AkTiming& t);
  // Today's data from state.json. False only when memory ran out reading a file that
  // is there: going on would let the next saveState() replace it with an empty day.
  bool loadState();
  // Writes to cards.bin what the last line of reviews.log says, when a power cut came
  // between the two writes (see load()).
  void repairLastWrite();
  bool saveState() const;
  // Reads reviews.log: the highest seq and the X lines (decks deleted on the reader).
  uint32_t readLogs();
  void hideSubtree(size_t deckIndex);
  void hideEmptyParents();
  // remaining(), capped by every deck above it when `allParents`.
  Remaining cappedByParents(size_t deckIndex, const AkTiming& t, bool allParents) const;
  // Appends "<kind>,<export id>,<seq><fields>" to reviews.log (`fields` ends with
  // "\n"). A seq above seq_ becomes seq_.
  bool appendLine(char kind, uint32_t seq, const char* fields, ...) __attribute__((format(printf, 4, 5)));

  std::vector<Preset> presets_;
  std::vector<Deck> decks_;
  std::vector<int16_t> parent_;  // parentOf(), filled by load()
  std::vector<bool> hidden_;     // hidden(), filled by load()
  AkDayCutoff cutoff_{};
  std::string exportId_;
  int64_t exportedAt_ = 0;
  uint32_t exportDay_ = 0;
  uint32_t todayDay_ = 0;
  struct BuriedNote {
    int64_t noteId;
    uint8_t kinds;  // BURY_*
  };
  std::vector<BuriedNote> buriedNotes_;  // today's, sorted by note, see buryNote()
  std::vector<BuriedNote>::iterator findBuried(int64_t noteId);
  std::vector<BuriedNote>::const_iterator findBuried(int64_t noteId) const;
  // Last seq logged. state.json's copy may lag (answers do not save it): load() takes
  // the higher of it and reviews.log's.
  uint32_t seq_ = 0;
  bool clockUsable_ = true;
  bool newIgnoresReviewLimit_ = false;
  bool applyAllParentLimits_ = false;
  uint32_t learnAheadSecs_ = 1200;
  const char* error_ = "";
};

// "1m", "10m", "3h", "4d", "2.1mo", "1.5y" like Anki's answer buttons.
void formatInterval(uint32_t secs, char* buf, size_t len);

// Current UTC offset of the reader's clock zone, in minutes west (Anki's convention).
int32_t localMinutesWest(int64_t now);

}  // namespace anki
