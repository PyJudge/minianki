"""Study Anki decks on an Xteink reader (X3, X4, X4C or X4 Pro) without a network.

Tools > <name>: Sync with the reader...  (reader reviews -> collection, then the reader's decks that
changed out again with their current schedule; decks can be added there, and are deleted on the reader)
Tools > <name>: Restore the reader from a backup...  (the decks as they were before a sync changed them)

The slow steps (reading from and sending to the reader, converting cards,
merging) run off the main thread (QueryOp), one after another, with a progress
window that says which step is running and what the last one did.
"""

from __future__ import annotations

try:
    from aqt import mw
except ImportError:  # imported outside Anki (cli, tests)
    mw = None

if mw is not None:
    import json
    import os
    import threading
    import time

    from aqt.operations import QueryOp
    from aqt.qt import (QAction, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
                        QMessageBox, Qt, QTimer, QTreeWidget, QTreeWidgetItem, QVBoxLayout, qconnect)
    from aqt.utils import askUser, showInfo, showWarning

    from . import backup, checks, fmt, readerdecks, readerstate
    from .exporter import Changes, ExportError, compare, export_decks, finish_sync, restore_interrupted
    from .merger import MergeWriteError, merge_log, missing_reviews, pending_count
    from .wifi import DEFAULT_HOST, Device, WifiError, forget_sent, pull, push, resuming

    ADDON = __name__.split(".")[0]

    def _state_dir() -> str:
        d = os.path.join(mw.addonManager.addonsFolder(ADDON), "user_files", mw.pm.name)
        os.makedirs(d, exist_ok=True)
        return d

    def _config() -> dict:
        return mw.addonManager.getConfig(ADDON) or {}

    def _save_config(**kw) -> None:
        cfg = _config()
        cfg.update(kw)
        mw.addonManager.writeConfig(ADDON, cfg)

    def _device() -> str:
        """The reader model chosen in the Sync box (fmt.DEVICES id)."""
        d = _config().get("device")
        return d if d in fmt.DEVICES else fmt.DEFAULT_DEVICE

    def _dev() -> str:
        return fmt.device_label(_device())

    def _join() -> str:
        return f"on the {_dev()}: miniAnki > Menu > Connect to computer > Join a Network"

    def _mismatch(found: str, sd_card: bool) -> str:
        """Message when the reader is another model than the Device setting."""
        what = "The SD card was written for" if sd_card else "The reader on Wi-Fi is"
        return (f"{what} an {fmt.device_label(found)}, but Device is set to {_dev()}. Nothing was changed. "
                f"Choose {fmt.device_label(found)} and sync again.")

    def _sd_root(path: str) -> str:
        """The SD card's top folder, also when the user picked its /anki folder."""
        if os.path.basename(os.path.normpath(path)).lower() == fmt.SD_DIR and readerstate.ours(path):
            return os.path.dirname(os.path.normpath(path))  # also a send that did not finish
        return path

    def _pick_sd_root() -> str | None:
        start = _config().get("sd_root") or ""
        path = QFileDialog.getExistingDirectory(mw, f"Select the top folder of the {_dev()} SD card", start)
        if not path:
            return None
        path = _sd_root(path)
        _save_config(sd_root=path)
        return path

    def _wifi_host() -> str:
        return _config().get("wifi_host") or DEFAULT_HOST

    def _wifi_root() -> str:
        """Local copy of the reader's SD files, worked on as if it were the card: one
        per device, so readers synced in turn never mix (the X4 Pro keeps its first name)."""
        d = _device()
        return os.path.join(_state_dir(), "wifi-sd" if d == fmt.DEFAULT_DEVICE else f"wifi-sd-{d}")

    def _pick_target(title: str, what: str) -> str | None:
        """'wifi', or the SD card folder; None when cancelled. `what`: what the command
        does. The Device choice (which reader model) is saved with the add-on's config."""
        dlg = QDialog(mw)
        dlg.setWindowTitle(f"{fmt.MENU_NAME}: {title}")
        lay = QVBoxLayout(dlg)
        row = QHBoxLayout()
        row.addWidget(QLabel("Device:"))
        combo = QComboBox()
        ids = list(fmt.DEVICES)
        for d in ids:
            combo.addItem(fmt.device_label(d))
        combo.setCurrentIndex(ids.index(_device()))
        row.addWidget(combo)
        row.addStretch(1)
        lay.addLayout(row)
        text = QLabel()
        text.setWordWrap(True)
        lay.addWidget(text)

        def describe() -> None:
            dev = fmt.device_label(ids[combo.currentIndex()])
            usb_drive = fmt.DEVICES[ids[combo.currentIndex()]]["usb"]
            usb = f"the {dev} connected as a USB drive or " if usb_drive else ""
            text.setText(f"{what.replace('{dev}', dev)}\n\n"
                         f"Wi-Fi: the add-on finds the {dev} on your network once you turn it on (on the {dev}: "
                         "miniAnki > Menu > Connect to computer > Join a Network), before or after this.\n"
                         f"SD card folder: pick the top folder of its SD card, with {usb}the card in a card reader.")

        describe()
        combo.currentIndexChanged.connect(lambda _i: describe())
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        wifi = bb.addButton("Wi-Fi", QDialogButtonBox.ButtonRole.AcceptRole)
        card = bb.addButton("SD card folder...", QDialogButtonBox.ButtonRole.AcceptRole)
        (card if _config().get("transfer") == "folder" else wifi).setDefault(True)
        chosen: list[str] = []
        wifi.clicked.connect(lambda: (chosen.append("wifi"), dlg.accept()))
        card.clicked.connect(lambda: (chosen.append("folder"), dlg.accept()))
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if not dlg.exec() or not chosen:
            return None
        _save_config(device=ids[combo.currentIndex()], transfer=chosen[0])
        return "wifi" if chosen[0] == "wifi" else _pick_sd_root()

    def _connect(then) -> None:
        """Waits off the main thread until the reader is on the network (either side
        may start first), then then(device, its firmware version) on the main thread. Esc cancels."""
        host = _wifi_host()
        cancel = threading.Event()
        watch = QTimer(mw)  # the progress window's Esc is read on the main thread
        qconnect(watch.timeout, lambda: mw.progress.want_cancel() and cancel.set())
        watch.start(200)

        def wait(_col):
            probe = Device(host, timeout=3, retries=0)
            deadline = time.time() + 15 * 60
            while time.time() < deadline and not cancel.is_set():
                try:
                    return probe.status()
                except WifiError:
                    cancel.wait(1.0)
            return None

        def found(st) -> None:
            watch.stop()
            if st is None:
                if not cancel.is_set():
                    showWarning(f"The {_dev()} did not appear in 15 minutes ({host}). Check that it is on the same "
                                "Wi-Fi as this computer.")
                return
            found_dev = fmt.device_from_status(st.get("device") or "")
            if st.get("device") and found_dev is None:
                if not askUser(f"The reader at {host} reports itself as {st['device']}, not an Xteink X3, X4, "
                               "X4C or X4 Pro. Continue?",
                               defaultno=True):
                    return
            elif found_dev and found_dev != _device():
                showWarning(_mismatch(found_dev, sd_card=False))  # before anything is read or written
                return
            _did(f"Connected to the {_dev()} ({host})")
            then(Device(host), st.get("version") or "")

        def failed(e: Exception) -> None:
            watch.stop()
            showWarning(f"Could not look for the {_dev()}: {e}")

        QueryOp(parent=mw, op=wait, success=found).failure(failed).without_collection() \
            .with_progress(f"Looking for the {_dev()} on the network...\nTurn it on: {_join()}.\n(Esc cancels)") \
            .run_in_background()

    # Steps done in the running command, shown above the current one ("✓ ...").
    _done: list[str] = []
    _extra: list[str] = []  # lines for the summary of an export
    _backed_up: list[str] = []  # the collection backup made by the running command, if any

    def _did(text: str) -> None:
        _done.append(f"✓ {text}")

    def _step(label: str, work, then, failed) -> None:
        """Runs work(progress) off the main thread under a progress window showing
        the steps done, then `label`; then(result) or failed(error) runs on the main
        thread. progress(text) adds text under `label`; progress.cancelled() says
        whether the user pressed Esc (a step that can stop between files or decks
        asks it and raises fmt.Cancelled)."""
        head = "\n".join(_done + [label])
        cancel = threading.Event()
        watch = QTimer(mw)  # the progress window's Esc is read on the main thread
        qconnect(watch.timeout, lambda: mw.progress.want_cancel() and cancel.set())
        watch.start(200)

        def progress(text: str) -> None:
            mw.taskman.run_on_main(lambda: mw.progress.update(label=f"{head}\n{text}" if text else head))

        progress.cancelled = cancel.is_set

        def run(_col):
            # The previous step's window can still be open (aqt closes a window shown
            # under 0.5 s later, and ignores the start() made meanwhile): set the text.
            progress("")
            return work(progress)

        def done(result) -> None:
            watch.stop()
            then(result)

        def stopped(e: Exception) -> None:
            watch.stop()
            failed(e)

        QueryOp(parent=mw, op=run, success=done).failure(stopped).with_progress(head).run_in_background()

    def _why(e: Exception) -> str:
        """An error for a message; a step the user cancelled says so."""
        if isinstance(e, fmt.Cancelled):
            return "cancelled"
        return str(e) if isinstance(e, (ExportError, WifiError, backup.RestoreError)) else f"{type(e).__name__}: {e}"

    def _deck_counts(did: int) -> str:
        n = mw.col.db.scalar("select count() from cards where did = ? and odid = 0", did)
        lent = mw.col.db.scalar("select count() from cards where odid = ?", did)
        # Cards lent to a filtered deck are not sent: empty that deck first.
        return f"{n} (+{lent} in filtered)" if lent else str(n)

    def _pick_decks(on_reader: list[int]) -> list[int] | None:
        """The sync window: the decks on the reader (always synced, no checkbox) above,
        the other decks below (checked ones go onto the reader). Returns the checked
        decks, or None when cancelled."""
        dlg = QDialog(mw)
        dlg.setWindowTitle(f"{fmt.MENU_NAME}: Sync")
        dlg.resize(480, 560)
        lay = QVBoxLayout(dlg)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Deck", "Cards"])
        tree.setColumnWidth(0, 350)
        here = set(on_reader)
        top_on = QTreeWidgetItem(tree)
        top_on.setText(0, f"On the {_dev()} (always synced)" if here else f"On the {_dev()}: no decks yet")
        top_off = QTreeWidgetItem(tree)
        top_off.setText(0, f"Not on the {_dev()} (check to add)")
        for t in (top_on, top_off):
            f = t.font(0)
            f.setBold(True)
            t.setFont(0, f)
        nodes: dict[tuple[bool, str], QTreeWidgetItem] = {}
        for d in sorted(mw.col.decks.all_names_and_ids(), key=lambda d: d.name.lower().split("::")):
            on = d.id in here
            dyn = bool(mw.col.decks.get(d.id).get("dyn"))
            if not on and dyn:
                continue  # filtered decks hold borrowed cards; their home decks are sent
            # Under its nearest parent in the same section, else at the section's top
            # with the rest of its name.
            parts = d.name.split("::")
            parent, label = (top_on if on else top_off), d.name
            for k2 in range(len(parts) - 1, 0, -1):
                p = nodes.get((on, "::".join(parts[:k2])))
                if p is not None:
                    parent, label = p, "::".join(parts[k2:])
                    break
            it = QTreeWidgetItem(parent)
            it.setText(0, label)
            it.setText(1, _deck_counts(d.id))
            it.setData(0, Qt.ItemDataRole.UserRole, d.id)
            if not on:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Unchecked)
            nodes[(on, d.name)] = it
        tree.expandAll()

        def follow_parent(item, _col) -> None:
            # A checked deck goes with its subdecks: show them checked too.
            state = item.checkState(0)
            for n in range(item.childCount()):
                child = item.child(n)
                if child.checkState(0) != state:
                    child.setCheckState(0, state)

        tree.itemChanged.connect(follow_parent)
        lay.addWidget(tree)
        note = QLabel(f"Decks on the {_dev()} are synced every time. To take one off, delete it on the {_dev()} "
                      "(deck list > Menu). Decks you check are added with their subdecks.")
        note.setWordWrap(True)
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Sync")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if not dlg.exec():
            return None
        return [it.data(0, Qt.ItemDataRole.UserRole) for (on, _n), it in nodes.items()
                if not on and it.checkState(0) == Qt.CheckState.Checked]

    def _chosen_before() -> list[int]:
        """The decks the X4ProAnki 1.3.1 Export last chose on this computer (its exports did not
        record them on the reader): by id, or by name for choices saved before that."""
        cfg = _config()
        if "deck_ids" in cfg:
            return [i for i in cfg["deck_ids"] if mw.col.decks.get(i, default=False)]
        return [i for i in (mw.col.decks.id_for_name(n) for n in cfg.get("decks", [])) if i]

    def _export_summary(rep) -> str:
        msg = f"{rep.cards} cards on the reader; {len(rep.remade)} decks made again ({rep.converted} cards, " \
            f"{rep.image_bytes // 1024} KB of images)."
        if rep.skipped_filtered:
            msg += f"\n{rep.skipped_filtered} cards in filtered decks were left out."
        msg += f"\nCard font: {rep.font_family}"
        if rep.font_borrowed:
            msg += f" ({rep.font_borrowed} characters it lacks were drawn with other installed fonts)"
        if rep.images_missing:
            msg += f"\n{rep.images_missing} images were missing from the media folder."
        return msg

    def _export_error(e: Exception) -> str:
        if isinstance(e, fmt.Cancelled):
            return "Cancelled. The decks on the reader are as they were."
        if isinstance(e, ExportError):
            return str(e)
        if isinstance(e, OSError):  # SD card full, removed, read-only, locked...
            return (f"Writing the decks stopped: {e}\n\nThe SD card keeps its previous decks (or the next sync "
                    "finishes writing the new ones). Check that the card is inserted and has free space, then sync "
                    "again.")
        return f"Writing the decks failed ({type(e).__name__}): {e}\n\nThe SD card keeps its previous decks."

    def _pull_step(dev: Device, root: str, done) -> None:
        def failed(e: Exception) -> None:
            if isinstance(e, fmt.Cancelled):
                showWarning("Cancelled. Nothing was changed.")
            else:
                showWarning(f"Could not read from the {_dev()}: {e}")

        def pulled(_r) -> None:
            _did(f"Got the {_dev()}'s reviews")
            done()

        _step(f"Getting the {_dev()}'s reviews... (Esc cancels)",
              lambda progress: pull(dev, root, progress=progress, cancelled=progress.cancelled), pulled, failed)

    def _keep(name: str, default: int) -> int:
        """How many of something to keep (config keep_logs, keep_backups, keep_reader_backups)."""
        v = _config().get(name, default)
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else default

    def _backup_collection() -> None:
        """Anki's backup of the collection, in this add-on's own folder inside the
        profile's backup folder; the newest keep_backups stay."""
        keep = _keep("keep_backups", backup.KEEP_BACKUPS)
        if keep == 0:
            return  # the user wants none
        folder = backup.collection_backup_folder(mw.pm.backupFolder())
        os.makedirs(folder, exist_ok=True)
        mw.col.create_backup(backup_folder=folder, force=True, wait_for_completion=True)
        backup.prune_collection_backups(folder, keep)
        _backed_up.append(folder)

    def _merge_failed(e: Exception, what: str = "Merge") -> None:
        mw.reset()
        if isinstance(e, MergeWriteError):
            made = (f"A backup was made just before, in the folder {fmt.MENU_NAME} of Anki's backups: restore it "
                    "with File > Switch Profile > Open Backup before syncing again." if _backed_up else
                    "No backup was made (keep_backups is 0 in the add-on's settings): restore one of Anki's own "
                    "backups with File > Switch Profile > Open Backup before syncing again.")
            showWarning(f"{what} stopped while writing to the collection: {e}\n\nIt may be partly changed. {made} "
                        "The reviews stay on the reader.")
        else:  # nothing was written before this point
            showWarning(f"{what} failed. The collection was not changed and the reviews stay on the reader.\n\n{e}")

    def on_sync() -> None:
        _done.clear()
        _extra.clear()
        _backed_up.clear()
        # "{dev}" is filled in by the box with the device chosen there.
        after = " (after a backup)" if _keep("keep_backups", backup.KEEP_BACKUPS) else ""
        target = _pick_target("Sync", f"Adds the reviews done on the {{dev}} to Anki{after}, then, when Anki "
                              "has something new for them, puts the decks that changed on the {dev} out again with "
                              "their current schedule. You can add decks; decks "
                              "already on the {dev} are always synced (delete one on the {dev} to take it off).")
        if not target:
            return
        if target == "wifi":
            root = _wifi_root()
            _connect(lambda dev, firmware: _pull_step(dev, root, lambda: _sync(dev, root, firmware)))
            return
        on_card = _card_device(target)
        if on_card and on_card != _device():
            showWarning(_mismatch(on_card, sd_card=True))
            return
        if not os.path.exists(os.path.join(target, fmt.SD_DIR)) and not askUser(
                f"There is no {_dev()} export in\n{target}\n\nWrite a new one there? This adds the folders "
                f"{fmt.SD_DIR}/ and .fonts/ and the file {fmt.LAUNCHER}. Choose the top folder of the SD card."):
            return
        _sync(None, target, None)

    def _card_device(root: str) -> str | None:
        """The device an SD card's export was written for (None: no export, or unreadable)."""
        try:
            with open(os.path.join(root, fmt.SD_DIR, "export.json"), encoding="utf-8") as f:
                d = json.load(f).get("device")
        except (OSError, ValueError, AttributeError):
            return None
        return d if d in fmt.DEVICES else None

    def _sync(dev: Device | None, root: str, firmware: str | None) -> None:
        """Main thread: the checks, which decks are on the reader, the window, then merge, write, send."""
        try:
            restore_interrupted(root)
            try:
                checks.before_sync(mw.col, root, _state_dir(), firmware)
            except checks.ClockProblem as e:
                # The reader cannot take its day back, so after its time zone is set the same
                # answers still look off: the user says whether to merge them anyway.
                if not askUser(f"{e}\n\nThe reviews keep their real times in Anki; only the reader's "
                               "today counts were off.\n\nMerge now? (Yes: the time zone is set, or merge "
                               "anyway. No: stop, nothing is changed.)", defaultno=True):
                    return
                checks.before_sync(mw.col, root, _state_dir(), firmware, clock_ok=True)
            try:
                rd = readerdecks.read(mw.col, root, _chosen_before())
            except readerdecks.ReaderDecksError as e:
                # Deck files without export.json: a Wi-Fi send that did not finish. With no
                # reviews waiting on it, the decks can be written anew here.
                left = pending_count(mw.col, root, _state_dir()) if e.unfinished else 0
                if not e.unfinished or left:
                    showWarning(f"Sync stopped before changing anything: {e}"
                                + (f"\n\nIt also holds {left} reviews that are not in Anki yet." if left else ""))
                    return
                if not askUser(f"{e}\n\nOr write the decks anew here, over the unfinished ones (no reviews are "
                               "waiting on the reader). Write them anew?", defaultno=True):
                    return
                rd = readerdecks.ReaderDecks()
            n = pending_count(mw.col, root, _state_dir(), any_collection=True) if rd.other_collection else 0
            if dev is None and checks.card_firmware(root) is None:
                # No version left on the card (a reader that has not opened these decks yet).
                _extra.append(f"The {_dev()} needs miniAnki firmware {fmt.addon_version()} to open these decks.")
        except checks.StopSync as e:
            showWarning(f"Sync stopped before changing anything.\n\n{e}")
            return
        except Exception as e:  # noqa: BLE001 — unreadable files, a newer reader's log: say so, change nothing
            showWarning(f"Sync stopped before changing anything: {e}")
            return
        discard = False
        if rd.other_collection:
            kept = ("are kept on this computer (the add-on's logs folder) but do not reach Anki"
                    if _keep("keep_logs", readerstate.KEEP_LOGS) else
                    "are lost (keep_logs is 0 in the add-on's settings: no logs are kept)")
            if not askUser(f"The {_dev()} holds decks of another Anki collection (another profile, or another "
                           f"computer's collection). Syncing here takes them off the {_dev()}"
                           + (f"; its {n} reviews not yet in that collection {kept}" if n else "")
                           + ".\n\nSync with this collection anyway?", defaultno=True):
                return
            rd, discard = readerdecks.ReaderDecks(), True
        chosen = _pick_decks(readerdecks.included(mw.col, rd.roots, rd.excluded))
        if chosen is None:
            return
        for did in chosen:
            readerdecks.add(mw.col, rd, did)
        if discard:
            _write(dev, root, rd, None, None, discard=True)
        else:
            _rolled_back(lambda readd: _merge(dev, root, rd, readd))

    def _rolled_back(then) -> None:
        """Reviews merged from a reader that Anki no longer has (a backup restored, a full
        download from AnkiWeb): asks whether to add them again, then then(logs to add again)."""
        try:
            n, paths = missing_reviews(mw.col, _state_dir())
        except Exception:  # noqa: BLE001 — the kept logs are only a safety net
            n, paths = 0, []
        choice = _ask_readd(n) if n else "skip"
        if choice == "add":
            then(paths)
        elif choice == "skip":
            if n:
                readerstate.decline(paths)  # not asked about again
            then([])
        # Cancel, Esc or closing the window: nothing is changed and the sync stops.

    def _ask_readd(n: int) -> str | None:
        """"add", "skip" (do not add, do not ask again) or None (cancel the sync)."""
        box = QMessageBox(mw)
        box.setWindowTitle(fmt.MENU_NAME)
        box.setText(f"{n} reviews that were added from the {_dev()} are no longer in Anki (a backup restored, or a "
                    "full download from AnkiWeb?). They are kept in the add-on's logs.\n\nAdd them again?")
        add = box.addButton("Add again", QMessageBox.ButtonRole.AcceptRole)
        skip = box.addButton("Don't add", QMessageBox.ButtonRole.DestructiveRole)
        box.setEscapeButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
        box.setDefaultButton(add)
        box.exec()
        return "add" if box.clickedButton() is add else "skip" if box.clickedButton() is skip else None

    def _merge(dev: Device | None, root: str, rd, readd: list[str]) -> None:
        def merge_and_compare(_progress):
            # Over Wi-Fi the reader's own card file is asked for only to check its last change.
            cards = (lambda did: dev.download(f"/{fmt.SD_DIR}/{fmt.DECKS_DIR}/{did}/cards.bin")) if dev else None
            rep = merge_log(mw.col, root, _state_dir(), before_write=_backup_collection, readd=readd,
                            keep_logs=_keep("keep_logs", readerstate.KEEP_LOGS), reader_cards=cards)
            try:  # off the main thread too: it reads every card of the reader's decks and hashes their images
                changes = compare(mw.col, root, _state_dir(), rd.roots, rd.excluded, device=_device())
            except Exception as e:  # noqa: BLE001 — cannot tell: make the export again
                changes = Changes([f"could not compare with the reader's export ({e})"], full=True)
            return rep, changes

        def merged(result) -> None:
            rep, changes = result
            mw.reset()
            _did(f"Added {rep.reviews} reviews to Anki" if rep.reviews else "No new reviews to add")
            if changes:
                _write(dev, root, rd, rep, changes)
            else:  # Anki has nothing new for the reader's decks: they stay, the merged log goes
                finish_sync(root)
                _send(dev, root, rd, rep, None, [])

        _step(f"Adding the {_dev()}'s reviews to Anki...", merge_and_compare, merged, _merge_failed)

    def _send(dev: Device | None, root: str, rd, rep, exp, why: list[str]) -> None:
        """Wi-Fi: sends what changed in the staging folder (a new export, or only the
        removal of the merged log), then the summary. On an SD card everything is written already."""
        if dev is None:
            _done_summary(rep, exp, None, rd, why)
            return

        def sent(n: int) -> None:
            if n:
                _did(f"Sent {n} changed files to the {_dev()}")
            _done_summary(rep, exp, n, rd, why)

        def push_failed(e: Exception) -> None:
            if rep is None:
                showWarning(f"Sending stopped: {_why(e)}\n\nSync again to finish sending: files already sent are "
                            "not sent again.")
                return
            rep.notes.append(_not_updated(rep, f"the {_dev()} was", e, "Sync again over Wi-Fi: it goes on from the "
                                          "last file sent" + (", and reviews already added are not counted twice."
                                                              if _merged(rep) else ".")))
            _done_summary(rep, None, None, rd, None)

        _step(f"Sending to the {_dev()}... (Esc cancels)",
              lambda progress: push(dev, root, progress=progress, cancelled=progress.cancelled), sent, push_failed)

    def _write(dev: Device | None, root: str, rd, rep, changes, discard: bool = False) -> None:
        """The reader's decks that changed, with their current schedule, into the staging
        folder or on the SD card (after a backup of the export that is there), then
        (Wi-Fi) sent. `changes`: what compare() found (shown in the summary)."""
        def write_failed(e: Exception) -> None:
            if rep is None:
                showWarning(_export_error(e))
                return
            rep.notes.append(_not_updated(rep, f"the decks on the {_dev()} were", e, "Sync again to update them."))
            _done_summary(rep, None, None, rd, None)

        def work(progress):
            try:
                backup.save_reader(root, _state_dir(), _keep("keep_reader_backups", backup.KEEP_READER_BACKUPS))
            except OSError:
                pass  # no room for a backup must not keep the reader from its decks
            return export_decks(mw.col, rd.roots, root, _state_dir(), excluded=rd.excluded, discard_pending=discard,
                                progress=progress, device=_device(), changes=changes,
                                keep_logs=_keep("keep_logs", readerstate.KEEP_LOGS), cancelled=progress.cancelled)

        def written(exp) -> None:
            _did(f"Converted {exp.converted} cards for the {_dev()}")
            _send(dev, root, rd, rep, exp, changes.reasons if changes is not None else [])

        _step(f"Converting the cards for the {_dev()} (text, images, font)... (Esc cancels)", work, written,
              write_failed)

    def _merged(rep) -> bool:
        """The sync added something from the reader to Anki."""
        return bool(rep.reviews or rep.notes_deleted or rep.flags)

    def _not_updated(rep, what: str, e: Exception, then: str) -> str:
        """The summary's note that the reader was not updated; it says the reviews are safe
        only when some were merged."""
        text = ("The reviews are in Anki, but " if _merged(rep) else "") + f"{what} not updated ({_why(e)}). {then}"
        return text[0].upper() + text[1:]

    def _done_summary(rep, exp, sent: int | None, rd, why: list[str] | None) -> None:
        """`why`: the reasons the decks were exported again; [] with no export = kept as
        they were; None when the sync stopped before the reader was updated."""
        lines = []
        if rep is not None and _merged(rep):
            lines.append(f"Added {rep.reviews} reviews from the {_dev()}"
                         + (" (a backup was made first)." if _backed_up else "."))
            if rep.readded:
                lines.append(f"Of them, added again from the add-on's logs: {rep.readded}")
            if rep.flags:
                lines.append(f"Flags set or cleared on the {_dev()}, now in Anki: {rep.flags}")
            lines.append(f"Cards taking the {_dev()}'s state (changed there last): {rep.applied}")
            lines.append(f"Cards keeping Anki's state (changed in Anki last; reviews added to history): "
                         f"{rep.revlog_only}")
            lines.append(f"Counted as studied today in Anki (toward the daily limits): {rep.studied_today}")
            lines.append(f"Notes deleted on the {_dev()}, now deleted in Anki: {rep.notes_deleted}")
        elif rep is not None:
            lines.append(f"No new reviews on the {_dev()}.")
        if exp is None and why == []:
            names = [mw.col.decks.name(d) for d in rd.roots if mw.col.decks.get(d, default=False)]
            lines.append(f"On the {_dev()}: {', '.join(names) if names else 'no decks'} — "
                         + (f"the transfer that had stopped was finished ({sent} files sent)." if sent else
                            "unchanged, nothing new in Anki for them."))
        if exp is not None:
            names = exp.deck_names
            where = f"sent to the {_dev()} ({sent} changed files)" if sent is not None else "written to the SD card"
            lines.append(f"On the {_dev()}: {', '.join(names) if names else 'no decks'} — {where}.")
            if why:
                lines.append("Exported again because: " + "; ".join(why) + ".")
            lines.append(_export_summary(exp))
            lines += _extra
        notes = [n for n in (rep.notes if rep is not None else []) if not n.startswith("No reviews")]
        showInfo("\n".join(lines) + "".join("\n\n" + n for n in notes))

    # --- Restore the reader from a backup ---------------------------------------

    def _pick_backup(backups: list[dict]) -> dict | None:
        """The window listing the reader backups (newest first); the one chosen, or None."""
        dlg = QDialog(mw)
        dlg.setWindowTitle(f"{fmt.MENU_NAME}: Restore the {_dev()} from a backup")
        dlg.resize(620, 360)
        lay = QVBoxLayout(dlg)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Saved", "Decks", "Cards", "Export"])
        tree.setColumnWidth(0, 150)
        tree.setColumnWidth(1, 260)
        for b in backups:
            it = QTreeWidgetItem(tree)
            it.setText(0, time.strftime("%Y-%m-%d %H:%M", time.localtime(b.get("saved_at", 0))))
            it.setText(1, ", ".join(b.get("decks", [])) or "no decks")
            it.setText(2, str(b.get("cards", 0)))
            it.setText(3, b.get("export_id", ""))
        tree.setCurrentItem(tree.topLevelItem(0))
        lay.addWidget(tree)
        note = QLabel(f"The decks of the chosen backup replace those on the {_dev()}, with the schedule they had "
                      "then. Reviews still on it are added to Anki first; the next sync brings the decks up to date.")
        note.setWordWrap(True)
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Restore")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if not dlg.exec() or tree.currentItem() is None:
            return None
        return backups[tree.indexOfTopLevelItem(tree.currentItem())]

    def on_restore() -> None:
        _done.clear()
        _backed_up.clear()
        made = _keep("keep_reader_backups", backup.KEEP_READER_BACKUPS) > 0
        target = _pick_target("Restore from a backup", "Puts a backup of the decks on the {dev} back on it ("
                              + ("the add-on keeps one from before each sync that changed them" if made else
                                 "no new backups are made: keep_reader_backups is 0 in the add-on's settings")
                              + "). Reviews still on the {dev} are added to Anki first.")
        if not target:
            return
        if not _my_backups():  # before the reader is looked for
            showWarning(f"There is no backup of an {_dev()} with this collection's decks"
                        + (" yet. The add-on makes one before each sync that changes the decks on the reader." if made
                           else ". None are made: keep_reader_backups is 0 in the add-on's settings."))
            return
        if target == "wifi":
            root = _wifi_root()
            _connect(lambda dev, firmware: _pull_step(dev, root, lambda: _restore(dev, root, firmware)))
            return
        on_card = _card_device(target)
        if on_card and on_card != _device():
            showWarning(_mismatch(on_card, sd_card=True))
        elif readerstate.foreign(target):
            showWarning(f"{os.path.join(target, fmt.SD_DIR)} is a folder that this add-on did not write. Nothing "
                        "was changed. Choose the top folder of the reader's SD card.")
        else:
            _restore(None, target, None)

    def _my_backups() -> list[dict]:
        """The reader backups of this collection and the chosen reader model, newest first."""
        return [b for b in backup.reader_backups(_state_dir())
                if b.get("collection") == fmt.collection_id(mw.col) and b.get("device") == _device()]

    def _restore(dev: Device | None, root: str, firmware: str | None) -> None:
        if firmware is None:  # an SD card folder: the version the reader left on it, if any
            firmware = checks.card_firmware(root)
        problem = fmt.firmware_problem(firmware) if firmware is not None else None
        if problem:
            showWarning(problem)
            return
        choice = _pick_backup(_my_backups())
        if choice is None:
            return

        def merge(_progress):
            # Never lose answers: what the reader holds goes into Anki before its files are replaced.
            restore_interrupted(root)
            return merge_log(mw.col, root, _state_dir(), before_write=_backup_collection,
                             keep_logs=_keep("keep_logs", readerstate.KEEP_LOGS))

        def refused(e: Exception) -> None:
            _merge_failed(e, f"The backup was not put back: adding the {_dev()}'s reviews to Anki first")

        def merged(rep) -> None:
            mw.reset()
            _did(f"Added {rep.reviews} reviews to Anki" if rep.reviews else "No new reviews to add")

            def put_back(progress):
                # A restore of this backup that stopped while sending: the push sends the rest.
                if dev is None or not resuming(root, choice["export_id"]):
                    backup.restore(choice["path"], root, _state_dir())
                    if dev is not None:
                        forget_sent(root)  # the reader's files are not known to be what was last sent
                return push(dev, root, progress=progress, cancelled=progress.cancelled) if dev is not None else None

            def done(sent) -> None:
                where = f"sent to the {_dev()} ({sent} files)" if sent is not None else "written to the SD card"
                showInfo(f"The backup of {time.strftime('%Y-%m-%d %H:%M', time.localtime(choice.get('saved_at', 0)))} "
                         f"({', '.join(choice.get('decks', [])) or 'no decks'}, {choice.get('cards', 0)} cards) was "
                         f"{where}.\n\nSync to bring its decks up to date with Anki."
                         + (f"\n\nAdded {rep.reviews} reviews from the {_dev()} to Anki first." if rep.reviews else ""))

            def failed(e: Exception) -> None:
                in_anki = f" The {_dev()}'s reviews are in Anki." if rep.reviews else ""
                if isinstance(e, backup.RestoreError):  # refused before anything was removed
                    showWarning(f"The backup was not put back: {e} Nothing was changed there.{in_anki}")
                    return
                showWarning(f"Putting the backup back stopped: {_why(e)}\n\nRestore again to finish: files already "
                            f"sent are not sent again.{in_anki}")

            _step(f"Putting the backup back on the {_dev()}... (Esc cancels)", put_back, done, failed)

        _step(f"Adding the {_dev()}'s reviews to Anki...", merge, merged, refused)

    for label, command in ((f"{fmt.MENU_NAME}: Sync with the reader...", on_sync),
                           (f"{fmt.MENU_NAME}: Restore the reader from a backup...", on_restore)):
        act = QAction(label, mw)
        act.triggered.connect(command)
        mw.form.menuTools.addAction(act)
