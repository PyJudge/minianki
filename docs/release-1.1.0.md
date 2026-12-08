# miniAnki 1.1.0 (CrossPoint 2.1 rc) — release notes draft

Not published yet: to be released after the hardware test (see the end).

Built on CrossPoint Reader 2.1 (release candidate, develop `3393b179`), the same base as 1.0.0.

The firmware files are built from this release's commit (`firmware/` in this repository); the reader shows its
version as `2.1.0-minianki1.1.0-<commit>`.

## What changed

- **Sync works like Anki's own sync, in one direction (reader → Anki).** Nothing recorded on the reader is lost:
  every review reaches Anki's history, and notes deleted on the reader are deleted in Anki.
  - A card changed on both sides takes the later change, as Anki's sync does.
  - Today's study counts and buried sibling cards follow Anki's sync too.
- **Only what changed is sent.** Each deck has its own folder on the reader, and a sync sends only the decks
  that changed. Over Wi-Fi, files go through the reader's faster upload, with the old upload as a fallback.
- **Backups of the reader.** Before a sync replaces the decks on the reader, the add-on keeps a copy on the
  computer. `Tools > miniAnki: Restore the reader from a backup...` puts one back.
- **Anki rolled back.** If Anki loses reviews it had taken from the reader (a backup restored, a full download
  from AnkiWeb), the add-on offers to add them again.
- **Clock check over Wi-Fi.** As in Anki, the sync stops if the reader's clock is more than 5 minutes off or
  not set. Set it in `Settings > System > Clock` and sync again; nothing is lost.
- **Power cut or crash while studying.** The reader repairs its card file from its log at the next start.
- **On the reader**:
  - Sibling cards are buried as in Anki.
  - When a deck is done, `Again` and `Good` read `Exit`, and `Menu` opens the menu.
  - An FSRS card without a memory state is answered as Anki does, instead of stopping the deck.

## Files

| Reader | Firmware |
|---|---|
| X4 Pro | `miniAnki-1.1.0-crosspoint2.1.0rc-x4pro.bin` |
| X4 Classic (X4C) | `miniAnki-1.1.0-crosspoint2.1.0rc-x4c.bin` |
| X4 | `miniAnki-1.1.0-crosspoint2.1.0rc-x4.bin` |
| X3 | `miniAnki-1.1.0-crosspoint2.1.0rc-x3.bin` |

The X3 and X4 files are the same binary; it detects the board at boot.

Anki add-on (all readers): `minianki-1.1.0.ankiaddon`.

Use the firmware and the add-on of the same release. Over Wi-Fi the 1.1 add-on stops when the reader runs 1.0
firmware; a 1.0 reader given 1.1 decks shows "Anki export is damaged or too new" until its firmware is updated.

## Upgrading from 1.0

1. **Sync once more with 1.0.** With the 1.0 add-on and the 1.0 firmware, run
   `Tools > miniAnki: Sync with the reader...`, so that every review on the reader is in Anki.
2. **Optional, for decks with many images: delete the old image folder on a computer.**
   - 1.0 kept the images of all decks in one folder, `anki/media`. The first 1.1 sync removes it over Wi-Fi, one
     file at a time. With thousands of images this can take longer than the sync itself.
   - Deleting the folder on a computer takes seconds. On the reader, open `miniAnki > Menu > Connect to computer >
     USB drive` (or put the SD card in a card reader), then delete the `anki/media` folder.
   - Delete only `anki/media`. Leave the rest of `anki/`: the 1.1 add-on reads the old files once and moves the
     old logs to the computer.
3. **Update the firmware.** Copy the `.bin` for your reader to the SD card (over `File Transfer`, or with the SD
   card in a computer). On the reader, open `Settings > System > SD Card Firmware Update` and choose the file.
   Or flash it at https://crosspointreader.com/#flash-tools (`Custom .bin`). Books on the SD card are not touched.
   Do not use `Settings > OTA update`: it installs stock CrossPoint Reader.
4. **Update the add-on.** Double-click `minianki-1.1.0.ankiaddon` (or `Tools > Add-ons > Install from file...`),
   then restart Anki.
5. **Sync with 1.1.** Run `Tools > miniAnki: Sync with the reader...` again. The first sync sends every deck
   again in the new layout and removes the reader's old files.
   - Until it ends, the reader shows "Transfer not finished" and opens no decks.
   - If it stops part-way, sync again: it goes on from where it stopped.

Between steps 3 and 5 the reader opens no decks: it shows "Anki export is too old: sync again".

## Known differences from Anki

- The reader does not use Anki's load balancer, so a due date may differ by a day or two within the fuzz range.
- The reader computes FSRS with another math library than Anki's. At a rounding edge, a long interval (about
  1,000 days) can come out one day shorter (about 1 answer in 4,800 in our comparison with Anki). Anki itself can
  differ like this between platforms.

## Testing

All add-on and firmware tests pass, including a comparison of the merge with Anki's own sync server.

Tested on the X4 Pro: the upgrade from 1.0 as above (the last 1.0 sync, the firmware from the SD card, the first
1.1 sync over Wi-Fi with 4 decks, 2,913 cards and 20 MB of images), then studying. The X3, X4 and X4 Classic
builds were tested in the simulator only.
