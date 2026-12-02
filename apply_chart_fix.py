#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
apply_chart_fix.py — يصلّح سطر الحالة في chart.html (عرض عدد الفجوات).

بيشتغل مهما كانت نهايات الأسطر (CRLF أو LF) ومهما كان عدد المسافات في أول
السطر، وميعملش حاجة لو التعديل موجود بالفعل. بياخد نسخة احتياطية
chart.html.bak قبل أي كتابة.

الاستخدام (من مجلد المشروع):
    python apply_chart_fix.py
"""

import io
import os
import sys

try:  # Windows consoles can still be cp1256/cp1252
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TARGET = "chart.html"
BACKUP = TARGET + ".bak"


def build_lines(indent):
    old_status = (
        "setStatus(`🟢 ${requestedAsset} | ${historicalData.length} candles | "
        "Last: ${last.close} | ${timeStr}"
        "${recovered ? ` | recovered ${recovered}` : ''}`, '#22c55e');"
    )
    new_status = (
        "setStatus(`🟢 ${requestedAsset} | ${historicalData.length} candles | "
        "Last: ${last.close} | ${timeStr}"
        "${recovered ? ` | recovered ${recovered}` : ''}"
        "${gaps ? ` | ⚠️ gaps ${gaps}` : ''}`, gaps ? '#f59e0b' : '#22c55e');"
    )
    return old_status, (
        indent + "const gaps = Number(data.gaps || 0);",
        indent + new_status,
    )


def main():
    if not os.path.exists(TARGET):
        print(f"❌ لم أجد {TARGET} — شغّل السكربت من مجلد المشروع.")
        return 1

    with io.open(TARGET, "r", encoding="utf-8", newline="") as f:
        text = f.read()

    lines = text.splitlines(keepends=True)
    index = None
    for i, line in enumerate(lines):
        if "candles | Last:" in line and "setStatus(" in line:
            index = i
            break

    if index is None:
        print("❌ لم أجد سطر الحالة (setStatus ... candles | Last:).")
        print("   ابعتلي أول 5 أسطر من الدالة اللي فيها recovered_candles.")
        return 2

    line = lines[index]
    if "gaps ?" in line:
        print("✅ التعديل موجود بالفعل في chart.html — مفيش حاجة أعملها.")
        return 0

    ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
    body = line[: len(line) - len(ending)] if ending else line
    indent = body[: len(body) - len(body.lstrip())]

    old_status, new_lines = build_lines(indent)
    if old_status not in body:
        print("⚠️  سطر الحالة مختلف عندك عن اللي في الـ patch.")
        print("   السطر عندك:")
        print("   " + body.strip())
        print("   محتاج تعدّله بإيدك — ابعتلي السطر ده وأنا أجهزلك النسخة.")
        return 3

    with io.open(BACKUP, "w", encoding="utf-8", newline="") as f:
        f.write(text)

    replacement = [
        new_lines[0] + ending,
        new_lines[1] + ending,
    ]
    lines[index:index + 1] = replacement

    with io.open(TARGET, "w", encoding="utf-8", newline="") as f:
        f.write("".join(lines))

    print(f"✅ تم تعديل {TARGET} (نسخة احتياطية: {BACKUP})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
