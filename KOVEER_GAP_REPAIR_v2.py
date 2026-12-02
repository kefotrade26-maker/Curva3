#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KoveerBridge gap/path repair utility.

Place this file in the project MQL4 folder (beside main_runner.py), then run:
    python KOVEER_GAP_REPAIR.py

The utility creates timestamped backups, applies narrowly-scoped idempotent
patches, compiles every project Python file, and verifies the repaired source.
It never deletes project data, CSV files, HST files, credentials, or folders.
"""
from __future__ import annotations

import ast
import datetime as _dt
import os
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TARGETS = ("main_runner.py", "chart_api.py", "dashboard_server_2.py",
           "bridge_quality.py", "po_client.py")


def say(message: str) -> None:
    print(message, flush=True)


def backup_file(path: Path, backup_root: Path) -> None:
    rel = path.relative_to(ROOT)
    dest = backup_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)


def atomic_write(path: Path, content: str) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def patch_files_dir(source: str, filename: str) -> tuple[str, bool]:
    """Resolve Files beside scripts and detect the parent MT4 terminal root."""
    original = source
    old = 'FILES_DIR = os.path.join(BASE_DIR, "MQL4", "Files")'
    marker = "# Prefer a sibling Files directory when the project scripts live in MQL4 itself."
    here_var = "_HERE" if filename in {"chart_api.py", "bridge_quality.py"} else "_here"
    if marker not in source and old in source:
        new_path = (
            marker + "\n"
            "if os.path.isdir(os.path.join(" + here_var + ', "Files")):\n'
            "    FILES_DIR = os.path.join(" + here_var + ', "Files")\n'
            "else:\n"
            '    FILES_DIR = os.path.join(BASE_DIR, "MQL4", "Files")'
        )
        source = source.replace(old, new_path, 1)

    # The project may be installed directly in <terminal>/MQL4. In that
    # layout, the sibling Files directory identifies the terminal root.
    if filename in {"main_runner.py", "dashboard_server_2.py"}:
        check = 'os.path.basename(_here).upper() == "MQL4" and os.path.isdir(os.path.join(_here, "Files"))'
        if check not in source:
            old_detect = 'or os.path.isdir(os.path.join(_auto_root, "MQL4", "Files"))'
            new_detect = (old_detect + "\n"
                          '    or (os.path.basename(_here).upper() == "MQL4" and os.path.isdir(os.path.join(_here, "Files")))')
            source = source.replace(old_detect, new_detect, 1)
    elif filename in {"chart_api.py", "bridge_quality.py"}:
        check = 'os.path.basename(_HERE).upper() == "MQL4" and os.path.isdir(os.path.join(_HERE, "Files"))'
        if check not in source:
            old_detect = 'if os.path.isdir(os.path.join(_auto_root, "MQL4", "Files")):'
            new_detect = ('if (os.path.isdir(os.path.join(_auto_root, "MQL4", "Files"))\n'
                          '        or (os.path.basename(_HERE).upper() == "MQL4" and os.path.isdir(os.path.join(_HERE, "Files")))):')
            source = source.replace(old_detect, new_detect, 1)
    return source, source != original


def patch_freshness(source: str) -> tuple[str, bool]:
    start = source.find('    def _last_closed_candle_ok(')
    if start < 0:
        # Already patched or unexpected source.
        return source, 'def _last_closed_candle_ok(' in source and 'keeping valid history for recovery' in source
    end = source.find('\n    def _prepare_history_handoff(', start)
    if end < 0:
        raise RuntimeError("Could not find _prepare_history_handoff after freshness method")
    replacement = '''    def _last_closed_candle_ok(self, asset: str, period: int, candles) -> bool:
        """Accept valid historical data even when the feed's newest bar is delayed.

        The former exact-current-minute gate rejected the ENTIRE history batch
        whenever Pocket Option was late, the market was quiet/closed, or the
        machine clock was ahead. Startup still requires at least one closed bar.
        Missing intervals are handled by the gap-recovery path, not by discarding
        every valid historical candle.
        """
        period = max(1, int(period))
        now_bucket = (int(time.time()) // period) * period
        closed = []
        for candle in candles or []:
            try:
                bucket = (int(candle.timestamp.timestamp()) // period) * period
            except (AttributeError, TypeError, ValueError, OverflowError):
                continue
            if bucket < now_bucket:
                closed.append(bucket)
        if not closed:
            self._log(f"History FAILED {asset}: no valid closed candles")
            return False
        latest = max(closed)
        lag = max(0, (now_bucket - period - latest) // period)
        if lag:
            self._log(
                f"History accepted {asset}: latest closed candle is {lag} period(s) behind; "
                "keeping valid history for recovery."
            )
        return True
'''
    return source[:start] + replacement + source[end:], True


def add_chart_persistence(source: str) -> tuple[str, bool]:
    if 'def _persist_recovered_candles(' in source and 'HST persistence' in source and 'saved to CSV + HST' in source:
        return source, False
    marker = '\ndef _recover_gaps(\n'
    if marker not in source:
        raise RuntimeError("Could not locate _recover_gaps() in chart_api.py")

    helper = '''
def _persist_recovered_candles(asset: str, recovered: dict[int, dict]) -> tuple[int, bool]:
    # HST persistence: merge recovered rows into canonical CSV, then rebuild MT4 HST.
    if not recovered:
        return 0, False
    try:
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from main_runner import _get_offset_seconds, _hst_path, _write_hst
    except Exception as exc:
        print("[GAP SAVE] {}: cannot load HST writer: {!r}".format(asset, exc), flush=True)
        return 0, False
    if not _valid_asset_name(asset):
        print("[GAP SAVE] Invalid asset name; persistence refused.", flush=True)
        return 0, False

    path = os.path.join(FILES_DIR, "{}_M1.csv".format(asset))
    current = _load_csv(path)
    added = 0
    for timestamp, candle in recovered.items():
        try:
            ts = int(timestamp)
            if ts not in current:
                current[ts] = {
                    "time": ts, "open": float(candle["open"]),
                    "high": float(candle["high"]), "low": float(candle["low"]),
                    "close": float(candle["close"]),
                    "volume": float(candle.get("volume", 0) or 0),
                }
                added += 1
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    temp_path = path + ".gap-repair.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(temp_path, "w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Time", "Open", "High", "Low", "Close", "Volume"])
            for timestamp in sorted(current):
                c = current[timestamp]
                writer.writerow([int(timestamp), c["open"], c["high"], c["low"], c["close"], c.get("volume", 0)])
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        print("[GAP SAVE] {}: CSV persistence failed: {}".format(asset, exc), flush=True)
        return 0, False

    try:
        hst_path = _hst_path(asset)
        if not hst_path:
            print("[GAP SAVE] {}: HST path unavailable; configure MT4 history folder.".format(asset), flush=True)
            return added, False
        offset = int(_get_offset_seconds())
        ordered = []
        for timestamp in sorted(current):
            c = current[timestamp]
            utc_dt = datetime.fromtimestamp(int(timestamp) - offset, tz=timezone.utc)
            ordered.append(SimpleNamespace(
                timestamp=utc_dt, open=float(c["open"]), high=float(c["high"]),
                low=float(c["low"]), close=float(c["close"]),
                volume=float(c.get("volume", 0) or 0),
            ))
        if not _write_hst(asset, ordered, _get_asset_digits(asset)) or not os.path.isfile(hst_path):
            print("[GAP SAVE] {}: HST writer failed or output file missing.".format(asset), flush=True)
            return added, False
        # MT4 v400 layout: 148-byte header + 44 bytes per bar.
        expected_size = 148 + len(ordered) * 44
        actual_size = os.path.getsize(hst_path)
        if actual_size != expected_size:
            print("[GAP SAVE] {}: HST size check failed ({} != {}).".format(asset, actual_size, expected_size), flush=True)
            return added, False
        print("[GAP SAVE] {}: CSV rows={} | HST bars={} | bytes={} — verified.".format(asset, len(current), len(ordered), actual_size), flush=True)
        return added, True
    except Exception as exc:
        print("[GAP SAVE] {}: HST persistence/verification failed: {!r}".format(asset, exc), flush=True)
        return added, False

'''
    existing_helper = source.find('\ndef _persist_recovered_candles(')
    if existing_helper >= 0:
        helper_end = source.find(marker, existing_helper)
        if helper_end < 0:
            raise RuntimeError("Could not locate end of existing persistence helper")
        source = source[:existing_helper] + helper + source[helper_end:]
    else:
        source = source.replace(marker, helper + marker, 1)
    old = '''    if added:
        print(
            "[SMART FIX] {}: {} candle(s) restored in memory."
            .format(asset, added),
            flush=True,
        )'''
    new_block = '''    if added:
        persisted, hst_ok = _persist_recovered_candles(
            asset, {ts: candles[ts] for ts in real_data if ts in candles}
        )
        if persisted == added and hst_ok:
            print("[SMART FIX] {}: {} real candle(s) saved to CSV + HST.".format(asset, added), flush=True)
        else:
            print("[GAP SAVE] {}: recovered {}; CSV-added {}; HST verified={}.".format(asset, added, persisted, hst_ok), flush=True)'''
    if old in source:
        source = source.replace(old, new_block, 1)
    else:
        old_csv = '''    if added:
        persisted = _persist_recovered_candles(asset, {
            ts: candles[ts] for ts in real_data if ts in candles
        })
        print(
            "[SMART FIX] {}: {} real candle(s) restored; {} saved to CSV."
            .format(asset, added, persisted),
            flush=True,
        )'''
        if old_csv in source:
            source = source.replace(old_csv, new_block, 1)
        elif "saved to CSV + HST" not in source:
            raise RuntimeError("Could not locate recovery success log block in chart_api.py")
    source = source.replace(
        'Recovered candles are merged in memory only.\nCanonical CSV and HST files are never rewritten by chart recovery.',
        'Recovered real candles are persisted to canonical CSV and MT4 HST files.'
    )
    return source, True


def patch_main_runner_disk_merge(source: str) -> tuple[str, bool]:
    if 'def _merge_existing_history(' in source and source.count('_merge_existing_history(asset, ordered)') >= 2:
        return source, False
    marker = '\ndef _write_csv(asset: str, ordered: list) -> bool:\n'
    if marker not in source:
        raise RuntimeError("Could not locate _write_csv() in main_runner.py")
    helper = '''
def _merge_existing_history(asset: str, ordered: list) -> list:
    # Merge persisted CSV candles with the live batch; live values win on duplicates.
    if not ordered:
        return ordered
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import math

    merged = {}
    offset = _get_offset_seconds()
    path = _csv_path(asset)
    try:
        with open(path, "r", newline="", encoding="utf-8") as stream:
            for row in csv.reader(stream):
                if len(row) < 5 or row[0].strip().lower() == "time":
                    continue
                try:
                    stamp = (int(float(row[0])) // TIMEFRAME) * TIMEFRAME
                    op, hi, lo, cl = map(float, row[1:5])
                    vol = float(row[5]) if len(row) > 5 and row[5].strip() else 0.0
                    if stamp <= 0 or not all(math.isfinite(v) and v > 0 for v in (op, hi, lo, cl)):
                        continue
                    if not math.isfinite(vol) or vol < 0 or hi < max(op, cl, lo) or lo > min(op, cl, hi):
                        continue
                    merged[stamp] = SimpleNamespace(
                        timestamp=datetime.fromtimestamp(stamp - offset, tz=timezone.utc),
                        open=op, high=hi, low=lo, close=cl, volume=vol,
                    )
                except (ValueError, TypeError, OverflowError, IndexError):
                    continue
    except OSError:
        pass

    for candle in ordered:
        merged[_epoch(candle)] = candle
    return [merged[stamp] for stamp in sorted(merged)]

'''
    source = source.replace(marker, helper + marker, 1)
    source = source.replace(
        'def _write_csv(asset: str, ordered: list) -> bool:\n    path = _csv_path(asset)',
        'def _write_csv(asset: str, ordered: list) -> bool:\n    ordered = _merge_existing_history(asset, ordered)\n    path = _csv_path(asset)', 1
    )
    source = source.replace(
        '    path = _hst_path(asset)\n    if not path:',
        '    ordered = _merge_existing_history(asset, ordered)\n    path = _hst_path(asset)\n    if not path:', 1
    )
    return source, True


def patch_one(path: Path, backup_root: Path) -> tuple[bool, list[str]]:
    source = path.read_text(encoding="utf-8-sig")
    original = source
    notes: list[str] = []
    if path.name in {"main_runner.py", "chart_api.py", "dashboard_server_2.py", "bridge_quality.py"}:
        source, changed = patch_files_dir(source, path.name)
        if changed:
            notes.append("Files path resolver")
    if path.name == "chart_api.py":
        source, changed = add_chart_persistence(source)
        if changed:
            notes.append("persistent CSV + HST gap recovery")
    if path.name == "main_runner.py":
        source, changed = patch_main_runner_disk_merge(source)
        if changed:
            notes.append("preserve backfill on live CSV/HST writes")
    if path.name == "po_client.py":
        source, changed = patch_freshness(source)
        if changed:
            notes.append("delayed-history acceptance")
    if source != original:
        backup_file(path, backup_root)
        atomic_write(path, source)
    return source != original, notes


def verify_source(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8-sig")
    ast.parse(source, filename=str(path))
    errors = []
    if path.name in {"main_runner.py", "chart_api.py", "dashboard_server_2.py", "bridge_quality.py"}:
        expected_here = "_HERE" if path.name in {"chart_api.py", "bridge_quality.py"} else "_here"
        expected_line = 'FILES_DIR = os.path.join({}, "Files")'.format(expected_here)
        if expected_line not in source:
            errors.append("sibling Files path fallback not detected")
    if path.name == "main_runner.py":
        if 'os.path.basename(_here).upper() == "MQL4" and os.path.isdir(os.path.join(_here, "Files"))' not in source:
            errors.append("MQL4-folder MT4 history-root detection missing")
        if "def _merge_existing_history(" not in source:
            errors.append("live writer disk-history merge function missing")
        if source.count("_merge_existing_history(asset, ordered)") < 2:
            errors.append("CSV and HST writers do not both preserve backfill")
    if path.name == "dashboard_server_2.py" and 'os.path.basename(_here).upper() == "MQL4" and os.path.isdir(os.path.join(_here, "Files"))' not in source:
        errors.append("dashboard MT4 terminal-root detection missing")
    if path.name == "po_client.py" and "keeping valid history for recovery" not in source:
        errors.append("freshness patch marker missing")
    if path.name == "chart_api.py":
        if "def _persist_recovered_candles(" not in source:
            errors.append("CSV/HST persistence function missing")
        if "_write_hst(asset, ordered" not in source:
            errors.append("canonical MT4 HST writer call missing")
        if "expected_size = 148 + len(ordered) * 44" not in source:
            errors.append("MT4 HST size verification missing")
        if "saved to CSV + HST" not in source:
            errors.append("recovery success log missing")
    return errors


def main() -> int:
    say("=" * 68)
    say("KoveerBridge — automatic chart-gap repair")
    say("Project folder: {}".format(ROOT))
    say("=" * 68)

    missing = [name for name in TARGETS if not (ROOT / name).is_file()]
    if missing:
        say("ERROR: This repair file must be placed beside the project Python files.")
        say("Missing: " + ", ".join(missing))
        say("No files were changed.")
        return 2

    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_root = ROOT / ("_KOVEER_BACKUP_GAP_REPAIR_" + stamp)
    changed_files = []
    try:
        for name in TARGETS:
            changed, notes = patch_one(ROOT / name, backup_root)
            if changed:
                changed_files.append(name)
                say("PATCHED  {}: {}".format(name, ", ".join(notes)))
            else:
                say("UNCHANGED {} (already patched or no matching change)".format(name))

        say("\nChecking Python syntax for all project .py files...")
        py_files = sorted(p for p in ROOT.rglob("*.py") if not any(
            part in {".git", "venv", ".venv", "__pycache__"} or part.startswith("_KOVEER_BACKUP_GAP_REPAIR_")
            for part in p.parts
        ))
        syntax_errors = []
        for path in py_files:
            try:
                ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            except Exception as exc:
                syntax_errors.append((path.relative_to(ROOT), str(exc)))
        if syntax_errors:
            say("FAIL: syntax errors found:")
            for path, error in syntax_errors:
                say("  {} -> {}".format(path, error))
            say("Backups are preserved at: {}".format(backup_root))
            return 3

        verify_errors = []
        for name in TARGETS:
            for error in verify_source(ROOT / name):
                verify_errors.append((name, error))
        if verify_errors:
            say("FAIL: post-patch verification failed:")
            for name, error in verify_errors:
                say("  {} -> {}".format(name, error))
            say("Backups are preserved at: {}".format(backup_root))
            return 4

        say("\nSUCCESS")
        say("Changed files: {}".format(len(changed_files)))
        say("Python files syntax-checked: {}".format(len(py_files)))
        say("Post-patch checks: PASSED")
        if changed_files:
            say("Backup folder: {}".format(backup_root))
        else:
            try:
                backup_root.rmdir()
            except OSError:
                pass
            say("No source changes were needed; project already matches the repair.")
        say("NOTE: This verifies source changes and syntax, not a live Pocket Option feed or MT4 terminal session.")
        return 0
    except Exception as exc:
        say("ERROR: repair stopped safely: {}: {}".format(type(exc).__name__, exc))
        traceback.print_exc()
        say("If backups were created, they remain in: {}".format(backup_root))
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
