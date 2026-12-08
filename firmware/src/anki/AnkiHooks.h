#pragma once

#include <ArduinoJson.h>
#include <HalStorage.h>
#include <WString.h>

// miniAnki's hooks into CrossPoint's shared code. Each is called by one line there,
// marked "miniAnki:"; what it does lives here.
namespace anki {

// ActivityManager::goHome, at most once per boot: after the reader went down inside a
// deck (a power cut or a crash can leave cards.bin behind reviews.log), loads the decks
// once, which redoes the log's last change (Store::repairLastWrite), before File
// Transfer or the USB drive can hand the files out.
void repairAfterRestart();

// CrossPointWebServer::handleStatus: the reader's clock (UTC seconds). The add-on
// refuses to sync when it is more than 5 minutes off, as Anki's sync does.
void addStatusFields(JsonDocument& doc);

// CrossPointWebServer WebSocket START: opens `filePath` (in `folder`) for writing.
// Copied from that handler's open, with one change: when the open fails, the folder is
// made and the open tried again (a folder per deck: the add-on asks for none), but
// never a folder with a protected name in its path (as /mkdir), which must be there.
bool openUploadFile(const String& folder, const char* filePath, HalFile& file);

}  // namespace anki
