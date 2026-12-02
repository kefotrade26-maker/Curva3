#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Curva3 safe integration patcher.

Run from the project root:
    python3 fix_curva3.py

Creates timestamped backups, validates every expected source block, compiles the
patched modules before replacing originals, and is safe to run only once.
"""
from __future__ import annotations

import datetime as _dt
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TARGETS = ("candle_writer.py", "multi_runner_2.py")
MARKER = "CURVA3_CANDLE_WRITER_INTEGRATION_V1"


def fail(message: str) -> None:
    print(f"[FIX] ERROR: {message}", file=sys.stderr)
    raise SystemExit(2)


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        fail(f"{label}: expected exactly one matching source block, found {count}. No files changed.")
    return source.replace(old, new, 1)


def patch_candle_writer(source: str) -> str:
    if MARKER in source:
        fail("candle_writer.py already contains this patch marker.")
    source = replace_once(
        source,
        "        include_forming: bool = True,\n        log: Callable[[str], None] = print,\n",
        "        include_forming: bool = True,\n"
        "        now_fn: Optional[Callable[[], float]] = None,\n"
        "        log: Callable[[str], None] = print,\n",
        "CandleWriter constructor arguments",
    )
    source = replace_once(
        source,
        "        self.include_forming = bool(include_forming)\n"
        "        self._log = log\n",
        "        self.include_forming = bool(include_forming)\n"
        "        self._now_fn = now_fn\n"
        "        self._log = log\n",
        "CandleWriter clock assignment",
    )
    source = replace_once(
        source,
        "    def _now_bucket(self) -> int:\n"
        "        return _bucket(int(time.time()), self.timeframe)\n",
        "    def _now_bucket(self) -> int:\n"
        "        # Use the measured platform clock when supplied; fall back to system UTC.\n"
        "        try:\n"
        "            now = float(self._now_fn()) if self._now_fn is not None else time.time()\n"
        "        except Exception:\n"
        "            now = time.time()\n"
        "        return _bucket(int(now), self.timeframe)\n",
        "platform-aware writer clock",
    )
    source = replace_once(
        source,
        "        self._seeding = True\n"
        "        try:\n"
        "            self._restore_from_csv(start, end)\n"
        "            self.merge(candles)\n"
        "            filled = self._fill_holes(start, end)\n"
        "            self._trim(start, end)\n"
        "        finally:\n"
        "            self._seeding = False\n",
        "        self._seeding = True\n"
        "        restored = 0\n"
        "        try:\n"
        "            restored = self._restore_from_csv(start, end)\n"
        "            self.merge(candles)\n"
        "            filled = self._fill_holes(start, end)\n"
        "            self._trim(start, end)\n"
        "        finally:\n"
        "            self._seeding = False\n",
        "seed restore accounting",
    )
    source = replace_once(
        source,
        '            "restored": sum(1 for b in self.bars.values() if b.synthetic is False),\n',
        '            "restored": restored,\n',
        "seed restored count",
    )
    source = replace_once(
        source,
        "                    self.bars[key] = Bar(\n"
        "                        datetime.fromtimestamp(key, tz=timezone.utc),\n"
        "                        op, hi, lo, cl, vol,\n"
        "                    )\n"
        "                    restored += 1\n",
        "                    synthetic = (\n"
        "                        len(row) > 6\n"
        "                        and row[6].strip().lower() in {\"1\", \"true\", \"yes\"}\n"
        "                    )\n"
        "                    self.bars[key] = Bar(\n"
        "                        datetime.fromtimestamp(key, tz=timezone.utc),\n"
        "                        op, hi, lo, cl, vol, synthetic=synthetic,\n"
        "                    )\n"
        "                    if synthetic:\n"
        "                        self.synthetic += 1\n"
        "                    restored += 1\n",
        "restore synthetic candle metadata",
    )
    source = replace_once(
        source,
        '                w.writerow(["Time", "Open", "High", "Low", "Close", "Volume"])\n'
        "                for epoch, bar in rows:\n"
        "                    w.writerow([epoch, bar.open, bar.high, bar.low, bar.close, bar.volume or 0])\n",
        '                w.writerow(["Time", "Open", "High", "Low", "Close", "Volume", "Synthetic"])\n'
        "                for epoch, bar in rows:\n"
        "                    w.writerow([epoch, bar.open, bar.high, bar.low, bar.close, bar.volume or 0, int(bool(bar.synthetic))])\n",
        "persist synthetic candle metadata",
    )
    source = replace_once(
        source,
        "        if key < now_bucket and not self._seeding:\n"
        "            # تِك وصل بعد ما قفلت دقيقته: يُدمج ويُعاد كتابة شمعتها، لا يُهمَل.\n"
        "            self.late_updates += 1\n"
        "\n"
        "        bar = self.bars.get(key)\n"
        "        if bar is None:\n"
        "            start, _ = self._bounds(now_bucket)\n"
        "            if key < start:\n"
        "                self.dropped += 1        # أقدم من نافذتنا: لا نوسّع الجدول\n"
        "                return False\n"
        "            self.bars[key] = Bar(\n"
        "                datetime.fromtimestamp(key, tz=timezone.utc),\n"
        "                candle.open, candle.high, candle.low, candle.close,\n"
        "                getattr(candle, \"volume\", 0.0) or 0.0,\n"
        "            )\n"
        "        else:\n"
        "            bar.merge(candle)\n",
        "        start, _ = self._bounds(now_bucket)\n"
        "        if key < start:\n"
        "            self.dropped += 1\n"
        "            return False\n"
        "\n"
        "        if key < now_bucket and not self._seeding:\n"
        "            # Count only late candles that are actually accepted into the window.\n"
        "            self.late_updates += 1\n"
        "\n"
        "        bar = self.bars.get(key)\n"
        "        if bar is None:\n"
        "            self.bars[key] = Bar(\n"
        "                datetime.fromtimestamp(key, tz=timezone.utc),\n"
        "                candle.open, candle.high, candle.low, candle.close,\n"
        "                getattr(candle, \"volume\", 0.0) or 0.0,\n"
        "            )\n"
        "        else:\n"
        "            was_synthetic = bar.synthetic\n"
        "            bar.merge(candle)\n"
        "            if was_synthetic and not bar.synthetic:\n"
        "                self.synthetic = max(0, self.synthetic - 1)\n",
        "late candle acceptance and synthetic counter",
    )
    source = replace_once(
        source,
        "        if not self.bars:\n"
        "            return 0\n"
        "        filled = 0\n",
        "        if not self.bars:\n"
        "            # No valid price anchor exists; never invent market prices.\n"
        "            self.synthetic = 0\n"
        "            return 0\n"
        "        filled = 0\n",
        "empty-history handling",
    )
    source = replace_once(
        source,
        "        if not force and max(self.bars) == end:\n"
        "            return 0\n"
        "        filled = self._fill_holes(start, end)\n",
        "        # Recheck the full window every save; an existing newest bar does not\n"
        "        # prove that older minutes are contiguous.\n"
        "        before_keys = set(self.bars)\n"
        "        filled = self._fill_holes(start, end)\n",
        "window gap recheck",
    )
    source = replace_once(
        source,
        "        self._trim(start, end)\n"
        "        self.revision += 1\n"
        "        return filled\n",
        "        self._trim(start, end)\n"
        "        if filled or set(self.bars) != before_keys:\n"
        "            self.revision += 1\n"
        "        return filled\n",
        "avoid revision bumps when writer is clean",
    )
    return source + "\n# " + MARKER + "\n"


def patch_multi_runner(source: str) -> str:
    if MARKER in source:
        fail("multi_runner_2.py already contains this patch marker.")
    source = replace_once(
        source,
        "    _candle_utc_epoch,\n"
        "    _write_csv,\n"
        "    _write_hst,\n"
        "    _period_min,\n"
        ")\n",
        "    _candle_utc_epoch,\n"
        "    _csv_path,\n"
        "    _hst_path,\n"
        "    _get_offset_seconds,\n"
        "    _period_min,\n"
        ")\n"
        "from candle_writer import CandleWriter, HISTORY_CANDLES\n",
        "multi_runner writer imports",
    )
    source = replace_once(
        source,
        "PLATFORM_FRAME_MAX_AGE = 120.0   # measure the platform clock only while live\n",
        "PLATFORM_FRAME_MAX_AGE = 120.0   # measure the platform clock only while live\n"
        "PLATFORM_CLOCK_TTL = 180.0      # accept a recent live platform-clock sample\n"
        "\n"
        "\n"
        "def _platform_now_epoch() -> int:\n"
        "    \"\"\"Estimate current raw platform epoch from its latest live candle sample.\"\"\"\n"
        "    now = time.time()\n"
        "    try:\n"
        "        with open(PLATFORM_FRAME_FILE, \"r\", encoding=\"utf-8\") as stream:\n"
        "            frame = json.load(stream)\n"
        "        latest = float(frame[\"latest_candle_ts\"])\n"
        "        measured = float(frame[\"measured_at\"])\n"
        "        age = now - measured\n"
        "        if 0 <= age <= PLATFORM_CLOCK_TTL and latest > 0:\n"
        "            return int(latest + age)\n"
        "    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):\n"
        "        pass\n"
        "    return int(now)\n",
        "platform clock estimator",
    )
    source = replace_once(
        source,
        "        now = time.time()\n"
        "        # Only measure while the stream is live: a closed market would make the\n"
        "        # newest candle look like a time-frame change.\n"
        "        if abs(now - latest) > PLATFORM_FRAME_MAX_AGE:\n"
        "            return\n"
        "        # Candle edges are minute-aligned, so round the skew to whole minutes.\n"
        "        skew = int(round((latest - now) / 60.0)) * 60\n",
        "        now = time.time()\n"
        "        now_mono = time.monotonic()\n"
        "        # Determine liveness from the stream, not from comparing a broker-clock\n"
        "        # timestamp with the device's UTC clock (they may differ by hours).\n"
        "        stream_live = any(\n"
        "            state.last_tick_mono > 0\n"
        "            and (now_mono - state.last_tick_mono) <= PLATFORM_FRAME_MAX_AGE\n"
        "            for state in self.states.values()\n"
        "        )\n"
        "        if not stream_live or abs(now - latest) > (6 * 3600):\n"
        "            return\n"
        "        # Candle edges are minute-aligned, so round the measured skew.\n"
        "        skew = int(round((latest - now) / 60.0)) * 60\n",
        "platform frame detection for non-UTC broker clocks",
    )
    source = replace_once(
        source,
        "    __slots__ = (\n"
        '        "asset", "_get_digits", "candles",\n'
        '        "_last_write", "_last_closed_sig",\n'
        '        "tick_count", "last_tick_mono", "last_price",\n'
        '        "added_at",\n'
        "    )\n",
        "    __slots__ = (\n"
        '        "asset", "_get_digits", "candles", "writer",\n'
        '        "_last_write", "_last_closed_sig",\n'
        '        "tick_count", "last_tick_mono", "last_price",\n'
        '        "added_at",\n'
        "    )\n",
        "AssetState slots",
    )
    source = replace_once(
        source,
        "        self.candles: dict = {}\n"
        "        self._last_write = 0.0\n"
        "        self._last_closed_sig: Optional[tuple] = None\n",
        "        self.candles: dict = {}\n"
        "        self.writer = CandleWriter(\n"
        "            asset,\n"
        "            _csv_path(asset),\n"
        "            _hst_path(asset),\n"
        "            timeframe=TIMEFRAME,\n"
        "            window=HISTORY_CANDLES,\n"
        "            offset_fn=_get_offset_seconds,\n"
        "            digits_fn=lambda: self._get_digits(self.asset),\n"
        "            min_write_interval=WRITE_INTERVAL,\n"
        "            include_forming=True,\n"
        "            now_fn=_platform_now_epoch,\n"
        "            log=lambda message: print(message, flush=True),\n"
        "        )\n"
        "        self._last_write = 0.0\n"
        "        self._last_closed_sig: Optional[tuple] = None\n",
        "AssetState CandleWriter instance",
    )
    source = replace_once(
        source,
        "    def seed(self, history: list) -> None:\n"
        "        self.candles.clear()\n"
        "        self.candles.update({c.timestamp: c for c in history})\n"
        "        if history:\n"
        "            latest = max(history, key=lambda c: c.timestamp)\n"
        "            self.last_price = latest.close\n",
        "    def seed(self, history: list) -> None:\n"
        "        self.candles.clear()\n"
        "        self.candles.update({c.timestamp: c for c in history})\n"
        "        seed_info = self.writer.seed(history)\n"
        "        for restored_bar in self.writer.bars.values():\n"
        "            if not restored_bar.synthetic:\n"
        "                self.candles.setdefault(restored_bar.timestamp, restored_bar)\n"
        "        if history:\n"
        "            latest = max(history, key=lambda c: c.timestamp)\n"
        "            self.last_price = latest.close\n"
        "        print(\n"
        "            f\"[{self.asset}] candle writer seeded: \"\n"
        "            f\"{seed_info['candles']}/{HISTORY_CANDLES} bars, \"\n"
        "            f\"{seed_info['filled']} synthetic, \"\n"
        "            f\"{seed_info['restored']} restored from CSV\",\n"
        "            flush=True,\n"
        "        )\n",
        "AssetState seed integration",
    )
    source = replace_once(
        source,
        "    def merge(self, batch: list) -> None:\n"
        '        """Merge a batch of candles (used on rebuild — no disk write)."""\n'
        "        for c in batch:\n"
        "            if c.timestamp in self.candles:\n"
        "                ex = self.candles[c.timestamp]\n"
        "                ex.high = max(ex.high, c.high)\n"
        "                ex.low = min(ex.low, c.low)\n"
        "                ex.close = c.close\n"
        "            else:\n"
        "                self.candles[c.timestamp] = c\n",
        "    def merge(self, batch: list) -> None:\n"
        '        """Merge a batch of candles (used on rebuild — no disk write)."""\n'
        "        if not batch:\n"
        "            return\n"
        "        self.writer.merge(batch)\n"
        "        for c in batch:\n"
        "            if c.timestamp in self.candles:\n"
        "                ex = self.candles[c.timestamp]\n"
        "                ex.high = max(ex.high, c.high)\n"
        "                ex.low = min(ex.low, c.low)\n"
        "                ex.close = c.close\n"
        "                ex.volume = max(ex.volume or 0, c.volume or 0)\n"
        "            else:\n"
        "                self.candles[c.timestamp] = c\n",
        "AssetState batch merge integration",
    )
    source = replace_once(
        source,
        "        for c in received:\n"
        "            self.last_price = c.close\n"
        "            if c.timestamp in self.candles:\n"
        "                ex = self.candles[c.timestamp]\n"
        "                ex.high = max(ex.high, c.high)\n"
        "                ex.low = min(ex.low, c.low)\n"
        "                ex.close = c.close\n"
        "                ex.volume = max(ex.volume or 0, c.volume or 0)\n"
        "            else:\n"
        "                self.candles[c.timestamp] = c\n",
        "        self.writer.merge(received)\n"
        "        for c in received:\n"
        "            self.last_price = c.close\n"
        "            if c.timestamp in self.candles:\n"
        "                ex = self.candles[c.timestamp]\n"
        "                ex.high = max(ex.high, c.high)\n"
        "                ex.low = min(ex.low, c.low)\n"
        "                ex.close = c.close\n"
        "                ex.volume = max(ex.volume or 0, c.volume or 0)\n"
        "            else:\n"
        "                self.candles[c.timestamp] = c\n",
        "live stream writer integration",
    )
    start = source.index("    def save(self, force: bool = False) -> None:\n")
    end = source.index("\n\n# ═", start)
    new_save = (
        "    def save(self, force: bool = False) -> None:\n"
        "        if not self.candles:\n"
        "            return\n"
        "\n"
        "        # Keep the in-memory dispatch cache bounded independently of the\n"
        "        # canonical 400-bar persistence window.\n"
        "        if len(self.candles) > MAX_CANDLES:\n"
        "            for key in sorted(self.candles)[:-MAX_CANDLES]:\n"
        "                del self.candles[key]\n"
        "\n"
        "        ok = self.writer.write(force=force)\n"
        "        if ok:\n"
        "            self._last_write = time.monotonic()\n"
        "            self._last_closed_sig = (\n"
        "                self.asset,\n"
        "                len(self.writer.bars),\n"
        "                self.writer.revision,\n"
        "            )\n"
        "        elif self.writer.failed_writes:\n"
        "            # A throttled/no-change write is not an error; expose only real failures.\n"
        "            pass\n"
    )
    source = source[:start] + new_save + source[end:]
    source = replace_once(
        source,
        "            try:\n"
        "                current = self._telemetry_hash()\n"
        "                now = time.monotonic()\n",
        "            try:\n"
        "                # Retry dirty candle writes after the one-second throttle;\n"
        "                # this prevents a lone late update from remaining memory-only.\n"
        "                for state in list(self.states.values()):\n"
        "                    state.save()\n"
        "                current = self._telemetry_hash()\n"
        "                now = time.monotonic()\n",
        "periodic pending candle flush",
    )
    source = replace_once(
        source,
        '                "candles_count": len(st.candles),\n'
        '                "tick_count": st.tick_count,\n',
        '                "candles_count": len(st.candles),\n'
        '                "writer": st.writer.check(),\n'
        '                "tick_count": st.tick_count,\n',
        "writer telemetry",
    )
    source = replace_once(
        source,
        "                    for candle in history:\n"
        "                        stamp = _candle_utc_epoch(candle)\n"
        "                        # Never touch the newest (possibly forming) candle.\n"
        "                        if stamp >= newest or stamp in current.candles:\n"
        "                            continue\n"
        "                        current.candles[stamp] = candle\n"
        "                        added += 1\n"
        "                    if added:\n"
        "                        current.save(force=True)\n",
        "                    repaired_candles = []\n"
        "                    for candle in history:\n"
        "                        stamp = _candle_utc_epoch(candle)\n"
        "                        # Never touch the newest (possibly forming) candle.\n"
        "                        if stamp >= newest or stamp in current.candles:\n"
        "                            continue\n"
        "                        current.candles[stamp] = candle\n"
        "                        repaired_candles.append(candle)\n"
        "                        added += 1\n"
        "                    if added:\n"
        "                        current.writer.merge(repaired_candles)\n"
        "                        current.save(force=True)\n",
        "background gap repair writer integration",
    )
    source = replace_once(
        source,
        '            print(f"[{asset}] 🛑 removing")\n'
        '            self._push_event("info", f"Stopped asset: {asset}")\n'
        "            self.states.pop(asset, None)\n",
        '            print(f"[{asset}] 🛑 removing")\n'
        '            self._push_event("info", f"Stopped asset: {asset}")\n'
        "            state = self.states.get(asset)\n"
        "            if state is not None:\n"
        "                state.save(force=True)\n"
        "            self.states.pop(asset, None)\n",
        "flush writer before asset removal",
    )
    return source + "\n# " + MARKER + "\n"


def main() -> int:
    files = {name: ROOT / name for name in TARGETS}
    missing = [name for name, path in files.items() if not path.is_file()]
    if missing:
        fail("Missing required project file(s): " + ", ".join(missing))

    originals = {name: path.read_text(encoding="utf-8") for name, path in files.items()}
    patched = {
        "candle_writer.py": patch_candle_writer(originals["candle_writer.py"]),
        "multi_runner_2.py": patch_multi_runner(originals["multi_runner_2.py"]),
    }

    # Syntax-check in memory before creating backups or touching project files.
    for name, content in patched.items():
        try:
            compile(content, str(files[name]), "exec")
        except SyntaxError as exc:
            fail(f"Patched {name} did not compile: {exc}")

    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    backups = {}
    for name, path in files.items():
        backup = path.with_name(path.name + f".bak_curva3_{stamp}")
        shutil.copy2(path, backup)
        backups[name] = backup

    temp_paths = {}
    try:
        for name, content in patched.items():
            fd, tmp_name = tempfile.mkstemp(
                prefix=files[name].name + ".",
                suffix=".tmp",
                dir=str(ROOT),
                text=True,
            )
            temp = Path(tmp_name)
            temp_paths[name] = temp
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())

        for name in TARGETS:
            os.replace(temp_paths[name], files[name])
    except Exception as exc:
        for name, backup in backups.items():
            try:
                shutil.copy2(backup, files[name])
            except OSError:
                pass
        for temp in temp_paths.values():
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        fail(f"Write failed; attempted rollback from backups. Details: {exc!r}")

    print("[FIX] Curva3 candle-writer integration applied.")
    for name, backup in backups.items():
        print(f"[BACKUP] {backup.name}")
    print("[CHECK] Patched source compiled successfully before installation.")
    print("[NEXT] Run: python3 -m py_compile candle_writer.py multi_runner_2.py main_runner.py chart_api.py")
    print("[NOTE] No authentication, HAR, settings, or chart files were changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
