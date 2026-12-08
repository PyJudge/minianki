#include "AnkiHooks.h"

#include <HiddenItems.h>
#include <Logging.h>

#include <ctime>
#include <memory>
#include <new>

#include "AnkiStore.h"

namespace anki {

namespace {
// As CrossPointWebServer's isProtectedItemName: hidden (a dot first) or a system folder.
bool protectedName(const String& name) {
  if (name.startsWith(".")) return true;
  for (const auto* item : FsHelpers::HIDDEN_ITEMS) {
    if (name.equals(item)) return true;
  }
  return false;
}
}  // namespace

void repairAfterRestart() {
  static bool done = false;  // a restart is the only time the resume point is left behind
  if (done) return;
  done = true;
  if (Store::resumePoint().deck < 0) return;
  std::unique_ptr<Store> store(new (std::nothrow) Store());
  if (store && !store->load()) LOG_ERR("ANKI", "repair at boot skipped: %s", store->lastError());
}

void addStatusFields(JsonDocument& doc) { doc["time"] = static_cast<int64_t>(time(nullptr)); }

bool openUploadFile(const String& folder, const char* filePath, HalFile& file) {
  bool protectedFolder = false;
  for (int start = 1, end; start < static_cast<int>(folder.length()); start = end + 1) {
    end = folder.indexOf('/', start);
    if (end < 0) end = folder.length();
    protectedFolder = protectedFolder || protectedName(folder.substring(start, end));
  }
  // The shared code's open (Storage.openFileForWrite), not tried in a protected folder that
  // is not there (the simulator's storage would make it).
  bool opened = (!protectedFolder || Storage.exists(folder.c_str())) && Storage.openFileForWrite("WS", filePath, file);
  if (!opened && !protectedFolder && folder.length() > 1 && Storage.ensureDirectoryExists(folder.c_str())) {
    opened = Storage.openFileForWrite("WS", filePath, file);
  }
  return opened;
}

}  // namespace anki
