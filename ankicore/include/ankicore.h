// C interface of ankicore (Anki 26.09.5 scheduler). Layouts match src/lib.rs.
#pragma once
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AK_MAX_STEPS 16

enum { AK_OK = 0, AK_ERR_ARG = 1, AK_ERR_MISSING_MEMORY_STATE = 2, AK_ERR_INVALID_FSRS_PARAMS = 3 };

typedef struct AkCard {
  int64_t id;
  int64_t last_review_time;
  int32_t due;
  uint32_t interval;
  uint32_t reps;
  uint32_t lapses;
  uint32_t remaining_steps;
  uint32_t original_position;
  float stability;
  float difficulty;
  float desired_retention;
  float decay;
  uint16_t ease_factor;
  uint8_t ctype;  // 0 new, 1 learn, 2 review, 3 relearn
  int8_t queue;   // 0 new, 1 learn, 2 review, 3 day learn, -1 suspended, -2/-3 buried
  uint8_t has_original_position;
  uint8_t has_memory_state;
  uint8_t has_desired_retention;
  uint8_t has_decay;
  uint8_t has_last_review_time;
} AkCard;

typedef struct AkConfig {
  float learn_steps[AK_MAX_STEPS];
  float relearn_steps[AK_MAX_STEPS];
  float fsrs_params[21];
  uint8_t n_learn_steps;
  uint8_t n_relearn_steps;
  uint8_t n_fsrs_params;
  uint8_t fsrs_enabled;
  uint8_t fsrs_short_term_with_steps;
  uint8_t leech_suspend;
  uint32_t graduating_interval_good;
  uint32_t graduating_interval_easy;
  uint32_t maximum_review_interval;
  uint32_t leech_threshold;
  uint32_t minimum_lapse_interval;
  uint32_t cap_answer_time_to_secs;
  float initial_ease;
  float hard_multiplier;
  float easy_multiplier;
  float interval_multiplier;
  float lapse_multiplier;
  float desired_retention;
} AkConfig;

typedef struct AkDayCutoff {
  int64_t creation_secs;
  int32_t creation_mins_west;
  uint8_t has_creation_mins_west;
  uint8_t rollover_hour;
  uint8_t has_rollover_hour;
} AkDayCutoff;

typedef struct AkTiming {
  int64_t now;
  int64_t next_day_at;
  uint32_t days_elapsed;
} AkTiming;

typedef struct AkRevlog {
  int64_t id;
  int64_t cid;
  int32_t interval;
  int32_t last_interval;
  uint32_t ease_factor;
  uint32_t taken_millis;
  uint8_t button_chosen;
  uint8_t review_kind;
  uint8_t leeched;
} AkRevlog;

int32_t ak_timing(const AkDayCutoff* cutoff, int64_t now, int32_t current_mins_west, AkTiming* out);
int32_t ak_answer(const AkCard* card, const AkConfig* config, const AkTiming* timing, uint8_t rating,
                  int64_t answered_at_ms, uint32_t milliseconds_taken, AkCard* out_card, AkRevlog* out_revlog);
int32_t ak_next_intervals(const AkCard* card, const AkConfig* config, const AkTiming* timing, uint32_t out_secs[4]);

#ifdef __cplusplus
}
#endif
