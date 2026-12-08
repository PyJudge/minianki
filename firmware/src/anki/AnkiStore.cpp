#include "AnkiStore.h"

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HalMemory.h>
#include <HalStorage.h>
#include <Logging.h>

#include <algorithm>
#include <cinttypes>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>

#include "CrossPointState.h"
#include "util/DictHtmlPages.h"

namespace anki {

bool hasPsram() { return HalMemory::getPsramHeap().totalBytes > 0; }

bool canAllocate(const size_t bytes) {
  return hasPsram() || bytes + CARD_LAYOUT_MIN_MAX_ALLOC <= HalMemory::getInternalHeap().largestBlockBytes;
}

void ensureLauncher() {
  if (Storage.exists(LAUNCHER_PATH)) return;
  HalFile f = Storage.open(LAUNCHER_PATH, O_WRONLY | O_CREAT | O_TRUNC);
  if (!f) return;
  f.write(reinterpret_cast<const uint8_t*>("X3Anki\n"), 7);
  f.close();
}

void returnToDecksAfterRestart() {
  ensureLauncher();
  APP_STATE.openEpubPath = LAUNCHER_PATH;
  APP_STATE.saveToFile();
}

namespace {

constexpr const char* EXPORT_PATH = "/anki/export.json";
constexpr const char* DECKS_DIR = "/anki/decks";
constexpr int FORMAT_VERSION = 5;
constexpr const char* LOG_PATH = "/anki/reviews.log";
constexpr const char* STATE_PATH = "/anki/state.json";
constexpr const char* STATE_TMP_PATH = "/anki/state.json.tmp";
constexpr const char* FIRMWARE_PATH = "/anki/firmware.txt";
constexpr const char* SETTINGS_PATH = "/.crosspoint/anki.json";
constexpr size_t MAX_EXPORT_JSON = 96 * 1024;
constexpr size_t MAX_STATE_JSON = 32 * 1024;
constexpr size_t MAX_SIDE_BYTES = 48 * 1024;
constexpr uint8_t DEFAULT_CARD_FONT_PT = 18;

template <size_t N>
uint8_t readFloats(JsonArrayConst arr, float (&out)[N]) {
  uint8_t n = 0;
  for (JsonVariantConst v : arr) {
    if (n >= N) break;
    out[n++] = v.as<float>();
  }
  return n;
}

bool parsePreset(JsonObjectConst o, Preset& p) {
  AkConfig& c = p.config;
  c.n_learn_steps = readFloats(o["learn"].as<JsonArrayConst>(), c.learn_steps);
  c.n_relearn_steps = readFloats(o["relearn"].as<JsonArrayConst>(), c.relearn_steps);
  c.n_fsrs_params = readFloats(o["fsrs_params"].as<JsonArrayConst>(), c.fsrs_params);
  c.fsrs_enabled = o["fsrs"] | false;
  c.fsrs_short_term_with_steps = o["short_term_with_steps"] | false;
  c.leech_suspend = o["leech_suspend"] | false;
  c.graduating_interval_good = o["grad_good"] | 1u;
  c.graduating_interval_easy = o["grad_easy"] | 4u;
  c.maximum_review_interval = o["max_ivl"] | 36500u;
  c.leech_threshold = o["leech_threshold"] | 8u;
  c.minimum_lapse_interval = o["min_lapse_ivl"] | 1u;
  c.cap_answer_time_to_secs = o["cap_secs"] | 60u;
  c.initial_ease = o["initial_ease"] | 2.5f;
  c.hard_multiplier = o["hard_mult"] | 1.2f;
  c.easy_multiplier = o["easy_mult"] | 1.3f;
  c.interval_multiplier = o["ivl_mult"] | 1.0f;
  c.lapse_multiplier = o["lapse_mult"] | 0.0f;
  c.desired_retention = o["desired_retention"] | 0.9f;
  p.newPerDay = o["new_per_day"] | 20;
  p.reviewsPerDay = o["rev_per_day"] | 200;
  p.buryNew = o["bury_new"] | false;
  p.buryReviews = o["bury_rev"] | false;
  p.buryInterday = o["bury_interday"] | false;
  const auto mix = [](const unsigned v) { return v <= 2 ? static_cast<ReviewMix>(v) : ReviewMix::Mix; };
  p.newMix = mix(o["new_mix"] | 0u);
  p.interdayMix = mix(o["interday_mix"] | 0u);
  return c.n_fsrs_params == 0 || c.n_fsrs_params == 17 || c.n_fsrs_params == 19 || c.n_fsrs_params == 21;
}

// "Name" itself or one of its subdecks ("Name::...").
bool isUnder(const std::string& name, const std::string& root) {
  return name == root || (name.size() > root.size() + 2 && name.compare(0, root.size(), root) == 0 &&
                          name.compare(root.size(), 2, "::") == 0);
}

// One reviews.log line of an export: "<kind>,<export id>,<seq>[,<id>,...]". For A and F
// lines `id` is the card id, for D the note id, for X the deck index; a U line's seq is
// the one it cancels.
struct LogLine {
  char kind = 0;
  uint32_t seq = 0;
  int64_t id = 0;
};

bool parseLogLine(const char* line, const std::string& exportId, LogLine& out) {
  if (!line[0] || line[1] != ',' || strncmp(line + 2, exportId.c_str(), exportId.size()) != 0 ||
      line[2 + exportId.size()] != ',') {
    return false;
  }
  char* end = nullptr;
  out.kind = line[0];
  out.seq = strtoul(line + 3 + exportId.size(), &end, 10);
  out.id = *end == ',' ? strtoll(end + 1, nullptr, 10) : 0;
  return true;
}

// Calls visit(line) for each line of the file (lines cut to 95 characters: the
// fields read here all come first). False when the file cannot be opened.
template <typename Visit>
bool forEachLogLine(const char* path, Visit&& visit) {
  HalFile f;
  if (!Storage.openFileForRead("ANKI", path, f)) return false;
  char buf[256];
  char line[96];
  size_t len = 0;
  int n;
  while ((n = f.read(buf, sizeof(buf))) > 0) {
    for (int i = 0; i < n; i++) {
      if (buf[i] == '\n') {
        line[len] = '\0';
        visit(static_cast<const char*>(line));
        len = 0;
      } else if (len < sizeof(line) - 1) {
        line[len++] = buf[i];
      }
    }
  }
  if (len) {
    line[len] = '\0';
    visit(static_cast<const char*>(line));
  }
  f.close();
  return true;
}

// The last whole line of the file into `out` (a line with its newline is at most 384
// characters, see appendLine(): `len` must be more). A line cut short by a power cut (no
// newline after it) is left out.
bool lastLine(const char* path, char* out, const size_t len) {
  HalFile f;
  if (!Storage.exists(path) || !Storage.openFileForRead("ANKI", path, f)) return false;
  const size_t size = f.fileSize();
  const size_t n = std::min(size, len - 1);  // the file's end, read into `out` itself
  if (n == 0 || !f.seek(size - n) || f.read(out, n) != static_cast<int>(n)) return false;
  size_t end = n;
  while (end > 0 && out[end - 1] != '\n') end--;
  if (end == 0) return false;
  end--;  // the newline that ends the last whole line
  size_t start = end;
  while (start > 0 && out[start - 1] != '\n') start--;
  if (start == 0 && n < size) return false;  // its start was not read
  memmove(out, out + start, end - start);
  out[end - start] = '\0';
  return true;
}

// A last line cut short by a power cut (no newline after it) is removed, so that the next
// line is not joined to it. It was never acted on: cards.bin is written after the line.
void dropCutLine(const char* path) {
  if (!Storage.exists(path)) return;
  HalFile f = Storage.open(path, O_RDWR);
  if (!f) return;
  const size_t size = f.fileSize();
  char tail[400];
  const size_t n = std::min(size, sizeof(tail));
  if (n == 0 || !f.seek(size - n) || f.read(tail, n) != static_cast<int>(n) || tail[n - 1] == '\n') return;
  size_t end = n;
  while (end > 0 && tail[end - 1] != '\n') end--;
  if (end > 0 || n == size) f.truncate(size - n + end);  // after the last whole line
  f.flush();
}

// The card of an A line, as it was after the answer:
// "A,<export>,<seq>,<card id>,<rating>,<answered ms>,<taken ms>,<8 numbers>,<6 optional values>,...".
// Its fields are split in place (`line` is changed).
bool parseAnswerLine(char* line, AkCard& card, int64_t& answeredMs) {
  char* field[21];
  size_t n = 0;
  for (char* p = line; n < 21; n++) {
    field[n] = p;
    p = strchr(p, ',');
    if (!p) break;
    *p++ = '\0';
  }
  if (n < 21) return false;  // the revlog fields follow: 21 are split off
  const auto given = [&field](const size_t i) { return strcmp(field[i], "-") != 0; };
  card = AkCard{};
  card.id = strtoll(field[3], nullptr, 10);
  answeredMs = strtoll(field[5], nullptr, 10);
  card.ctype = static_cast<uint8_t>(strtoul(field[7], nullptr, 10));
  card.queue = static_cast<int8_t>(strtol(field[8], nullptr, 10));
  card.due = static_cast<int32_t>(strtol(field[9], nullptr, 10));
  card.interval = strtoul(field[10], nullptr, 10);
  card.ease_factor = static_cast<uint16_t>(strtoul(field[11], nullptr, 10));
  card.reps = strtoul(field[12], nullptr, 10);
  card.lapses = strtoul(field[13], nullptr, 10);
  card.remaining_steps = strtoul(field[14], nullptr, 10);
  if ((card.has_original_position = given(15))) card.original_position = strtoul(field[15], nullptr, 10);
  if ((card.has_memory_state = given(16) && given(17))) {
    card.stability = strtof(field[16], nullptr);
    card.difficulty = strtof(field[17], nullptr);
  }
  if ((card.has_desired_retention = given(18))) card.desired_retention = strtof(field[18], nullptr);
  if ((card.has_decay = given(19))) card.decay = strtof(field[19], nullptr);
  if ((card.has_last_review_time = given(20))) card.last_review_time = strtoll(field[20], nullptr, 10);
  return true;
}

// The reader's firmware version, for the add-on when it syncs an SD card folder. Written
// whenever an export is there, also one this firmware cannot read (state.json, which
// carries it too, is only written once the decks are read), and only when it differs.
void writeFirmwareVersion() {
  if (!Storage.exists(EXPORT_PATH)) return;  // never into a folder the add-on did not write
  std::string have;
  if (Storage.exists(FIRMWARE_PATH) && Storage.readFileToString("ANKI", FIRMWARE_PATH, 64, have) &&
      have == CROSSPOINT_VERSION) {
    return;
  }
  HalFile f = Storage.open(FIRMWARE_PATH, O_WRONLY | O_CREAT | O_TRUNC);
  if (!f) return;
  f.write(CROSSPOINT_VERSION, strlen(CROSSPOINT_VERSION));
  f.close();
}

// One length-prefixed side of text.bin (skipped when `out` is null).
bool readSide(HalFile& f, std::string* out) {
  uint32_t len = 0;
  if (f.read(&len, sizeof(len)) != sizeof(len) || len > MAX_SIDE_BYTES) return false;
  if (!out) return f.seekCur(len);
  if (!canAllocate(len)) {
    // Too long for the free memory: the card screen's "cannot be shown" text
    // stands in for it, so studying goes on.
    *out = "<p>This card cannot be shown.</p><p>Again, Good and the menu still work.</p>";
    return f.seekCur(len);
  }
  out->resize(len);
  return !len || f.read(out->data(), len) == static_cast<int>(len);
}

constexpr const char* NO_MEMORY_ERROR = "Not enough memory: restart the reader";

// How reading a JSON file ended: "not there" and "no memory for it" must not look alike.
enum class JsonRead : uint8_t {
  Ok,
  Missing,   // no such file
  Unusable,  // empty, longer than the limit, cannot be read, or not JSON
  NoMemory,  // the file is there, but its text or its document does not fit in memory now
};

// Reads and parses a file of at most `cap` bytes. Its text is freed on return.
JsonRead readJson(const char* path, const size_t cap, JsonDocument& doc) {
  HalFile f;
  if (!Storage.openFileForRead("ANKI", path, f)) return Storage.exists(path) ? JsonRead::Unusable : JsonRead::Missing;
  const size_t size = f.isDirectory() ? 0 : f.fileSize();
  if (size == 0 || size > cap) return JsonRead::Unusable;
  if (!canAllocate(size)) return JsonRead::NoMemory;  // asked first: a failed allocation stops the device
  std::string json(size, '\0');
  if (f.read(json.data(), size) != static_cast<int>(size)) return JsonRead::Unusable;
  const DeserializationError err = deserializeJson(doc, json);
  if (err == DeserializationError::NoMemory) return JsonRead::NoMemory;
  return err == DeserializationError::Ok ? JsonRead::Ok : JsonRead::Unusable;
}

int64_t daysFromCivil(int64_t y, unsigned m, unsigned d) {
  y -= m <= 2;
  const int64_t era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = static_cast<unsigned>(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<int64_t>(doe) - 719468;
}

}  // namespace

int32_t localMinutesWest(const int64_t now) {
  const time_t t = static_cast<time_t>(now);
  struct tm local{};
  localtime_r(&t, &local);
  const int64_t localSecs = daysFromCivil(local.tm_year + 1900, local.tm_mon + 1, local.tm_mday) * 86400 +
                            local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec;
  return static_cast<int32_t>((now - localSecs) / 60);
}

bool Store::load() {
  writeFirmwareVersion();
  {
    // In its own block: export.json's document is freed before state.json is read.
    JsonDocument doc;
    switch (readJson(EXPORT_PATH, MAX_EXPORT_JSON, doc)) {
      case JsonRead::Ok:
        break;
      case JsonRead::Missing:
        // The add-on removes export.json before it changes anything the decks are read
        // with (cards, text, font) and sends it last: deck files without it mean a
        // transfer that did not finish.
        error_ = Storage.exists(DECKS_DIR) || Storage.exists(STATE_PATH) ? "Transfer not finished: sync again"
                                                                         : "No Anki export on the SD card";
        return false;
      case JsonRead::NoMemory:
        error_ = NO_MEMORY_ERROR;
        return false;
      case JsonRead::Unusable:
        error_ = "Anki export is damaged or too new";
        return false;
    }
    // Version 5: a folder per deck, today's data in state.json only. "roots" and
    // "excluded" are the add-on's: not used here.
    const int version = doc["version"] | 0;
    if (version != FORMAT_VERSION) {
      error_ = version < FORMAT_VERSION ? "Anki export is too old: sync again" : "Anki export is damaged or too new";
      return false;
    }
    exportId_ = doc["export_id"] | "";
    exportedAt_ = doc["exported_at"] | int64_t{0};
    exportDay_ = doc["today"] | 0u;
    cutoff_.creation_secs = doc["crt"] | int64_t{0};
    cutoff_.has_creation_mins_west = !doc["creation_mins_west"].isNull();
    cutoff_.creation_mins_west = doc["creation_mins_west"] | 0;
    cutoff_.has_rollover_hour = !doc["rollover"].isNull();
    cutoff_.rollover_hour = doc["rollover"] | 4;
    newIgnoresReviewLimit_ = doc["new_ignores_review_limit"] | false;
    applyAllParentLimits_ = doc["apply_all_parent_limits"] | false;
    learnAheadSecs_ = doc["learn_ahead_secs"] | 1200u;

    presets_.clear();
    for (JsonObjectConst o : doc["presets"].as<JsonArrayConst>()) {
      Preset p;
      if (!parsePreset(o, p)) {
        error_ = "Anki export has invalid FSRS parameters";
        return false;
      }
      presets_.push_back(p);
    }
    decks_.clear();
    decks_.reserve(doc["decks"].as<JsonArrayConst>().size());  // one block: no copy of the list while it grows
    uint32_t first = 0;
    for (JsonObjectConst o : doc["decks"].as<JsonArrayConst>()) {
      Deck d;
      d.name = o["name"] | "";
      d.id = o["id"] | int64_t{0};
      d.preset = o["preset"] | 0;
      d.count = o["count"] | 0u;
      d.day = o["day"] | exportDay_;
      d.first = first;
      first += d.count;
      const auto limit = [&o](const char* key) { return o[key].isNull() ? -1 : o[key].as<int32_t>(); };
      d.newLimit = limit("new_limit");
      d.reviewLimit = limit("rev_limit");
      d.newLimitToday = limit("new_limit_today");
      d.reviewLimitToday = limit("rev_limit_today");
      if (d.preset >= presets_.size()) {
        error_ = "Anki export refers to a missing preset";
        return false;
      }
      decks_.push_back(std::move(d));
    }
  }
  // A clock behind the export time was never set (or lost its battery).
  clockUsable_ = static_cast<int64_t>(time(nullptr)) + 60 >= exportedAt_;
  todayDay_ = exportDay_;
  // Parents by name ("A::B" under "A"), once: the limit code walks them per card.
  parent_.assign(decks_.size(), -1);
  for (size_t i = 0; i < decks_.size(); i++) {
    const std::string& n = decks_[i].name;
    const size_t cut = n.rfind("::");
    if (cut == std::string::npos) continue;
    for (size_t j = 0; j < decks_.size(); j++) {
      if (decks_[j].name.size() == cut && n.compare(0, cut, decks_[j].name) == 0) {
        parent_[i] = static_cast<int16_t>(j);
        break;
      }
    }
  }
  if (!loadState()) {
    error_ = NO_MEMORY_ERROR;
    return false;
  }
  // A wrong clock must not wipe today's counts and mistakes.
  if (clockUsable_) rollDay(timingNow());
  // Never reuse a seq the log already holds (a U line names the seq it cancels),
  // even when state.json was lost or is older than the log. Its X lines hide decks.
  hidden_.assign(decks_.size(), false);
  dropCutLine(LOG_PATH);
  seq_ = std::max(seq_, readLogs());
  hideEmptyParents();
  repairLastWrite();
  return true;
}

void Store::repairLastWrite() {
  // Every change of a card is logged before cards.bin is written (an answer, a flag, a
  // note deletion; the undo of a deletion: its U line first). A power cut between the
  // two leaves cards.bin behind the log, and the add-on goes by the log: its last line
  // is done again here. Only after the reader went down inside a deck (the resume point
  // is still set: leaving a deck clears it after its writes), and only in that deck (a
  // practice of all decks: in all of them). Practice writes only flags to the log.
  const Resume resume = resumePoint();
  const bool allDecks = resume.practice && static_cast<size_t>(resume.deck) == ALL_DECKS;
  if (resume.deck < 0 || resume.exportId != exportId_ ||
      (!allDecks && static_cast<size_t>(resume.deck) >= decks_.size())) {
    return;
  }
  char line[400];
  LogLine last;
  if (!lastLine(LOG_PATH, line, sizeof(line)) || !parseLogLine(line, exportId_, last)) return;
  enum class Fix : uint8_t { Card, Flag, Deleted } fix = Fix::Card;
  AkCard logged{};
  int64_t answeredMs = 0;
  int64_t noteId = 0;
  bool on = false;  // Flag: marked; Deleted: hidden
  switch (last.kind) {
    case 'A':
      if (!parseAnswerLine(line, logged, answeredMs)) return;
      break;
    case 'F': {                                         // "F,<export>,<seq>,<card id>,<0|1>[,<ms>]"
      const char* value = line + 3 + exportId_.size();  // at the seq
      for (int commas = 0; commas < 2 && value; commas++) {
        value = strchr(value, ',');
        if (value) value++;
      }
      if (!value) return;
      fix = Fix::Flag;
      logged.id = last.id;
      on = *value == '1';
      break;
    }
    case 'D':
      fix = Fix::Deleted;
      noteId = last.id;
      on = true;
      break;
    case 'U': {
      // The undo of a deletion shows the note's cards again (the undo of an answer wrote
      // its card before this line).
      bool found = false;
      forEachLogLine(LOG_PATH, [&](const char* text) {
        LogLine l;
        if (parseLogLine(text, exportId_, l) && l.kind == 'D' && l.seq == last.seq) {
          noteId = l.id;
          found = true;
        }
      });
      if (!found) return;
      fix = Fix::Deleted;
      on = false;
      break;
    }
    default:
      return;
  }
  if (resume.practice && fix != Fix::Flag) return;
  for (const size_t d : subtree(static_cast<size_t>(resume.deck))) {  // ALL_DECKS: every deck
    // What differs from the log: one card, or the cards of one note in this deck.
    std::vector<std::pair<uint32_t, CardRecord>> behind;
    bool seen = false;
    forEachCard(d, [&](const uint32_t index, const CardRecord& rec) {
      CardRecord r = rec;
      if (fix == Fix::Deleted) {
        if (rec.noteId != noteId) return;
        r.flags = on ? (r.flags | FLAG_DELETED) : (r.flags & ~FLAG_DELETED);
      } else {
        if (rec.card.id != logged.id) return;
        seen = true;
        if (fix == Fix::Flag) {
          r.flags = on ? (r.flags | FLAG_MARKED) : (r.flags & ~FLAG_MARKED);
        } else if (rec.card.ctype != logged.ctype || rec.card.queue != logged.queue || rec.card.due != logged.due ||
                   rec.card.interval != logged.interval || rec.card.ease_factor != logged.ease_factor ||
                   rec.card.reps != logged.reps || rec.card.lapses != logged.lapses ||
                   rec.card.remaining_steps != logged.remaining_steps) {
          r.card = logged;
          r.mtime = static_cast<uint32_t>(answeredMs / 1000);  // as an answer stamps it
        } else {
          return;  // the answer is in cards.bin
        }
      }
      if (fix == Fix::Card || r.flags != rec.flags) behind.emplace_back(index, r);
    });
    for (const auto& [index, r] : behind) {
      LOG_INF("ANKI", "cards.bin was behind reviews.log (a power cut?): card %u written again",
              static_cast<unsigned>(index));
      writeCard(index, r);
    }
    if (seen) break;  // a card is in one deck
  }
}

int64_t Store::nowMs() const { return static_cast<int64_t>(time(nullptr)) * 1000; }

AkTiming Store::timingNow() const {
  const int64_t now = static_cast<int64_t>(time(nullptr));
  AkTiming t{};
  ak_timing(&cutoff_, now, localMinutesWest(now), &t);
  return t;
}

int Store::deckOf(const uint32_t index) const {
  // Decks are in export order, `first` rising; a deck without cards holds no index.
  auto it = std::upper_bound(decks_.begin(), decks_.end(), index,
                             [](const uint32_t i, const Deck& d) { return i < d.first; });
  while (it != decks_.begin()) {
    --it;
    if (index - it->first < it->count) return static_cast<int>(it - decks_.begin());
    if (it->count) break;
  }
  return -1;
}

void Store::deckFile(const size_t deckIndex, const char* name, char* out, const size_t len) const {
  snprintf(out, len, "%s/%" PRId64 "/%s", DECKS_DIR, decks_[deckIndex].id, name);
}

std::string Store::imageDir(const uint32_t index) const {
  const int deck = deckOf(index);
  if (deck < 0) return std::string();
  char path[64];
  deckFile(static_cast<size_t>(deck), "", path, sizeof(path));
  return path;
}

bool Store::readCard(const uint32_t index, CardRecord& out) const {
  const int deck = deckOf(index);
  HalFile f;
  if (deck < 0 || !openCards(static_cast<size_t>(deck), f)) return false;
  if (!f.seek(static_cast<size_t>(index - decks_[deck].first) * sizeof(CardRecord))) return false;
  if (f.read(&out, sizeof(out)) != static_cast<int>(sizeof(out))) return false;
  out.deck = static_cast<uint16_t>(deck);
  if (unburyExported(static_cast<size_t>(deck), timingNow())) restoreBuried(out.card);
  return true;
}

// The queue from the card's type (rslib/src/scheduler/filtered/card.rs
// restore_queue_from_type): learning and relearning by whether `due` is a time.
void Store::restoreBuried(AkCard& c) {
  if (c.queue != -2 && c.queue != -3) return;
  switch (c.ctype) {
    case 0:
      c.queue = 0;
      break;
    case 1:
    case 3:
      c.queue = c.due > 1'000'000'000 ? 1 : 3;
      break;
    default:
      c.queue = 2;
      break;
  }
}

bool Store::openCards(const size_t deckIndex, HalFile& f) const {
  char path[64];
  deckFile(deckIndex, "cards.bin", path, sizeof(path));
  return Storage.openFileForRead("ANKI", path, f);
}

bool Store::writeCard(const uint32_t index, const CardRecord& rec) const {
  const int deck = deckOf(index);
  if (deck < 0) return false;
  char path[64];
  deckFile(static_cast<size_t>(deck), "cards.bin", path, sizeof(path));
  HalFile f = Storage.open(path, O_RDWR);
  if (!f || !f.seek(static_cast<size_t>(index - decks_[deck].first) * sizeof(CardRecord))) return false;
  const bool ok = f.write(&rec, sizeof(rec)) == sizeof(rec);
  f.flush();
  return ok;
}

bool Store::readSides(const CardRecord& rec, std::string& question, std::string& answer) const {
  if (rec.deck >= decks_.size()) return false;
  char path[64];
  deckFile(rec.deck, "text.bin", path, sizeof(path));
  HalFile f;
  return Storage.openFileForRead("ANKI", path, f) && f.seek(rec.textOffset) && readSide(f, &question) &&
         readSide(f, &answer);
}

bool Store::readAnswerOnly(const CardRecord& rec, std::string& out) const {
  if (rec.deck >= decks_.size()) return false;
  char path[64];
  deckFile(rec.deck, "text.bin", path, sizeof(path));
  HalFile f;
  // After the question and the whole answer side.
  return Storage.openFileForRead("ANKI", path, f) && f.seek(rec.textOffset) && readSide(f, nullptr) &&
         readSide(f, nullptr) && readSide(f, &out);
}

std::vector<size_t> Store::subtree(const size_t deckIndex) const {
  std::vector<size_t> out;
  for (size_t i = 0; i < decks_.size(); i++) {
    if (!hidden_[i] && (deckIndex == ALL_DECKS || isUnder(decks_[i].name, decks_[deckIndex].name))) out.push_back(i);
  }
  return out;
}

void Store::hideSubtree(const size_t deckIndex) {
  const std::string& root = decks_[deckIndex].name;
  for (size_t i = 0; i < decks_.size(); i++) {
    if (isUnder(decks_[i].name, root)) hidden_[i] = true;
  }
}

void Store::hideEmptyParents() {
  // Subdecks come after their parent in export order: decide them first.
  constexpr uint8_t HAS_CHILD = 1, HAS_SHOWN_CHILD = 2;
  std::vector<uint8_t> children(decks_.size(), 0);
  for (size_t i = decks_.size(); i-- > 0;) {
    if (decks_[i].count == 0 && children[i] == HAS_CHILD) hidden_[i] = true;
    const int p = parent_[i];
    if (p >= 0) children[static_cast<size_t>(p)] |= hidden_[i] ? HAS_CHILD : HAS_CHILD | HAS_SHOWN_CHILD;
  }
}

int Store::unmergedLines(const size_t deckIndex) const {
  // Memory follows the subtree, not the log: its card and note ids, sorted; then
  // the log is read twice (the undone seqs, then the lines that count).
  const std::vector<size_t> tree = subtree(deckIndex);
  size_t cards = 0;
  for (const size_t d : tree) cards += decks_[d].count;
  // A failed allocation stops the device: too big a deck for the free heap is not counted.
  if (ESP.getMaxAllocHeap() < 2 * cards * sizeof(int64_t)) return NOT_COUNTED;
  std::vector<int64_t> cardIds, noteIds;
  cardIds.reserve(cards);
  noteIds.reserve(cards);
  for (const size_t d : tree) {
    const bool read = forEachCard(d, [&](uint32_t, const CardRecord& r) {
      cardIds.push_back(r.card.id);
      noteIds.push_back(r.noteId);
    });
    if (!read) return -1;
  }
  std::sort(cardIds.begin(), cardIds.end());
  std::sort(noteIds.begin(), noteIds.end());
  noteIds.erase(std::unique(noteIds.begin(), noteIds.end()), noteIds.end());
  std::vector<uint32_t> undone;
  forEachLogLine(LOG_PATH, [&](const char* text) {
    LogLine l;
    if (parseLogLine(text, exportId_, l) && l.kind == 'U') undone.push_back(l.seq);
  });  // no log: nothing to lose
  std::sort(undone.begin(), undone.end());
  int n = 0;
  forEachLogLine(LOG_PATH, [&](const char* text) {
    LogLine l;
    if (!parseLogLine(text, exportId_, l) || std::binary_search(undone.begin(), undone.end(), l.seq)) return;
    const bool card = (l.kind == 'A' || l.kind == 'F') && std::binary_search(cardIds.begin(), cardIds.end(), l.id);
    const bool note = l.kind == 'D' && std::binary_search(noteIds.begin(), noteIds.end(), l.id);
    n += card || note;
  });
  return n;
}

bool Store::deleteDeck(const size_t deckIndex) {
  // The line first: the X lines are what hides the deck, also at the next start.
  if (!appendLine('X', seq_ + 1, ",%u,%" PRId64 "\n", static_cast<unsigned>(deckIndex), nowMs())) return false;
  saveState();
  hideSubtree(deckIndex);
  hideEmptyParents();
  return true;
}

Remaining Store::remaining(const size_t deckIndex, const AkTiming& t) const {
  const Deck& d = decks_[deckIndex];
  const Preset& p = presets_[d.preset];
  const bool exportDay = t.days_elapsed == exportDay_;
  // current_review_limit / current_new_limit: today's override, the deck's own, the preset's.
  const int64_t reviewLimit = exportDay && d.reviewLimitToday >= 0 ? d.reviewLimitToday
                              : d.reviewLimit >= 0                 ? d.reviewLimit
                                                                   : p.reviewsPerDay;
  const int64_t newLimit = exportDay && d.newLimitToday >= 0 ? d.newLimitToday
                           : d.newLimit >= 0                 ? d.newLimit
                                                             : p.newPerDay;
  const bool sameDay = t.days_elapsed == todayDay_;
  const int64_t newDone = sameDay ? d.newDone : 0;
  const int64_t revDone = sameDay ? d.reviewsDone : 0;
  int64_t review = reviewLimit - revDone;
  int64_t fresh = newLimit - newDone;
  if (!newIgnoresReviewLimit_) {
    review -= newDone;
    fresh = std::min(fresh, review);
  }
  Remaining r;
  r.review = static_cast<uint32_t>(std::max<int64_t>(review, 0));
  r.newCards = static_cast<uint32_t>(std::max<int64_t>(fresh, 0));
  r.capNewToReview = !newIgnoresReviewLimit_;
  return r;
}

Remaining Store::cappedByParents(const size_t deckIndex, const AkTiming& t, const bool allParents) const {
  Remaining r = remaining(deckIndex, t);
  for (int p = parentOf(deckIndex); allParents && p >= 0; p = parentOf(static_cast<size_t>(p))) {
    r.capTo(remaining(static_cast<size_t>(p), t));
  }
  return r;
}

std::vector<Remaining> Store::sessionLimits(const size_t deckIndex, const AkTiming& t) const {
  // LimitTreeMap::build: the studied deck is the root; each child starts capped by its parent.
  // With "apply all parent limits" the root is capped by the decks above it.
  std::vector<Remaining> out(decks_.size());
  out[deckIndex] = cappedByParents(deckIndex, t, applyAllParentLimits_);
  for (const size_t i : subtree(deckIndex)) {  // export order lists a parent before its subdecks
    if (i == deckIndex) continue;
    out[i] = remaining(i, t);
    const int p = parentOf(i);
    if (p >= 0) out[i].capTo(out[static_cast<size_t>(p)]);
  }
  return out;
}

size_t Store::subtreeMistakes(const size_t deckIndex, const AkTiming& t) {
  size_t n = 0;
  for (const size_t d : subtree(deckIndex)) n += mistakes(d, t).size();
  return n;
}

namespace {
struct RawCounts {
  uint32_t newCards = 0;
  uint32_t review = 0;
  uint32_t intradayLearning = 0;
  uint32_t interdayLearning = 0;
};
}  // namespace

std::vector<DueCounts> Store::deckCounts(const AkTiming& t) const {
  // rslib/src/decks/tree.rs sum_counts_and_apply_limits_v3: a deck's counts are
  // its own cards plus its subdecks' capped counts, capped by its own limits.
  std::vector<DueCounts> out(decks_.size());
  std::vector<RawCounts> sum(decks_.size());
  const int64_t learnCutoff = t.now + learnAheadSecs_;
  // Subdecks come after their parent in export order: from the end, a deck's
  // subdecks have added their counts to it before its turn.
  for (size_t i = decks_.size(); i-- > 0;) {
    if (hidden_[i]) continue;
    RawCounts& c = sum[i];
    forEachCard(i, [&](uint32_t, const CardRecord& r) {
      if (r.flags & FLAG_DELETED) return;
      if (buried(r.noteId, r.card.queue, t)) return;  // a sibling answered today
      switch (r.card.queue) {
        case 0:
          c.newCards++;
          break;
        case 1:
          if (r.card.due < learnCutoff) c.intradayLearning++;
          break;
        case 2:
          if (r.card.due <= static_cast<int32_t>(t.days_elapsed)) c.review++;
          break;
        case 3:
          if (r.card.due <= static_cast<int32_t>(t.days_elapsed)) c.interdayLearning++;
          break;
        default:
          break;
      }
    });  // an unreadable cards.bin counts what was read
    // Parent limits flow down only with "apply all parent limits" (deck_tree's parent_limits).
    const Remaining rem = cappedByParents(i, t, applyAllParentLimits_);
    // NodeCountsV3::capped
    c.interdayLearning = std::min(c.interdayLearning, rem.review);
    uint32_t reviewsLeft = rem.review - c.interdayLearning;
    c.review = std::min(c.review, reviewsLeft);
    c.newCards = std::min(c.newCards, rem.newCards);
    if (rem.capNewToReview) {
      reviewsLeft -= c.review;
      c.newCards = std::min(c.newCards, reviewsLeft);
    }
    out[i].newCards = c.newCards;
    out[i].reviews = c.review;
    out[i].learning = c.intradayLearning + c.interdayLearning;
    const int p = parentOf(i);
    if (p >= 0) {
      RawCounts& s = sum[static_cast<size_t>(p)];
      s.newCards += c.newCards;
      s.review += c.review;
      s.intradayLearning += c.intradayLearning;
      s.interdayLearning += c.interdayLearning;
    }
  }
  return out;
}

bool Store::appendLine(const char kind, const uint32_t seq, const char* fields, ...) {
  char line[384];
  int n = snprintf(line, sizeof(line), "%c,%s,%" PRIu32, kind, exportId_.c_str(), seq);
  if (n <= 0 || n >= static_cast<int>(sizeof(line))) return false;
  va_list args;
  va_start(args, fields);
  const int m = vsnprintf(line + n, sizeof(line) - n, fields, args);
  va_end(args);
  if (m < 0 || n + m >= static_cast<int>(sizeof(line))) return false;
  n += m;
  HalFile f = Storage.open(LOG_PATH, O_WRONLY | O_CREAT | O_APPEND);
  if (!f) return false;
  const bool ok = f.write(line, n) == static_cast<size_t>(n);
  f.flush();
  if (ok && seq > seq_) seq_ = seq;
  return ok;
}

bool Store::appendAnswer(const CardRecord& after, const uint8_t rating, const int64_t answeredMs,
                         const uint32_t takenMs, const AkRevlog& rl) {
  const AkCard& c = after.card;
  char s[16] = "-", d[16] = "-", dr[16] = "-", dc[16] = "-", op[16] = "-", lrt[24] = "-";
  if (c.has_memory_state) {
    snprintf(s, sizeof(s), "%.4f", c.stability);
    snprintf(d, sizeof(d), "%.3f", c.difficulty);
  }
  if (c.has_desired_retention) snprintf(dr, sizeof(dr), "%.2f", c.desired_retention);
  if (c.has_decay) snprintf(dc, sizeof(dc), "%.3f", c.decay);
  if (c.has_original_position) snprintf(op, sizeof(op), "%" PRIu32, c.original_position);
  if (c.has_last_review_time) snprintf(lrt, sizeof(lrt), "%" PRId64, c.last_review_time);
  // No state save here: see seq_.
  return appendLine('A', seq_ + 1,
                    ",%" PRId64 ",%u,%" PRId64 ",%" PRIu32 ",%u,%d,%" PRId32 ",%" PRIu32 ",%u,%" PRIu32 ",%" PRIu32
                    ",%" PRIu32 ",%s,%s,%s,%s,%s,%s,%" PRId32 ",%" PRId32 ",%" PRIu32 ",%u,%u\n",
                    c.id, rating, answeredMs, takenMs, c.ctype, c.queue, c.due, c.interval, c.ease_factor, c.reps,
                    c.lapses, c.remaining_steps, op, s, d, dr, dc, lrt, rl.interval, rl.last_interval, rl.ease_factor,
                    rl.review_kind, rl.leeched);
}

bool Store::appendFlag(const int64_t cardId, const bool marked) {
  // The time is kept for the record: as in Anki, a flag change does not move the card's
  // time, so the merge never lets it win over a change made in Anki (docs/DESIGN.md).
  if (!appendLine('F', seq_ + 1, ",%" PRId64 ",%u,%" PRId64 "\n", cardId, marked ? 1u : 0u, nowMs())) return false;
  saveState();
  return true;
}

bool Store::appendDelete(const int64_t noteId) {
  if (!appendLine('D', seq_ + 1, ",%" PRId64 ",%" PRId64 "\n", noteId, nowMs())) return false;
  saveState();
  return true;
}

bool Store::appendUndo(const uint32_t seq) { return appendLine('U', seq, "\n"); }

uint32_t Store::readLogs() {
  uint32_t best = 0;
  const auto read = [&](const char* text) {
    LogLine l;
    if (!parseLogLine(text, exportId_, l)) return;
    if (l.kind == 'A' || l.kind == 'F' || l.kind == 'D' || l.kind == 'X') best = std::max(best, l.seq);
    if (l.kind == 'X' && l.id >= 0 && static_cast<uint64_t>(l.id) < decks_.size()) {
      hideSubtree(static_cast<size_t>(l.id));
    }
  };
  // The only log: the add-on keeps merged logs on the computer and removes this
  // one when a sync ends (a sync that stops before that leaves it, X lines included).
  forEachLogLine(LOG_PATH, read);
  return best;
}

void Store::rollDay(const AkTiming& t) {
  if (t.days_elapsed <= todayDay_) return;  // only forward: a clock set back keeps today's state
  todayDay_ = t.days_elapsed;
  buriedNotes_.clear();
  for (auto& d : decks_) {
    d.newDone = d.reviewsDone = 0;
    d.mistakes.clear();
    d.practiced.clear();
  }
  saveState();
}

bool Store::noteAnswer(const size_t deckIndex, const bool counted, const bool wasNew, const bool mistake,
                       const uint32_t cardIndex, const bool buried, const AkTiming& t) {
  rollDay(t);
  // The deck and its parents, as Anki's update_deck_stats (rslib/src/decks/stats.rs).
  for (int i = static_cast<int>(deckIndex); counted && i >= 0; i = parent_[static_cast<size_t>(i)]) {
    Deck& d = decks_[static_cast<size_t>(i)];
    (wasNew ? d.newDone : d.reviewsDone)++;
  }
  auto& m = decks_[deckIndex].mistakes;
  const bool added = (mistake || wasNew) && std::find(m.begin(), m.end(), cardIndex) == m.end();
  if (added) m.push_back(cardIndex);
  if (counted || added || buried) saveState();
  return added;
}

void Store::takeBackAnswer(const size_t deckIndex, const bool counted, const bool wasNew, const bool addedToPractice,
                           const uint32_t cardIndex, const uint32_t day, const bool unburied) {
  const bool uncount = counted && day == todayDay_;  // another day's counts are gone
  for (int i = static_cast<int>(deckIndex); uncount && i >= 0; i = parent_[static_cast<size_t>(i)]) {
    Deck& d = decks_[static_cast<size_t>(i)];
    (wasNew ? d.newDone : d.reviewsDone)--;  // back to the count before the answer, as Anki's undo
  }
  auto& m = decks_[deckIndex].mistakes;
  const auto it = addedToPractice ? std::find(m.begin(), m.end(), cardIndex) : m.end();
  const bool removed = it != m.end();
  if (removed) m.erase(it);
  if (uncount || removed || (unburied && day == todayDay_)) saveState();
}

std::vector<Store::BuriedNote>::iterator Store::findBuried(const int64_t noteId) {
  return std::lower_bound(buriedNotes_.begin(), buriedNotes_.end(), noteId,
                          [](const BuriedNote& b, const int64_t id) { return b.noteId < id; });
}

std::vector<Store::BuriedNote>::const_iterator Store::findBuried(const int64_t noteId) const {
  return std::lower_bound(buriedNotes_.begin(), buriedNotes_.end(), noteId,
                          [](const BuriedNote& b, const int64_t id) { return b.noteId < id; });
}

uint8_t Store::buryNote(const int64_t noteId, const uint8_t kinds, const AkTiming& t) {
  rollDay(t);
  if (kinds == 0) return 0;
  const auto it = findBuried(noteId);
  if (it != buriedNotes_.end() && it->noteId == noteId) {
    const uint8_t added = kinds & ~it->kinds;
    it->kinds |= kinds;
    return added;
  }
  if (buriedNotes_.size() >= MAX_BURIED_NOTES) return 0;
  // Grown only with the memory for it (no exceptions: a failed allocation stops the reader).
  if (buriedNotes_.size() == buriedNotes_.capacity()) {
    const size_t grown = std::min(MAX_BURIED_NOTES, std::max<size_t>(16, 2 * buriedNotes_.capacity()));
    if (!canAllocate(grown * sizeof(BuriedNote))) return 0;
    const size_t at = static_cast<size_t>(it - buriedNotes_.begin());
    buriedNotes_.reserve(grown);
    buriedNotes_.insert(buriedNotes_.begin() + static_cast<std::ptrdiff_t>(at), BuriedNote{noteId, kinds});
    return kinds;
  }
  buriedNotes_.insert(it, BuriedNote{noteId, kinds});  // sorted: buried() runs for every card counted
  return kinds;
}

void Store::unburyNote(const int64_t noteId, const uint8_t kinds, const uint32_t day) {
  if (day != todayDay_) return;  // another day's list is gone
  const auto it = findBuried(noteId);
  if (it == buriedNotes_.end() || it->noteId != noteId) return;
  it->kinds &= ~kinds;
  if (it->kinds == 0) buriedNotes_.erase(it);
}

bool Store::buried(const int64_t noteId, const int8_t queue, const AkTiming& t) const {
  const uint8_t kind = buryKind(queue);
  if (kind == 0 || t.days_elapsed > todayDay_) return false;
  const auto it = findBuried(noteId);
  return it != buriedNotes_.end() && it->noteId == noteId && (it->kinds & kind);
}

uint32_t Store::removeMistakes(std::vector<MistakeRef>& cards, const AkTiming& t) {
  rollDay(t);
  std::vector<MistakeRef> removed;
  for (const MistakeRef& c : cards) {
    auto& m = decks_[c.deck].mistakes;
    const auto it = std::find(m.begin(), m.end(), c.card);
    if (it == m.end()) continue;
    m.erase(it);
    removed.push_back(c);
  }
  cards.swap(removed);
  if (!cards.empty()) saveState();
  return todayDay_;
}

void Store::restoreMistakes(const std::vector<MistakeRef>& cards, const uint32_t day, const AkTiming& t) {
  rollDay(t);
  if (day != todayDay_ || cards.empty()) return;
  for (const MistakeRef& c : cards) {
    auto& m = decks_[c.deck].mistakes;
    if (std::find(m.begin(), m.end(), c.card) == m.end()) m.push_back(c.card);
  }
  saveState();
}

void Store::setPracticed(const size_t deckIndex, const uint32_t cardIndex, const bool done, const AkTiming& t) {
  rollDay(t);
  Deck& d = decks_[deckIndex];
  const auto it = std::find(d.practiced.begin(), d.practiced.end(), cardIndex);
  if (done == (it != d.practiced.end())) return;
  if (!done) {
    d.practiced.erase(it);
  } else if (std::find(d.mistakes.begin(), d.mistakes.end(), cardIndex) != d.mistakes.end()) {
    d.practiced.push_back(cardIndex);
  } else {
    return;  // no longer in the practice list (new day or deleted note)
  }
  saveState();
}

void Store::clearPracticed(const size_t deckIndex) {
  bool cleared = false;
  for (const size_t d : subtree(deckIndex)) {
    cleared |= !decks_[d].practiced.empty();
    decks_[d].practiced.clear();
  }
  if (cleared) saveState();
}

const std::vector<uint32_t>& Store::mistakes(const size_t deckIndex, const AkTiming& t) {
  rollDay(t);
  return decks_[deckIndex].mistakes;
}

bool Store::loadState() {
  // Today's data lives here only (the add-on writes the first one with the export).
  // Without it, with another export's or with a damaged one, the day starts empty.
  JsonDocument doc;
  switch (readJson(STATE_PATH, MAX_STATE_JSON, doc)) {
    case JsonRead::Ok:
      break;
    case JsonRead::Missing:
    case JsonRead::Unusable:
      return true;
    case JsonRead::NoMemory:
      return false;
  }
  if (std::string(doc["export_id"] | "") != exportId_) return true;
  seq_ = doc["seq"] | 0u;
  todayDay_ = doc["day"] | exportDay_;
  buriedNotes_.clear();
  const JsonArrayConst buried = doc["buried"].as<JsonArrayConst>();
  const size_t buriedCount = std::min(buried.size(), MAX_BURIED_NOTES);
  if (buriedCount) {
    if (!canAllocate(buriedCount * sizeof(BuriedNote))) return false;
    buriedNotes_.reserve(buriedCount);
  }
  for (JsonVariantConst b : buried) {  // note id * 8 + kinds: one JSON value each (see saveState())
    const int64_t v = b.as<int64_t>();
    const auto kinds = static_cast<uint8_t>(v & 7);
    if (buriedNotes_.size() < buriedNotes_.capacity() && kinds) buriedNotes_.push_back({v >> 3, kinds});
  }
  std::sort(buriedNotes_.begin(), buriedNotes_.end(),
            [](const BuriedNote& a, const BuriedNote& b) { return a.noteId < b.noteId; });
  JsonArrayConst decks = doc["decks"].as<JsonArrayConst>();
  for (size_t i = 0; i < decks_.size() && i < decks.size(); i++) {
    JsonObjectConst o = decks[i];
    Deck& d = decks_[i];
    d.newDone = o["new"] | int32_t{0};
    d.reviewsDone = o["rev"] | int32_t{0};
    // The file numbers cards within their deck; in memory they count from Deck::first.
    const auto readList = [&d](JsonArrayConst arr, std::vector<uint32_t>& list) {
      list.clear();
      for (JsonVariantConst v : arr) {
        const uint32_t k = v.as<uint32_t>();
        if (k < d.count) list.push_back(d.first + k);
      }
    };
    readList(o["mistakes"].as<JsonArrayConst>(), d.mistakes);
    readList(o["practiced"].as<JsonArrayConst>(), d.practiced);
  }
  return true;
}

bool Store::saveState() const {
  JsonDocument doc;
  doc["export_id"] = exportId_;
  doc["seq"] = seq_;
  doc["day"] = todayDay_;
  if (!buriedNotes_.empty()) {
    // One number per note (note id * 8 + kinds): a pair would take three JSON slots
    // each, and this document is built at every answer. Note ids (ms) stay far below 2^60.
    JsonArray b = doc["buried"].to<JsonArray>();
    for (const BuriedNote& n : buriedNotes_) b.add(n.noteId * 8 + n.kinds);
  }
  JsonArray arr = doc["decks"].to<JsonArray>();
  for (const auto& d : decks_) {
    JsonObject o = arr.add<JsonObject>();
    o["new"] = d.newDone;
    o["rev"] = d.reviewsDone;
    JsonArray m = o["mistakes"].to<JsonArray>();
    for (const uint32_t i : d.mistakes) m.add(i - d.first);
    if (!d.practiced.empty()) {
      JsonArray p = o["practiced"].to<JsonArray>();
      for (const uint32_t i : d.practiced) p.add(i - d.first);
    }
  }
  // Out of memory (a document missing entries, or no room for the text) must
  // never replace the state with a cut-short file.
  if (doc.overflowed()) return false;
  size_t size = measureJson(doc);
  // load() reads at most MAX_STATE_JSON: past it, the buried notes are left out
  // (siblings come back) rather than a file that cannot be read losing all of today.
  if (size > MAX_STATE_JSON) {
    doc.remove("buried");
    size = measureJson(doc);
    if (size > MAX_STATE_JSON) return false;
  }
  if (!canAllocate(size + 1)) return false;
  std::string out;
  out.reserve(size + 1);
  if (serializeJson(doc, out) != size) return false;
  // Write then swap, so a power cut leaves the old state rather than half a file.
  {
    HalFile f = Storage.open(STATE_TMP_PATH, O_WRONLY | O_CREAT | O_TRUNC);
    if (!f || f.write(out.data(), out.size()) != out.size() || !f.close()) return false;
  }
  return Storage.replaceFile(STATE_TMP_PATH, STATE_PATH);
}

namespace {
struct CardFontPrefs {
  uint8_t pt = DEFAULT_CARD_FONT_PT;
  uint8_t mode = 0;
  bool shuffle = false;
  int resumeDeck = -1;
  bool resumePractice = false;
  std::string resumeExport;
  int resumeCard = -1;
  bool returnAfterJoin = false;
};

CardFontPrefs readCardFontPrefs() {
  CardFontPrefs p;
  std::string json;
  if (!Storage.readFileToString("ANKI", SETTINGS_PATH, 1024, json)) return p;
  JsonDocument doc;
  if (deserializeJson(doc, json) != DeserializationError::Ok) return p;
  p.pt = doc["card_font_pt"] | DEFAULT_CARD_FONT_PT;
  p.mode = doc["card_font_mode"] | 0;
  p.shuffle = doc["practice_shuffle"] | false;
  p.resumeDeck = doc["resume_deck"] | -1;
  p.resumePractice = doc["resume_practice"] | false;
  p.resumeExport = doc["resume_export"] | "";
  p.resumeCard = doc["resume_card"] | -1;
  p.returnAfterJoin = doc["return_after_join"] | false;
  return p;
}

void writeCardFontPrefs(const CardFontPrefs& p) {
  JsonDocument doc;
  doc["card_font_pt"] = p.pt;
  doc["card_font_mode"] = p.mode;
  doc["practice_shuffle"] = p.shuffle;
  doc["resume_deck"] = p.resumeDeck;
  doc["resume_practice"] = p.resumePractice;
  doc["resume_export"] = p.resumeExport;
  doc["resume_card"] = p.resumeCard;
  doc["return_after_join"] = p.returnAfterJoin;
  std::string out;
  serializeJson(doc, out);
  Storage.ensureDirectoryExists("/.crosspoint");
  Storage.writeFile(SETTINGS_PATH, String(out.c_str()));
}
}  // namespace

uint8_t Store::cardFontPt() { return readCardFontPrefs().pt; }

void Store::setCardFontPt(const uint8_t pt) {
  CardFontPrefs p = readCardFontPrefs();
  p.pt = pt;
  writeCardFontPrefs(p);
}

uint8_t Store::cardFontMode() { return readCardFontPrefs().mode; }

void Store::setCardFontMode(const uint8_t mode) {
  CardFontPrefs p = readCardFontPrefs();
  p.mode = mode;
  writeCardFontPrefs(p);
}

bool Store::practiceShuffle() { return readCardFontPrefs().shuffle; }

void Store::setPracticeShuffle(const bool on) {
  CardFontPrefs p = readCardFontPrefs();
  p.shuffle = on;
  writeCardFontPrefs(p);
}

void setReturnAfterJoin(const bool toDecks) {
  CardFontPrefs p = readCardFontPrefs();
  if (p.returnAfterJoin == toDecks) return;
  p.returnAfterJoin = toDecks;
  writeCardFontPrefs(p);
}

bool takeReturnAfterJoin() {
  const bool toDecks = readCardFontPrefs().returnAfterJoin;
  if (toDecks) setReturnAfterJoin(false);
  return toDecks;
}

Store::Resume Store::resumePoint() {
  const CardFontPrefs p = readCardFontPrefs();
  return Resume{p.resumeDeck, p.resumePractice, p.resumeExport, p.resumeCard};
}

void Store::setResumePoint(const Resume& r) {
  CardFontPrefs p = readCardFontPrefs();
  if (p.resumeDeck == r.deck && p.resumePractice == r.practice && p.resumeExport == r.exportId &&
      p.resumeCard == r.card) {
    return;
  }
  p.resumeDeck = r.deck;
  p.resumePractice = r.practice;
  p.resumeExport = r.exportId;
  p.resumeCard = r.card;
  writeCardFontPrefs(p);
}

void formatInterval(const uint32_t secs, char* buf, const size_t len) {
  const double mins = secs / 60.0;
  const double hours = mins / 60.0;
  const double days = hours / 24.0;
  if (secs < 60) {
    snprintf(buf, len, "%us", static_cast<unsigned>(secs));
  } else if (mins < 59.5) {
    snprintf(buf, len, "%.0fm", mins);
  } else if (hours < 23.5) {
    snprintf(buf, len, "%.0fh", hours);
  } else if (days < 29.5) {
    snprintf(buf, len, "%.0fd", days);
  } else if (days < 365) {
    snprintf(buf, len, "%.1fmo", days / 30.0);
  } else {
    snprintf(buf, len, "%.1fy", days / 365.0);
  }
}

}  // namespace anki
