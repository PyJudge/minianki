"""Study Anki decks on an Xteink reader (X3, X4, X4C or X4 Pro) without a network.

Tools > <name>: Sync with the reader...  (reader reviews -> collection, then the reader's decks out
again with their current schedule when Anki has something new for them; decks can be added there,
and are deleted on the reader)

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
    from aqt.qt import (QAction, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, Qt,
                        QTimer, QTreeWidget, QTreeWidgetItem, QVBoxLayout, qconnect)
    from aqt.utils import askUser, showInfo, showWarning

    from . import fmt, readerdecks
    from .exporter import ExportError, export_decks, export_needed, restore_interrupted
    from .merger import MergeWriteError, merge_log, pending_count
    from .wifi import DEFAULT_HOST, Device, WifiError, pull, push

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
        return f"on the {_dev()}: Anki > Menu > Connect to computer > Join a Network"

    def _mismatch(found: str, sd_card: bool) -> str:
        """Message when the reader is another model than the Device setting."""
        what = "The SD card was written for" if sd_card else "The reader on Wi-Fi is"
        return (f"{what} an {fmt.device_label(found)}, but Device is set to {_dev()}. Nothing was changed. "
                f"Choose {fmt.device_label(found)} and sync again.")

    def _sd_root(path: str) -> str:
        """The SD card's top folder, also when the user picked its /anki folder."""
        if os.path.basename(os.path.normpath(path)).lower() == fmt.SD_DIR and (
                os.path.exists(os.path.join(path, "export.json")) or os.path.exists(os.path.join(path, "cards.bin"))):
            return os.path.dirname(os.path.normpath(path))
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
                         "Anki > Menu > Connect to computer > Join a Network), before or after this.\n"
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
        may start first), then then(device) on the main thread. Esc cancels."""
        host = _wifi_host()
        cancel = threading.Event()
        watch = QTimer(mw)  # the progress window's Esc is read on the main thread
        qconnect(watch.timeout, lambda: mw.progress.want_cancel() and cancel.set())
        watch.start(200)

        def wait(_col):
            probe = Device(host, timeout=3)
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
            then(Device(host))

        def failed(e: Exception) -> None:
            watch.stop()
            showWarning(f"Could not look for the {_dev()}: {e}")

        QueryOp(parent=mw, op=wait, success=found).failure(failed).without_collection() \
            .with_progress(f"Looking for the {_dev()} on the network...\nTurn it on: {_join()}.\n(Esc cancels)") \
            .run_in_background()

    # Steps done in the running command, shown above the current one ("✓ ...").
    _done: list[str] = []

    def _did(text: str) -> None:
        _done.append(f"✓ {text}")

    def _step(label: str, work, then, failed) -> None:
        """Runs work(progress) off the main thread under a progress window showing
        the steps done, then `label`; then(result) or failed(error) runs on the main
        thread. progress(text) adds text under `label`."""
        head = "\n".join(_done + [label])

        def progress(text: str) -> None:
            mw.taskman.run_on_main(lambda: mw.progress.update(label=f"{head}\n{text}" if text else head))

        def run(_col):
            # The previous step's window can still be open (aqt closes a window shown
            # under 0.5 s later, and ignores the start() made meanwhile): set the text.
            progress("")
            return work(progress)

        QueryOp(parent=mw, op=run, success=then).failure(failed).with_progress(head).run_in_background()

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
        msg = f"{rep.cards} cards, {rep.image_bytes // 1024} KB of images."
        if rep.skipped_filtered:
            msg += f"\n{rep.skipped_filtered} cards in filtered decks were left out."
        msg += f"\nCard font: {rep.font_family}"
        if rep.font_borrowed:
            msg += f" ({rep.font_borrowed} characters it lacks were drawn with other installed fonts)"
        if rep.images_missing:
            msg += f"\n{rep.images_missing} images were missing from the media folder."
        return msg

    def _export_error(e: Exception) -> str:
        if isinstance(e, ExportError):
            return str(e)
        if isinstance(e, OSError):  # SD card full, removed, read-only, locked...
            return (f"Writing the decks stopped: {e}\n\nThe SD card keeps its previous decks (or they are "
                    "restored at the next sync). Check that the card is inserted and has free space, then sync again.")
        return f"Writing the decks failed ({type(e).__name__}): {e}\n\nThe SD card keeps its previous decks."

    def _pull_step(dev: Device, root: str, done) -> None:
        def failed(e: Exception) -> None:
            showWarning(f"Could not read from the {_dev()}: {e}")

        def pulled(_r) -> None:
            _did(f"Got the {_dev()}'s reviews")
            done()

        _step(f"Getting the {_dev()}'s reviews...", lambda progress: pull(dev, root, progress=progress), pulled, failed)

    def on_sync() -> None:
        _done.clear()
        # "{dev}" is filled in by the box with the device chosen there.
        target = _pick_target("Sync", "Adds the reviews done on the {dev} to Anki (after a backup), then, when Anki "
                              "has something new for them, puts the decks on the {dev} out again with their current "
                              "schedule. You can add decks; decks "
                              "already on the {dev} are always synced (delete one on the {dev} to take it off).")
        if not target:
            return
        if target == "wifi":
            root = _wifi_root()
            _connect(lambda dev: _pull_step(dev, root, lambda: _sync(dev, root)))
            return
        on_card = _card_device(target)
        if on_card and on_card != _device():
            showWarning(_mismatch(on_card, sd_card=True))
            return
        if not os.path.exists(os.path.join(target, fmt.SD_DIR)) and not askUser(
                f"There is no {_dev()} export in\n{target}\n\nWrite a new one there? This adds the folders "
                f"{fmt.SD_DIR}/ and .fonts/ and the file {fmt.LAUNCHER}. Choose the top folder of the SD card."):
            return
        _sync(None, target)

    def _card_device(root: str) -> str | None:
        """The device an SD card's export was written for (None: no export, or unreadable)."""
        try:
            with open(os.path.join(root, fmt.SD_DIR, "export.json"), encoding="utf-8") as f:
                d = json.load(f).get("device")
        except (OSError, ValueError, AttributeError):
            return None
        return d if d in fmt.DEVICES else None

    def _sync(dev: Device | None, root: str) -> None:
        """Main thread: which decks are on the reader, the window, then merge, write, send."""
        try:
            restore_interrupted(root)
            rd = readerdecks.read(mw.col, root, _chosen_before())
            n = pending_count(mw.col, root) if rd.other_collection else 0
        except Exception as e:  # noqa: BLE001 — unreadable files, a newer reader's log: say so, change nothing
            showWarning(f"Sync stopped before changing anything: {e}")
            return
        discard = False
        if rd.other_collection:
            if not askUser(f"The {_dev()} holds decks of another Anki collection (another profile, or another "
                           f"computer's collection). Syncing here takes them off the {_dev()}"
                           + (f"; its {n} reviews not yet in that collection are kept on the SD card as "
                              "reviews.discarded-*.log but do not reach Anki" if n else "")
                           + ".\n\nSync with this collection anyway?", defaultno=True):
                return
            rd, discard = readerdecks.ReaderDecks(), True
        chosen = _pick_decks(readerdecks.included(mw.col, rd.roots, rd.excluded))
        if chosen is None:
            return
        for did in chosen:
            readerdecks.add(mw.col, rd, did)
        if discard:
            _write(dev, root, rd, None, [], discard=True)
        else:
            _merge(dev, root, rd)

    def _merge(dev: Device | None, root: str, rd) -> None:
        def backup() -> None:
            mw.col.create_backup(backup_folder=mw.pm.backupFolder(), force=True, wait_for_completion=True)

        def failed(e: Exception) -> None:
            mw.reset()
            if isinstance(e, MergeWriteError):
                showWarning(f"Merge stopped while writing to the collection: {e}\n\nIt may be partly changed. A "
                            "backup was made just before: restore it with File > Switch Profile > Open Backup before "
                            "syncing again. The reviews stay on the reader.")
            else:  # nothing was written before this point
                showWarning(f"Merge failed. The collection was not changed and the reviews stay on the reader.\n\n{e}")

        def merge_and_check(_progress):
            rep = merge_log(mw.col, root, _state_dir(), before_write=backup)
            try:  # off the main thread too: it hashes the cards' images
                why = export_needed(mw.col, root, _state_dir(), rd.roots, rd.excluded, device=_device())
            except Exception as e:  # noqa: BLE001 — cannot tell: make the export again
                why = [f"could not compare with the reader's export ({e})"]
            return rep, why

        def merged(result) -> None:
            rep, why = result
            mw.reset()
            _did(f"Added {rep.reviews} reviews to Anki" if rep.reviews else "No new reviews to add")
            if why:
                _write(dev, root, rd, rep, why)
            else:  # Anki has nothing new for the reader's decks: they stay, the merged log goes back
                _send(dev, root, rd, rep, None, [])

        _step(f"Adding the {_dev()}'s reviews to Anki...", merge_and_check, merged, failed)

    def _send(dev: Device | None, root: str, rd, rep, exp, why: list[str]) -> None:
        """Wi-Fi: sends what changed in the staging folder (a new export, or only the
        merged log), then the summary. On an SD card everything is written already."""
        if dev is None:
            _done_summary(rep, exp, None, rd, why)
            return

        def sent(n: int) -> None:
            _did(f"Sent {n} changed files to the {_dev()}")
            _done_summary(rep, exp, n, rd, why)

        def push_failed(e: Exception) -> None:
            if rep is None:
                showWarning(f"Sending stopped: {e}\n\nSync again to finish sending.")
                return
            rep.notes.append(f"The reviews are in Anki, but the {_dev()} was not updated ({e}). Sync again "
                             "over Wi-Fi: reviews already added are not counted twice.")
            _done_summary(rep, None, None, rd, None)

        _step(f"Sending to the {_dev()}...", lambda progress: push(dev, root, progress=progress), sent, push_failed)

    def _write(dev: Device | None, root: str, rd, rep, why: list[str], discard: bool = False) -> None:
        """The reader's decks with their current schedule into the staging folder or
        on the SD card, then (Wi-Fi) sent. The merged log goes back too. `why`: the
        reasons the decks are made again (shown in the summary)."""
        def write_failed(e: Exception) -> None:
            if rep is None:
                showWarning(_export_error(e))
                return
            reason = str(e) if isinstance(e, ExportError) else f"{type(e).__name__}: {e}"
            rep.notes.append(f"The reviews are in Anki, but the decks on the {_dev()} were not updated ({reason}). "
                             "Sync again to update them.")
            _done_summary(rep, None, None, rd, None)

        def written(exp) -> None:
            _did(f"Converted {exp.cards} cards for the {_dev()}")
            _send(dev, root, rd, rep, exp, why)

        _step(f"Converting the cards for the {_dev()} (text, images, font)...",
              lambda progress: export_decks(mw.col, rd.roots, root, _state_dir(), excluded=rd.excluded,
                                            discard_pending=discard, progress=progress, device=_device()),
              written, write_failed)

    def _done_summary(rep, exp, sent: int | None, rd, why: list[str] | None) -> None:
        """`why`: the reasons the decks were made again; [] with no export = kept as
        they were; None when the sync stopped before the reader was updated."""
        lines = []
        if rep is not None and (rep.reviews or rep.notes_deleted or rep.flags):
            lines.append(f"Added {rep.reviews} reviews from the {_dev()} (a backup was made first).")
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
            sent_text = " (sent: only the merged review log)" if sent else ""
            lines.append(f"On the {_dev()}: {', '.join(names) if names else 'no decks'} — unchanged, nothing new in "
                         f"Anki for them{sent_text}.")
        if exp is not None:
            names = exp.deck_names
            where = f"sent to the {_dev()} ({sent} changed files)" if sent is not None else "written to the SD card"
            lines.append(f"On the {_dev()}: {', '.join(names) if names else 'no decks'} — {where}.")
            if why:
                lines.append("Made again because: " + "; ".join(why) + ".")
            lines.append(_export_summary(exp))
        notes = [n for n in (rep.notes if rep is not None else []) if not n.startswith("No reviews.log")]
        showInfo("\n".join(lines) + "".join("\n\n" + n for n in notes))

    act = QAction(f"{fmt.MENU_NAME}: Sync with the reader...", mw)
    act.triggered.connect(on_sync)
    mw.form.menuTools.addAction(act)
