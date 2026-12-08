# miniAnki

**English** | [한국어](README.ko.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md)

**Turn your mini e-reader into an Anki machine.**

miniAnki lets you study your Anki decks on Xteink e-readers (X3, X4, X4 Classic, X4 Pro). Sync once with Anki on
your computer and study offline for as long as you like. Sync again and your reviews land in Anki exactly as if
you had done them there.

<p align="center"><img src="docs/media/study.gif" alt="Studying on the X4 Pro" width="260"></p>

## Features

- **Your own decks.** Pick decks in Anki; the cards, images and review schedule come with them.
- **Works offline.** You only need Wi-Fi or a USB cable to sync.
- **Anki's own scheduler.** The Anki 26.09.5 scheduler (including FSRS 6.6.2) runs on the reader.
  Intervals are checked against Anki's engine, and daily limits and card order follow Anki's rules.
- **Safe sync.** Your collection is backed up first, then your reviews are merged with the same rules as Anki's sync.
  Your next AnkiWeb sync works as usual.
- **Only what changed.** After the first sync, only the decks that changed are sent to the reader again.
  The add-on keeps backups of the reader's decks; `Tools > miniAnki: Restore the reader from a backup...`
  puts one back.

<p align="center"><img src="docs/media/sync.gif" alt="Syncing with Anki" width="640"></p>

## Install

1. **Firmware**: download the file for your reader from the [latest release](../../releases/latest).

   | Reader | File |
   |---|---|
   | X4 Pro | `miniAnki-<version>-crosspoint<base>-x4pro.bin` |
   | X4 Classic (X4C) | `miniAnki-<version>-crosspoint<base>-x4c.bin` |
   | X4 | `miniAnki-<version>-crosspoint<base>-x4.bin` |
   | X3 | `miniAnki-<version>-crosspoint<base>-x3.bin` |

   `<base>` is the CrossPoint Reader version miniAnki is based on. In Chrome or Edge, open
   https://crosspointreader.com/#flash-tools, pick your reader, then choose the file under `Custom .bin`.
   Books on the SD card are not touched.
2. **Anki add-on**: double-click `minianki-<version>.ankiaddon` (or use `Tools > Add-ons > Install from file...`),
   then restart Anki.
3. **Clock**: on the reader, go to `Settings > System > Clock`, set your time zone and tap `Sync Clock Now` once.

Use the firmware and the add-on of the same release (the add-on checks it when it syncs).

## Usage

1. On the reader, open `miniAnki` > `Menu` > `Connect to computer` (Wi-Fi or USB drive).
2. In Anki, open `Tools > miniAnki: Sync with the reader...`. Choose your reader under `Device`, then Wi-Fi or
   the SD card folder. Check the decks you want on the reader and press `Sync`.
3. Study on the reader. Sync again whenever you like.

### Studying on the reader

The card screen has `Menu · Undo · Again · Good` at the bottom, with the next interval above Again and Good.

| Action | X4 Pro (touch) | X3, X4, X4 Classic (buttons) |
|---|---|---|
| Show the answer | Either side button, or tap the card | `Again` or `Good` button |
| Again | Left side button, or tap `Again` | 3rd bottom button |
| Good | Right side button, or tap `Good` | 4th bottom button |
| Undo | Tap `Undo` | 2nd bottom button |
| Menu (flag, delete note, leave the deck) | Tap `Menu` | 1st bottom button |
| Scroll a long card | Swipe up or down | Upper or lower side button |

When there is nothing left to study, the `Again` and `Good` buttons both read `Exit` and go back to the deck list.
`Menu` opens the menu (Undo, if there is something to undo, and leave the deck).

<p align="center"><img src="docs/media/buttons.gif" alt="Studying with buttons on the X4 Classic" width="260"></p>

On button readers, use the side buttons to move through the deck list, `Confirm` opens one,
`Left` opens the menu (connect to computer, card font and size, shuffle, delete a deck) and `Back` goes Home.

### New and missed

`New and missed` on the deck list lets you go over today's cards again: the ones you answered Again and the new
cards you studied today, including those studied in Anki before the sync. Practicing here does not change any card's schedule.
Again keeps a card in the round, Good removes it, and Undo reverses either. If you leave partway through, you
continue with the remaining cards next time. Turn on `Menu > Shuffle new & missed` to shuffle the order each round.

## Limitations

- **No audio or video.** Sound and video on cards are not played.
- Math (MathJax) is approximated with Unicode characters. Arabic and other complex scripts such as Devanagari (Hindi), Thai and Khmer are not displayed.
- Filtered decks are not supported. Change deck options in Anki, not on the reader.
- The reader does not use Anki's load balancer, so a due date may differ by a day or two within the fuzz range.
- Do not use `Settings > OTA update` on the reader: it replaces miniAnki with stock CrossPoint Reader.

## Build

See [docs/BUILD.md](docs/BUILD.md).

## Credits and license

- The firmware (`firmware/`) is a fork of [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader)
  and uses the [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk) (both MIT).
- The scheduler is ported from [Anki](https://github.com/ankitects/anki) (AGPL-3.0-or-later).
- miniAnki is an independent project, not affiliated with Anki or Xteink.

---

If miniAnki helps you study, please give it a ⭐ on GitHub. It helps others find the project.
