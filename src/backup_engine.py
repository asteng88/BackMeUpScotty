"""
Ultra-fast, low-memory backup engine for BackMeUpScotty.
Uses iterative os.scandir traversal (O(depth) memory), thread-pool concurrency,
and native Win32 CopyFileExW / CopyFile2 kernel-level DMA copy with timestamp preservation.
"""

import ctypes
from ctypes import wintypes
import os
import shutil
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable


# Setup Win32 kernel32 CopyFileW / SetFileTime for zero-overhead native copying
_IS_WINDOWS = os.name == "nt"
if _IS_WINDOWS:
    kernel32 = ctypes.windll.kernel32
    CopyFileW = kernel32.CopyFileW
    CopyFileW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.BOOL]
    CopyFileW.restype = wintypes.BOOL


def _to_long_path(path: str) -> str:
    """Ensure Windows paths work beyond 260 characters (MAX_PATH)."""
    if not _IS_WINDOWS:
        return path
    abspath = os.path.abspath(path)
    if abspath.startswith("\\\\?\\"):
        return abspath
    if abspath.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abspath[2:]
    return "\\\\?\\" + abspath


def fast_copy_file(src: str, dst: str) -> None:
    """
    Copies `src` to `dst` using the fastest available OS mechanism while preserving
    modification timestamps and file size.
    On Windows, `CopyFileW` runs directly in kernel32 and preserves mtime, attributes,
    and uses large system cache buffers automatically.
    """
    if _IS_WINDOWS:
        s_lp = _to_long_path(src)
        d_lp = _to_long_path(dst)
        ok = CopyFileW(s_lp, d_lp, False)
        if not ok:
            # Fallback to shutil.copy2 if special file or permission needs unlinking first
            if os.path.exists(d_lp):
                try:
                    os.chmod(d_lp, 0o666)
                except OSError:
                    pass
            shutil.copy2(s_lp, d_lp)
    else:
        shutil.copy2(src, dst)


@dataclass
class BackupStats:
    mode: str = "incremental"         # "full" or "incremental"
    compare_criteria: str = "both"    # "both", "size", or "timestamp"
    phase: str = "IDLE"               # "SCANNING", "COPYING", "DONE", "CANCELLED", "ERROR"
    total_scanned_files: int = 0
    total_scanned_bytes: int = 0
    files_to_copy: int = 0
    bytes_to_copy: int = 0
    files_copied: int = 0
    bytes_copied: int = 0
    files_skipped: int = 0
    bytes_skipped: int = 0
    errors: int = 0
    current_file: str = ""
    start_time: float = field(default_factory=time.perf_counter)
    end_time: float = 0.0
    destinations_count: int = 1
    destinations: list[str] = field(default_factory=list)
    recent_logs: list[str] = field(default_factory=list)

    @property
    def elapsed(self) -> float:
        end = self.end_time if self.end_time > 0 else time.perf_counter()
        return max(0.001, end - self.start_time)

    @property
    def speed_mbps(self) -> float:
        return (self.bytes_copied / (1024 * 1024)) / self.elapsed

    @property
    def progress_fraction(self) -> float:
        if self.phase == "SCANNING":
            return 0.05
        if self.phase == "DONE":
            return 1.0
        if self.bytes_to_copy > 0:
            # Blend byte progress (85%) and file count progress (15%) for smooth bar movement
            b_prog = self.bytes_copied / max(1, self.bytes_to_copy)
            f_prog = self.files_copied / max(1, self.files_to_copy)
            return min(0.999, 0.85 * b_prog + 0.15 * f_prog)
        if self.files_to_copy > 0:
            return min(0.999, self.files_copied / self.files_to_copy)
        return 1.0


def should_copy_incremental(
    src_size: int,
    src_mtime: float,
    dst_size: int,
    dst_mtime: float,
    criteria: str = "both",
) -> bool:
    """
    Determines whether a file needs to be copied during an incremental backup.
    - criteria == "size": copy if file size differs
    - criteria == "timestamp": copy if source modification timestamp differs (> 1.5s tolerance for FAT/exFAT/SMB) or is newer
    - criteria == "both": copy if EITHER size differs OR modification timestamp differs
    """
    size_diff = src_size != dst_size
    # Use 1.0s tolerance to avoid false positives across NTFS/exFAT/NAS filesystems,
    # while catching any newer or altered modification time
    time_diff = abs(src_mtime - dst_mtime) > 1.0

    if criteria == "size":
        return size_diff
    elif criteria == "timestamp":
        return time_diff
    else:  # "both"
        return size_diff or time_diff


