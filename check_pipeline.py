#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_pipeline.py — فحص متسلسل لسلسلة رسم الشموع (Pocket Option → CSV → HST → MT4 + الويب)

يطبع لكل خطوة فرعية:  ✅ نجحت / ⚠️ نجحت مع تحذير / ❌ فشلت
ويعيد رمز خروج = عدد الخطوات الفاشلة (0 = كل شيء سليم).

الاستخدام (من مجلد المشروع):
    python check_pipeline.py
    python check_pipeline.py --watch      # يعيد الفحص كل 5 ثوان
    python check_pipeline.py --no-http    # بدون فحص الواجهات (لو مشغّل على سيرفر آخر)

لا يحتاج أي مكتبة خارجية (stdlib فقط). يعمل على Windows و Linux.
"""

import contextlib
import csv
import io
import json
import os
import socket
import struct
import sys
import time
import urllib.request
from datetime import datetime, timezone

try:  # عربي + رموز على كونسول Windows القديم
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))

DASH_PORT = 8080
CHART_PORT = 8081

# الحدود الزمنية (ثوان) — عدّلها لو غيّرت الإعدادات
TELEMETRY_FRESH = 15      # التلِميتري يجب أن يكون أحدث من هذا
TICK_OK = 30              # آخر تِك لكل أصل
BAR_OK = 180              # تأخر آخر شمعة مغلقة عن "الآن"
BAR_WARN = 600
HAR_WARN_HOURS = 12       # ملف الجلسة أقدم من هذا → تحذير
HAR_FAIL_HOURS = 48

_results = []


# ─────────────────────────────────────────────────────────────────────────────
# أدوات العرض
# ─────────────────────────────────────────────────────────────────────────────

def title(n, text):
    print("\n" + "─" * 70)
    print("  [{}] {}".format(n, text))
    print("─" * 70)


def step(name, level, message, detail=None):
    """level: 'ok' | 'warn' | 'fail'"""
    icon = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}[level]
    print("  {}  {:<34} {}".format(icon, name, message))
    if detail:
        for line in str(detail).strip().splitlines():
            print("        " + line)
    _results.append((level, name, message))


def fmt(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


# ─────────────────────────────────────────────────────────────────────────────
# إعدادات المشروع — نأخذها من main_runner حتى لا تختلف عن باقي الملفات
# ─────────────────────────────────────────────────────────────────────────────

def load_config():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        import main_runner as mr
    offset = int(mr._get_offset_seconds())
    try:
        source = mr._offset_source()
    except Exception:
        source = "fixed"
    return {
        "files_dir": mr.FILES_DIR,
        "history_dir": mr.HISTORY_DIR,
        "tf": int(mr.TIMEFRAME),
        "period_min": int(mr._period_min()),
        "offset": offset,
        "offset_source": source,
        "max_candles": int(mr.MAX_CANDLES),
    }


# ─────────────────────────────────────────────────────────────────────────────
# قراءة الملفات
# ─────────────────────────────────────────────────────────────────────────────

def read_csv_candles(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    try:
        with open(path, "r", newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                if len(row) < 5 or row[0].strip().lower() == "time":
                    continue
                try:
                    rows.append({
                        "time": int(float(row[0])),
                        "open": float(row[1]), "high": float(row[2]),
                        "low": float(row[3]), "close": float(row[4]),
                        "volume": float(row[5]) if len(row) > 5 and row[5].strip() else 0.0,
                    })
                except (ValueError, TypeError):
                    continue
    except OSError:
        pass
    rows.sort(key=lambda r: r["time"])
    return rows


def read_hst(path):
    if not os.path.isfile(path):
        return None
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            header = f.read(148)
            if len(header) < 148:
                return None
            version = struct.unpack("<i", header[0:4])[0]
            symbol = header[68:80].rstrip(b"\x00").decode("ascii", "ignore")
            period = struct.unpack("<i", header[80:84])[0]
            digits = struct.unpack("<i", header[84:88])[0]
            bars = []
            while True:
                data = f.read(44)
                if len(data) < 44:
                    break
                t, o, l, h, c, v = struct.unpack("<i d d d d d", data)
                bars.append({"time": t, "open": o, "high": h, "low": l, "close": c, "volume": v})
        return {"version": version, "symbol": symbol, "period": period,
                "digits": digits, "bars": bars, "size": size}
    except (OSError, struct.error):
        return None


def read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def port_open(port, host="127.0.0.1", timeout=0.6):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def http_json(url, timeout=4.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        return {"__error__": "{}: {}".format(type(exc).__name__, exc)}


# ─────────────────────────────────────────────────────────────────────────────
# الخطوات
# ─────────────────────────────────────────────────────────────────────────────

def step1_environment(cfg):
    title(1, "البيئة والمسارات")
    step("إصدار بايثون", "ok", sys.version.split()[0])
    step("مجلد Files", "ok" if os.path.isdir(cfg["files_dir"]) else "fail", cfg["files_dir"])
    hd = cfg["history_dir"]
    step("مجلد history (HST)", "ok" if hd and os.path.isdir(hd) else "warn",
         hd or "غير محدد — لن تُكتب ملفات HST")

    assets_file = os.path.join(cfg["files_dir"], "active_assets.txt")
    assets = []
    if os.path.isfile(assets_file):
        raw = read_json(assets_file)
        if isinstance(raw, list):
            assets = [str(a).strip() for a in raw if str(a).strip()]
        else:
            try:
                with open(assets_file, "r", encoding="utf-8") as f:
                    assets = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
            except OSError:
                assets = []
    if assets:
        step("الأصول النشطة", "ok", "{} أصل: {}".format(len(assets), ", ".join(assets)))
    else:
        step("الأصول النشطة", "fail", "active_assets.txt فارغ أو غير موجود")
    return assets


def step2_session():
    title(2, "جلسة Pocket Option (session.har)")
    path = os.path.join(HERE, "session.har")
    if not os.path.isfile(path):
        step("ملف الجلسة", "fail", "session.har غير موجود — لا يمكن الاتصال")
        return
    age_h = (time.time() - os.path.getmtime(path)) / 3600.0
    size_kb = os.path.getsize(path) / 1024.0
    if age_h >= HAR_FAIL_HOURS:
        step("عمر الجلسة", "fail",
             "{:.1f} ساعة (الحد {} ساعة) — صدّر HAR جديد من المتصفح".format(age_h, HAR_FAIL_HOURS))
    elif age_h >= HAR_WARN_HOURS:
        step("عمر الجلسة", "warn",
             "{:.1f} ساعة — قريب من الانتهاء، يُستحسن تصدير HAR جديد".format(age_h))
    else:
        step("عمر الجلسة", "ok", "{:.1f} ساعة | {:.0f} KB".format(age_h, size_kb))


def step3_processes(cfg, no_http):
    title(3, "العمليات الثلاث (Runner / Dashboard / Chart)")
    tele = read_json(os.path.join(cfg["files_dir"], "bridge_telemetry.json"))
    if isinstance(tele, dict) and tele.get("uptime_sec"):
        step("multi_runner_2 (المحرك)", "ok",
             "يعمل منذ {} | إعادة اتصال: {}".format(
                 time.strftime("%H:%M:%S", time.gmtime(tele["uptime_sec"])),
                 tele.get("reconnect_count", "?")))
    else:
        step("multi_runner_2 (المحرك)", "fail", "لا يوجد تلِميتري — المحرك متوقف")

    if no_http:
        step("خادم اللوحة :{}".format(DASH_PORT), "warn", "تم تخطي فحص HTTP")
        step("خادم الشارت :{}".format(CHART_PORT), "warn", "تم تخطي فحص HTTP")
        return
    step("خادم اللوحة :{}".format(DASH_PORT),
         "ok" if port_open(DASH_PORT) else "fail",
         "المنفذ مفتوح" if port_open(DASH_PORT) else "المنفذ مغلق")
    step("خادم الشارت :{}".format(CHART_PORT),
         "ok" if port_open(CHART_PORT) else "fail",
         "المنفذ مفتوح" if port_open(CHART_PORT) else "المنفذ مغلق")


def step4_telemetry(cfg, assets):
    title(4, "التلِميتري وبثّ التِكات (الدليل على أن الشموع تُستقبل)")
    tele = read_json(os.path.join(cfg["files_dir"], "bridge_telemetry.json"))
    if not isinstance(tele, dict):
        step("bridge_telemetry.json", "fail", "غير موجود أو تالف — المحرك لا يكتب")
        return
    age = time.time() - float(tele.get("updated_at", 0) or 0)
    step("حداثة التلِميتري", "ok" if age <= TELEMETRY_FRESH else "fail",
         "آخر تحديث قبل {:.0f} ثانية".format(age))

    ws = bool(tele.get("ws_connected"))
    step("اتصال WebSocket", "ok" if ws else "fail",
         "متصل" if ws else "غير متصل — لا شموع جديدة")
    if tele.get("ws_endpoint"):
        step("عنوان المنصة", "ok", str(tele["ws_endpoint"]))

    info = tele.get("assets") or {}
    for asset in assets or sorted(info):
        a = info.get(asset)
        if not a:
            step("الأصل " + asset, "fail", "غير موجود في التلِميتري (لم يُضف)")
            continue
        age_tick = a.get("tick_age_sec")
        candles = a.get("candles_count", 0)
        if age_tick is None:
            step("الأصل " + asset, "warn",
                 "{} شمعة لكن بلا تِكات بعد".format(candles))
        elif age_tick <= TICK_OK:
            step("الأصل " + asset, "ok",
                 "{} شمعة | آخر تِك قبل {:.0f} ثانية".format(candles, age_tick))
        else:
            step("الأصل " + asset, "warn",
                 "{} شمعة لكن آخر تِك قبل {:.0f} ثانية (سوق هادئ أو توقّف بث)".format(candles, age_tick))


def step5_csv(cfg, assets):
    title(5, "ملفات الشموع CSV (المصدر الذي يقرأه الشارت الويب)")
    now_bucket = (int(time.time()) // cfg["tf"]) * cfg["tf"]
    per_asset = {}

    for asset in assets:
        path = os.path.join(cfg["files_dir"], "{}_M{}.csv".format(asset, cfg["period_min"]))
        rows = read_csv_candles(path)
        per_asset[asset] = rows
        if not rows:
            step("CSV " + asset, "fail", "غير موجود أو فارغ")
            continue

        # الحياة الحقيقية = وقت آخر كتابة للملف (لا يعتمد على التوقيت/المنطقة الزمنية)
        age_write = time.time() - os.path.getmtime(path)
        if age_write <= 10:
            step("كتابة CSV " + asset, "ok", "آخر كتابة قبل {:.0f} ثانية".format(age_write))
        elif age_write <= 120:
            step("كتابة CSV " + asset, "warn", "آخر كتابة قبل {:.0f} ثانية".format(age_write))
        else:
            step("كتابة CSV " + asset, "fail",
                 "آخر كتابة قبل {:.0f} دقيقة — المحرك لا يكتب".format(age_write / 60))

        last = rows[-1]["time"]
        skew = last - now_bucket          # التوقيت الذي تُكتب به الشموع مقابل UTC
        if abs(skew) > 6 * 3600:
            step("توقيت CSV " + asset, "fail",
                 "آخر شمعة {} بعيدة جداً عن الوقت الحالي — إزاحة خاطئة أو ساعة الجهاز".format(fmt(last)))
        elif abs(skew) >= 1800:
            step("توقيت CSV " + asset, "warn",
                 "{} شمعة | الشموع بتوقيت الوسيط +{:.0f} ساعة عن UTC — تأكد أن توقيت الشموع يطابق MT4".format(
                     len(rows), skew / 3600.0))
        else:
            step("توقيت CSV " + asset, "ok",
                 "{} شمعة | آخر شمعة {} | الفارق عن UTC {} ثانية".format(len(rows), fmt(last), skew))

        times = [r["time"] for r in rows]
        if any(b < a for a, b in zip(times, times[1:])):
            step("ترتيب الشموع " + asset, "fail", "الملف غير تصاعدي زمنياً")
        steps = sorted({b - a for a, b in zip(times, times[1:])})
        bad_steps = [s for s in steps if s != cfg["tf"]]
        gaps = [(a, b) for a, b in zip(times, times[1:]) if b - a > cfg["tf"]]
        if gaps:
            detail = "، ".join("{} → {} ({} دقيقة)".format(fmt(a), fmt(b), (b - a) // 60)
                              for a, b in gaps[:3])
            step("فجوات الشموع " + asset, "warn" if len(gaps) <= 3 else "fail",
                 "{} فجوة".format(len(gaps)), detail)
        else:
            step("فجوات الشموع " + asset, "ok", "لا فجوات (خطوة {} ثانية)".format(cfg["tf"]))
    return per_asset


def step6_hst(cfg, assets, per_asset):
    title(6, "ملفات HST (التي يراقبها الكوفيير داخل MT4)")
    if not cfg["history_dir"]:
        step("HST", "warn", "لا يوجد مجلد history — تم تخطي الخطوة")
        return
    for asset in assets:
        path = os.path.join(cfg["history_dir"], "{}{}.hst".format(asset, cfg["period_min"]))
        hst = read_hst(path)
        if not hst:
            step("HST " + asset, "fail", "غير موجود أو تالف: {}".format(path))
            continue
        expected = 148 + len(hst["bars"]) * 44
        size_ok = hst["size"] == expected
        step("بنية HST " + asset, "ok" if size_ok else "fail",
             "{} بار | {} بايت (المتوقع {})".format(len(hst["bars"]), hst["size"], expected))
        meta_ok = hst["version"] == 400 and hst["period"] == cfg["period_min"] \
            and hst["symbol"] == asset[:11]
        step("ترويسة HST " + asset, "ok" if meta_ok else "warn",
             "v{} | symbol={!r} | period={} | digits={}".format(
                 hst["version"], hst["symbol"], hst["period"], hst["digits"]))

        csv_rows = per_asset.get(asset) or []
        if not csv_rows or not hst["bars"]:
            continue
        c_last, h_last = csv_rows[-1], hst["bars"][-1]
        same_bar = c_last["time"] == h_last["time"]
        same_px = all(abs(c_last[k] - h_last[k]) < 1e-6 for k in ("open", "high", "low", "close"))
        if same_bar and same_px:
            step("تطابق CSV ↔ HST " + asset, "ok", "آخر شمعة متطابقة ({})".format(fmt(c_last["time"])))
        else:
            step("تطابق CSV ↔ HST " + asset, "warn",
                 "CSV آخر {} مقابل HST {}".format(fmt(c_last["time"]), fmt(h_last["time"])),
                 "السعران: CSV close={} | HST close={}".format(c_last["close"], h_last["close"]))


def step7_http(cfg, assets, no_http):
    title(7, "الواجهات التي يعرضها المتصفح")
    if no_http:
        step("HTTP", "warn", "تم تخطي الفحص (--no-http)")
        return

    health = http_json("http://127.0.0.1:{}/api/health".format(DASH_PORT))
    if "__error__" in health:
        step("GET /api/health", "fail", health["__error__"])
    else:
        step("GET /api/health", "ok", "اللوحة تستجيب")

    state = http_json("http://127.0.0.1:{}/api/state".format(DASH_PORT))
    if "__error__" in state:
        step("GET /api/state", "fail", state["__error__"])
    else:
        step("GET /api/state", "ok", "بيانات الحالة متاحة")

    lst = http_json("http://127.0.0.1:{}/api/chart_assets".format(CHART_PORT))
    if "__error__" in lst:
        step("GET /api/chart_assets", "fail", lst["__error__"])
    else:
        got = lst.get("assets") or []
        step("GET /api/chart_assets", "ok" if got else "warn",
             "{} أصل: {}".format(len(got), ", ".join(got) or "لا شيء"))

    if not assets:
        return
    asset = assets[0]
    data = http_json("http://127.0.0.1:{}/api/chart_data?asset={}&last=1".format(CHART_PORT, asset))
    if "__error__" in data:
        step("GET /api/chart_data", "fail", data["__error__"])
    else:
        candles = data.get("candles") or []
        if candles:
            c = candles[-1]
            step("GET /api/chart_data", "ok",
                 "{} | شمعة {} | close {}".format(asset, fmt(c.get("time")), c.get("close")))
            gaps = data.get("gaps")
            if gaps is None:
                step("فجوات الشارت", "warn", "الواجهة لا ترجع عدد الفجوات (نسخة قديمة من chart_api)")
            elif gaps:
                step("فجوات الشارت", "warn",
                     "{} فجوة مفتوحة (الإصلاح الخلفي يعمل كل دقيقة)".format(gaps))
            else:
                step("فجوات الشارت", "ok", "لا فجوات في آخر الشموع")
        else:
            step("GET /api/chart_data", "fail",
                 "لا شموع في الرد: {}".format(data.get("error") or "سبب غير معروف"))


def summarize():
    title(8, "الخلاصة")
    fails = [r for r in _results if r[0] == "fail"]
    warns = [r for r in _results if r[0] == "warn"]
    oks = [r for r in _results if r[0] == "ok"]
    print("  ✅ ناجحة: {}   ⚠️  تحذير: {}   ❌ فاشلة: {}".format(len(oks), len(warns), len(fails)))
    if fails:
        print("\n  أول خطوة يجب إصلاحها الآن:")
        for _, name, msg in fails[:5]:
            print("    ❌ {} → {}".format(name, msg))
        print("\n  القاعدة: لا تنظر إلى الخطوة التالية قبل أن تصبح هذه ✅.")
    else:
        print("\n  السلسلة كاملة سليمة: جلسة ← محرك ← بث ← CSV ← HST ← واجهات.")
    print("  الوقت الآن (توقيت السيرفر): {}".format(fmt(int(time.time()) + _offset_used)))
    return len(fails)


_offset_used = 0


def run_once(no_http):
    del _results[:]
    print("═" * 70)
    print("  فحص سلسلة رسم الشموع — {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    print("═" * 70)
    cfg = load_config()
    global _offset_used
    _offset_used = cfg["offset"]
    step("إزاحة توقيت MT4", "ok",
         "{} ثانية — المصدر: {}".format(cfg["offset"], cfg.get("offset_source", "fixed")))
    assets = step1_environment(cfg)
    step2_session()
    step3_processes(cfg, no_http)
    step4_telemetry(cfg, assets)
    per_asset = step5_csv(cfg, assets)
    step6_hst(cfg, assets, per_asset)
    step7_http(cfg, assets, no_http)
    return summarize()


def main():
    args = [a.lower() for a in sys.argv[1:]]
    no_http = "--no-http" in args
    if "--watch" in args:
        try:
            while True:
                run_once(no_http)
                time.sleep(5)
        except KeyboardInterrupt:
            print("\nتوقف الفحص.")
            return 0
    return 1 if run_once(no_http) else 0


if __name__ == "__main__":
    sys.exit(main())
