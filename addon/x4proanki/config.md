Most of these are set by the Sync window (reader model, Wi-Fi or SD card folder). The ones to change here:

- `keep_logs` (30): how many of the reader's merged review logs are kept on this computer
  (`user_files/<profile>/logs/`). They are what "add the reviews again" uses after a backup of the
  collection was restored.
- `keep_backups` (30): how many of the collection backups made just before a merge are kept
  (the folder `miniAnki` inside Anki's backup folder).
- `keep_reader_backups` (10): how many backups of the reader's decks are kept
  (`user_files/<profile>/reader-backups/`), for `Tools > miniAnki: Restore the reader from a backup...`.
- 0 for any of the three: none is kept (no log, no collection backup before a merge, no reader backup).
- `wifi_host`: the reader's address when `crosspoint.local` is not found (for example `192.168.0.23`).
