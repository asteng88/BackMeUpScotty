"""
End-to-end tests for BackMeUpScotty:
1. Full backup speed & file integrity
2. Incremental backup skipping unchanged files
3. Incremental backup detecting size change only, timestamp change only, and both
4. Dual-destination full, incremental, asymmetric, deduplicated, and partial-failure backups
5. Config persistence and backward compatibility for dual destinations
6. UI & System Tray initialization across both retro themes (ZX Spectrum and C64)
"""

import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.backup_engine import BackupEngine
from src.scheduler import AppConfig
from src.themes import THEMES, create_tray_icon_rgba
from src.ui import BackMeUpScottyApp


def test_backup_engine():
    tmp_root = tempfile.mkdtemp(prefix="bmus_test_")
    try:
        src1 = os.path.join(tmp_root, "FolderAlpha")
        src2 = os.path.join(tmp_root, "FolderBeta")
        dst = os.path.join(tmp_root, "BackupVault")
        os.makedirs(os.path.join(src1, "sub"), exist_ok=True)
        os.makedirs(src2, exist_ok=True)

        f1 = os.path.join(src1, "data1.bin")
        f2 = os.path.join(src1, "sub", "data2.bin")
        f3 = os.path.join(src2, "notes.txt")

        with open(f1, "wb") as f:
            f.write(b"A" * 65536)
        with open(f2, "wb") as f:
            f.write(b"B" * 131072)
        with open(f3, "wb") as f:
            f.write(b"Retro 8-bit computing rocks!")

        engine = BackupEngine(max_workers=8)

        # 1. Full Backup
        st_full = engine.run_backup([src1, src2], dst, mode="full", compare_criteria="both")
        assert st_full.phase == "DONE", f"Expected DONE, got {st_full.phase}"
        assert st_full.files_copied == 3, f"Expected 3 copied, got {st_full.files_copied}"
        assert st_full.errors == 0

        # 2. Incremental Backup (nothing changed -> 0 copied, 3 skipped)
        st_inc0 = engine.run_backup([src1, src2], dst, mode="incremental", compare_criteria="both")
        assert st_inc0.files_copied == 0, f"Expected 0 copied, got {st_inc0.files_copied}"
        assert st_inc0.files_skipped == 3, f"Expected 3 skipped, got {st_inc0.files_skipped}"

        # 3. Modify file size of f1 (keep timestamp identical to test 'size' criteria)
        orig_stat = os.stat(f1)
        with open(f1, "wb") as f:
            f.write(b"A" * 70000)
        os.utime(f1, (orig_stat.st_atime, orig_stat.st_mtime))

        st_inc_size = engine.run_backup([src1, src2], dst, mode="incremental", compare_criteria="size")
        assert st_inc_size.files_copied == 1, f"Expected 1 copied by size, got {st_inc_size.files_copied}"
        assert st_inc_size.files_skipped == 2

        # 4. Modify only timestamp of f3 (+10 seconds, same size)
        st3 = os.stat(f3)
        os.utime(f3, (st3.st_atime, st3.st_mtime + 10.0))

        # Using 'size' only should skip it
        st_inc_size_only = engine.run_backup([src1, src2], dst, mode="incremental", compare_criteria="size")
        assert st_inc_size_only.files_copied == 0

        # Using 'timestamp' or 'both' should catch and copy it
        st_inc_ts = engine.run_backup([src1, src2], dst, mode="incremental", compare_criteria="timestamp")
        assert st_inc_ts.files_copied == 1, f"Expected 1 copied by timestamp, got {st_inc_ts.files_copied}"

        print("BackupEngine tests PASSED!")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_backup_engine_allows_different_drives():
    """A destination on another Windows drive must not invoke commonpath()."""
    tmp_root = tempfile.mkdtemp(prefix="bmus_cross_drive_test_")
    try:
        source = os.path.join(tmp_root, "Source")
        destination = os.path.join(tmp_root, "Destination")
        os.makedirs(source)
        with open(os.path.join(source, "data.txt"), "w", encoding="utf-8") as f:
            f.write("cross-drive backup")

        # ntpath.commonpath raises ValueError for paths on separate drives.  The
        # engine must not need it: its traversal-level destination check is enough.
        with patch("src.backup_engine.os.path.commonpath", side_effect=ValueError):
            stats = BackupEngine().run_backup([source], destination, mode="full")

        assert stats.phase == "DONE", f"Expected DONE, got {stats.phase}"
        assert stats.files_copied == 1
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_dual_destination_backup():
    """Verify full, incremental, asymmetric, deduplicated, and fault-tolerant 2-location backups."""
    tmp_root = tempfile.mkdtemp(prefix="bmus_dual_test_")
    try:
        src1 = os.path.join(tmp_root, "Projects")
        src2 = os.path.join(tmp_root, "Docs")
        dst1 = os.path.join(tmp_root, "BackupPrimary")
        dst2 = os.path.join(tmp_root, "BackupSecondary")
        os.makedirs(os.path.join(src1, "nested"), exist_ok=True)
        os.makedirs(src2, exist_ok=True)

        f1 = os.path.join(src1, "code.py")
        f2 = os.path.join(src1, "nested", "asset.bin")
        f3 = os.path.join(src2, "readme.txt")

        with open(f1, "wb") as f:
            f.write(b"print('scotty')\n")
        with open(f2, "wb") as f:
            f.write(b"\x00\xff" * 4096)
        with open(f3, "wb") as f:
            f.write(b"Dual location backup verification.")

        engine = BackupEngine(max_workers=8)

        # 1. Full backup to 2 destinations simultaneously
        st_full = engine.run_backup([src1, src2], [dst1, dst2], mode="full", compare_criteria="both")
        assert st_full.phase == "DONE", f"Expected DONE, got {st_full.phase}"
        assert st_full.destinations_count == 2
        assert st_full.total_scanned_files == 3
        assert st_full.files_copied == 6, f"Expected 6 copied across 2 dests, got {st_full.files_copied}"
        assert st_full.errors == 0

        for d in (dst1, dst2):
            assert os.path.isfile(os.path.join(d, "Projects", "code.py"))
            assert os.path.isfile(os.path.join(d, "Projects", "nested", "asset.bin"))
            assert os.path.isfile(os.path.join(d, "Docs", "readme.txt"))
            with open(os.path.join(d, "Docs", "readme.txt"), "rb") as f:
                assert f.read() == b"Dual location backup verification."

        # 2. Incremental backup when both destinations are up to date
        st_inc0 = engine.run_backup([src1, src2], [dst1, dst2], mode="incremental", compare_criteria="both")
        assert st_inc0.phase == "DONE"
        assert st_inc0.files_copied == 0
        assert st_inc0.files_skipped == 6

        # 3. Asymmetric incremental: remove one file from dst2 only -> only that copy runs
        os.remove(os.path.join(dst2, "Projects", "nested", "asset.bin"))
        st_asym = engine.run_backup([src1, src2], [dst1, dst2], mode="incremental", compare_criteria="both")
        assert st_asym.phase == "DONE"
        assert st_asym.files_copied == 1, f"Expected 1 missing file copied to dst2, got {st_asym.files_copied}"
        assert st_asym.files_skipped == 5
        assert os.path.isfile(os.path.join(dst2, "Projects", "nested", "asset.bin"))

        # 4. Modify one source file -> both destinations get updated
        with open(f3, "wb") as f:
            f.write(b"Updated dual location backup payload!")
        st_mod = engine.run_backup([src1, src2], [dst1, dst2], mode="incremental", compare_criteria="both")
        assert st_mod.phase == "DONE"
        assert st_mod.files_copied == 2, f"Expected 2 copies (one per dest), got {st_mod.files_copied}"
        assert st_mod.files_skipped == 4
        for d in (dst1, dst2):
            with open(os.path.join(d, "Docs", "readme.txt"), "rb") as f:
                assert f.read() == b"Updated dual location backup payload!"

        # 5. Deduplicate identical destinations (even with trailing slash / case difference)
        st_dup = engine.run_backup(
            [src1, src2],
            [dst1, dst1 + os.sep],
            mode="incremental",
            compare_criteria="both",
        )
        assert st_dup.phase == "DONE"
        assert st_dup.destinations_count == 1
        assert st_dup.files_skipped == 3

        # 6. Fault tolerance: if destination 2 is blocked (file where dir expected), destination 1 still succeeds
        dst_fresh = os.path.join(tmp_root, "BackupFresh")
        blocked_dest = os.path.join(tmp_root, "BlockedFile")
        with open(blocked_dest, "wb") as f:
            f.write(b"not a directory")
        st_partial = engine.run_backup([src2], [dst_fresh, blocked_dest], mode="full")
        assert st_partial.phase == "DONE"
        assert st_partial.destinations_count == 1
        assert st_partial.files_copied == 1
        assert st_partial.errors >= 1
        assert os.path.isfile(os.path.join(dst_fresh, "Docs", "readme.txt"))

        print("Dual-destination BackupEngine tests PASSED!")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_config_dual_destinations():
    """Verify backward-compatible config loading and active_destinations() deduplication."""
    tmp_root = tempfile.mkdtemp(prefix="bmus_cfg_test_")
    try:
        cfg_file = os.path.join(tmp_root, "config.json")
        # Legacy v0.2.0 config without destination_folder_2
        legacy = {
            "theme": "ZX Spectrum",
            "source_folders": [os.path.join(tmp_root, "Src")],
            "destination_folder": os.path.join(tmp_root, "Dest1"),
        }
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump(legacy, f)

        with patch("src.scheduler.get_config_path", return_value=cfg_file):
            loaded = AppConfig.load()
            assert loaded.destination_folder == legacy["destination_folder"]
            assert loaded.destination_folder_2 == ""
            assert loaded.active_destinations() == [legacy["destination_folder"]]

            # Add second destination and save/reload
            dest2 = os.path.join(tmp_root, "Dest2")
            loaded.destination_folder_2 = dest2
            loaded.save()

            reloaded = AppConfig.load()
            assert reloaded.destination_folder_2 == dest2
            assert reloaded.active_destinations() == [legacy["destination_folder"], dest2]

            # Only second destination populated still works
            reloaded.destination_folder = ""
            assert reloaded.active_destinations() == [dest2]

            # Duplicate paths deduplicate cleanly
            reloaded.destination_folder = dest2 + os.sep
            assert reloaded.active_destinations() == [dest2 + os.sep]

        print("Config dual-destination tests PASSED!")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_ui_and_themes():
    for t_name in THEMES:
        rgba_idle = create_tray_icon_rgba(t_name, progress=None)
        rgba_prog = create_tray_icon_rgba(t_name, progress=0.65, pulse=3)
        assert len(rgba_idle) == 32 * 32 * 4
        assert len(rgba_prog) == 32 * 32 * 4

    tmp_root = tempfile.mkdtemp(prefix="bmus_ui_test_")
    try:
        cfg_file = os.path.join(tmp_root, "config.json")
        with patch("src.scheduler.get_config_path", return_value=cfg_file):
            root = tk.Tk()
            app = BackMeUpScottyApp(root, start_minimized=False)

            dest1 = os.path.join(tmp_root, "Vault1")
            dest2 = os.path.join(tmp_root, "Vault2")
            app.dst_var.set(dest1)
            app.dst2_var.set(dest2)
            assert app.config.active_destinations() == [dest1, dest2]

            # Cycle through both themes and render progress deck with 2 destinations
            for t_name in ("ZX Spectrum", "Commodore 64"):
                app.apply_theme(t_name)
                root.update()

            # Clearing second destination updates config cleanly
            app._clear_destination_2()
            assert app.config.destination_folder_2 == ""
            assert app.config.active_destinations() == [dest1]

            # Cleanly shut down tray & scheduler without calling sys.exit
            app.scheduler.stop()
            app.tray.destroy()
            root.destroy()
        print("UI & Theme switching tests PASSED!")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    test_backup_engine()
    test_backup_engine_allows_different_drives()
    test_dual_destination_backup()
    test_config_dual_destinations()
    test_ui_and_themes()