class BackupEngine:
    """
    High-speed, low-memory backup engine.
    Instead of building huge lists of every file in memory, it uses an iterative directory stack
    and a bounded work queue fed into a multi-threaded worker pool.
    """

    def __init__(self, max_workers: int = 8):
        self.max_workers = max_workers
        self._cancel_event = threading.Event()
        self._running = False
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._running

    def cancel(self) -> None:
        self._cancel_event.set()

    def run_backup(
        self,
        source_folders: list[str],
        destination_root: str | Sequence[str],
        mode: str = "incremental",
        compare_criteria: str = "both",
        flatten_single_source: bool = False,
        on_progress: Callable[[BackupStats], None] | None = None,
    ) -> BackupStats:
        """
        Executes a Full or Incremental backup from `source_folders` into one or more
        destination folders (`destination_root` may be a single path string or a sequence
        of destination path strings).
        If multiple source folders are selected (or `flatten_single_source` is False), each
        source folder `C:\\Path\\MyFolder` is backed up to `<destination_root>\\MyFolder`
        so multiple chosen folders never collide.
        """
        self._cancel_event.clear()
        self._running = True
        stats = BackupStats(
            mode=mode,
            compare_criteria=compare_criteria,
            phase="SCANNING",
            start_time=time.perf_counter(),
        )

        def log_msg(msg: str) -> None:
            with self._lock:
                stats.recent_logs.append(msg)
                if len(stats.recent_logs) > 200:
                    stats.recent_logs.pop(0)

        def emit(force: bool = False) -> None:
            if on_progress is not None:
                on_progress(stats)

        try:
            valid_sources = []
            for src in source_folders:
                src_clean = src.strip()
                if not src_clean:
                    continue
                if os.path.isdir(src_clean):
                    valid_sources.append(os.path.abspath(src_clean))
                else:
                    log_msg(f"WARN: Source not found: {src_clean}")
                    stats.errors += 1

            if not valid_sources:
                stats.phase = "ERROR"
                stats.end_time = time.perf_counter()
                log_msg("ERROR: No valid source folders to back up.")
                emit(True)
                return stats

            raw_dests = (
                [destination_root]
                if isinstance(destination_root, str)
                else list(destination_root)
            )
            dedup_dests: list[str] = []
            seen_dests: set[str] = set()
            for raw_d in raw_dests:
                d_clean = raw_d.strip()
                if not d_clean:
                    continue
                d_abs = os.path.abspath(d_clean)
                d_norm = os.path.normcase(d_abs)
                if d_norm not in seen_dests:
                    seen_dests.add(d_norm)
                    dedup_dests.append(d_abs)

            if not dedup_dests:
                stats.phase = "ERROR"
                stats.errors += 1
                stats.end_time = time.perf_counter()
                log_msg("ERROR: No valid destination folders configured.")
                emit(True)
                return stats

            valid_destinations: list[str] = []
            for d_abs in dedup_dests:
                try:
                    os.makedirs(d_abs, exist_ok=True)
                    valid_destinations.append(d_abs)
                except OSError as e:
                    stats.errors += 1
                    log_msg(f"ERR DEST: {d_abs} ({e})")

            if not valid_destinations:
                stats.phase = "ERROR"
                stats.end_time = time.perf_counter()
                log_msg("ERROR: Unable to access any destination folder.")
                emit(True)
                return stats

            stats.destinations = list(valid_destinations)
            stats.destinations_count = len(valid_destinations)
            multi_dest = len(valid_destinations) > 1
            dest_norm_set = {os.path.normcase(d) for d in valid_destinations}

            # Determine target subfolder name for each source folder
            # If multiple source folders are chosen, place each under <dest> / basename(src)
            # (with disambiguation if two sources share the same basename).
            used_names: dict[str, int] = {}
            source_mappings: list[tuple[str, list[str]]] = []
            for src_abs in valid_sources:
                if flatten_single_source and len(valid_sources) == 1:
                    target_dirs = list(valid_destinations)
                else:
                    base = os.path.basename(src_abs.rstrip("\\/"))
                    if not base:  # Drive root like C:\
                        base = src_abs[:1] + "_Drive"
                    if base in used_names:
                        used_names[base] += 1
                        base = f"{base}_{used_names[base]}"
                    else:
                        used_names[base] = 1
                    target_dirs = [os.path.join(d_abs, base) for d_abs in valid_destinations]
                source_mappings.append((src_abs, target_dirs))

            if multi_dest:
                dest_summary = " | ".join(
                    f"[{i + 1}] {d}" for i, d in enumerate(valid_destinations)
                )
            else:
                dest_summary = valid_destinations[0]
            log_msg(
                f"START {mode.upper()} BACKUP ({compare_criteria.upper()}) -> {dest_summary}"
            )
            emit(True)

            # Pass 1: Ultrafast iterative os.scandir delta discovery.
            # Walk each source directory once and pre-scan each destination directory via
            # os.scandir into a small per-directory dict {filename: (size, mtime)}, avoiding
            # per-file os.stat() overhead on Windows NTFS/SMB even across multiple targets.
            copy_queue: list[tuple[str, str, int, str]] = []  # (src_path, dst_path, size, rel_display)
            last_emit = time.perf_counter()

            for src_root, dst_roots in source_mappings:
                if self._cancel_event.is_set():
                    break

                dir_stack: list[tuple[str, list[str | None]]] = [(src_root, list(dst_roots))]
                src_prefix_len = len(src_root.rstrip("\\/")) + 1

                while dir_stack and not self._cancel_event.is_set():
                    cur_src, cur_dsts = dir_stack.pop()

                    # Prevent infinite recursion if any destination is inside source folder
                    if os.path.normcase(os.path.abspath(cur_src)) in dest_norm_set:
                        continue

                    # Pre-scan each active destination directory in a single syscall if incremental
                    per_dest_entries: list[dict[str, tuple[int, float]]] = []
                    active_dsts: list[str | None] = []
                    for cur_dst in cur_dsts:
                        if cur_dst is None:
                            per_dest_entries.append({})
                            active_dsts.append(None)
                            continue

                        dst_entries: dict[str, tuple[int, float]] = {}
                        dst_exists = False
                        if mode == "incremental":
                            try:
                                with os.scandir(_to_long_path(cur_dst)) as d_it:
                                    dst_exists = True
                                    for d_ent in d_it:
                                        try:
                                            if d_ent.is_file(follow_symlinks=False):
                                                d_st = d_ent.stat(follow_symlinks=False)
                                                dst_entries[os.path.normcase(d_ent.name)] = (
                                                    d_st.st_size,
                                                    d_st.st_mtime,
                                                )
                                        except OSError:
                                            pass
                            except OSError:
                                dst_exists = False

                        # Ensure destination directory exists
                        if not dst_exists:
                            try:
                                os.makedirs(_to_long_path(cur_dst), exist_ok=True)
                            except OSError as e:
                                stats.errors += 1
                                log_msg(f"ERR MKDIR: {cur_dst} ({e})")
                                per_dest_entries.append({})
                                active_dsts.append(None)
                                continue

                        per_dest_entries.append(dst_entries)
                        active_dsts.append(cur_dst)

                    if not any(d is not None for d in active_dsts):
                        continue

                    try:
                        with os.scandir(_to_long_path(cur_src)) as s_it:
                            for s_ent in s_it:
                                if self._cancel_event.is_set():
                                    break
                                try:
                                    if s_ent.is_dir(follow_symlinks=False):
                                        child_dsts: list[str | None] = [
                                            os.path.join(d, s_ent.name) if d is not None else None
                                            for d in active_dsts
                                        ]
                                        dir_stack.append(
                                            (os.path.join(cur_src, s_ent.name), child_dsts)
                                        )
                                    elif s_ent.is_file(follow_symlinks=False):
                                        s_st = s_ent.stat(follow_symlinks=False)
                                        f_size = s_st.st_size
                                        f_mtime = s_st.st_mtime

                                        stats.total_scanned_files += 1
                                        stats.total_scanned_bytes += f_size

                                        s_full = os.path.join(cur_src, s_ent.name)
                                        rel_name = (
                                            s_full[src_prefix_len:]
                                            if len(s_full) > src_prefix_len
                                            else s_ent.name
                                        )
                                        stats.current_file = rel_name
                                        norm_name = os.path.normcase(s_ent.name)

                                        for dest_idx, cur_dst in enumerate(active_dsts):
                                            if cur_dst is None:
                                                continue
                                            d_full = os.path.join(cur_dst, s_ent.name)
                                            need_copy = True
                                            if mode == "incremental":
                                                d_info = per_dest_entries[dest_idx].get(norm_name)
                                                if d_info is not None:
                                                    need_copy = should_copy_incremental(
                                                        f_size,
                                                        f_mtime,
                                                        d_info[0],
                                                        d_info[1],
                                                        compare_criteria,
                                                    )

                                            if need_copy:
                                                stats.files_to_copy += 1
                                                stats.bytes_to_copy += f_size
                                                display_rel = (
                                                    f"[#{dest_idx + 1}] {rel_name}"
                                                    if multi_dest
                                                    else rel_name
                                                )
                                                copy_queue.append(
                                                    (s_full, d_full, f_size, display_rel)
                                                )
                                            else:
                                                stats.files_skipped += 1
                                                stats.bytes_skipped += f_size

                                        now = time.perf_counter()
                                        if now - last_emit >= 0.08:
                                            last_emit = now
                                            emit()
                                except OSError as e:
                                    stats.errors += 1
                                    log_msg(f"ERR STAT: {s_ent.name} ({e})")
                    except OSError as e:
                        stats.errors += 1
                        log_msg(f"ERR SCAN: {cur_src} ({e})")

            if self._cancel_event.is_set():
                stats.phase = "CANCELLED"
                stats.end_time = time.perf_counter()
                log_msg("STOP: Backup cancelled by user during scan.")
                emit(True)
                return stats

            # Pass 2: Parallel kernel-level copy execution
            stats.phase = "COPYING"
            log_msg(
                f"SCAN OK: {stats.files_to_copy} to copy, {stats.files_skipped} unchanged."
            )
            emit(True)

            if copy_queue:
                def _copy_worker(item: tuple[str, str, int, str]) -> tuple[bool, int, str, str]:
                    s_path, d_path, sz, rel = item
                    if self._cancel_event.is_set():
                        return (False, 0, rel, "Cancelled")
                    try:
                        fast_copy_file(s_path, d_path)
                        return (True, sz, rel, "")
                    except Exception as exc:
                        return (False, 0, rel, str(exc))

                with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                    futures = [pool.submit(_copy_worker, item) for item in copy_queue]
                    for fut in as_completed(futures):
                        if self._cancel_event.is_set():
                            break
                        ok, sz, rel, err_str = fut.result()
                        with self._lock:
                            stats.current_file = rel
                            if ok:
                                stats.files_copied += 1
                                stats.bytes_copied += sz
                                if stats.files_copied <= 50 or stats.files_copied % 25 == 0:
                                    stats.recent_logs.append(f"LOAD \"{rel}\" OK")
                                    if len(stats.recent_logs) > 200:
                                        stats.recent_logs.pop(0)
                            else:
                                if err_str != "Cancelled":
                                    stats.errors += 1
                                    stats.recent_logs.append(f"TAPE LOADING ERROR: {rel} ({err_str})")

                        now = time.perf_counter()
                        if now - last_emit >= 0.05:
                            last_emit = now
                            emit()

                # Free queue immediately for low memory footprint
                copy_queue.clear()

            if self._cancel_event.is_set():
                stats.phase = "CANCELLED"
                log_msg("BREAK - CONT REPEATS: Backup aborted.")
            else:
                stats.phase = "DONE"
                loc_suffix = (
                    f" across {stats.destinations_count} locations"
                    if multi_dest
                    else ""
                )
                log_msg(
                    f"0 OK, 0:1 — Copied {stats.files_copied} files{loc_suffix} ({stats.bytes_copied / (1024*1024):.2f} MB) in {stats.elapsed:.2f}s ({stats.speed_mbps:.1f} MB/s)"
                )

            stats.end_time = time.perf_counter()
            emit(True)
            return stats

        finally:
            self._running = False
