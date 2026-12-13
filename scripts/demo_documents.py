"""Give the demo clinic a few company files, uploaded through the staff API exactly as an owner would do it, so the
dashboard and the videos can show access labels at work: two files patients may be answered from, and a salary sheet
only HR and the owner can open. All names and numbers are fictional. Files already there (same title) are skipped.

    python scripts/demo_documents.py        (start.bat must be running)
"""

import re
import sys
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8790"
ROOT = Path(__file__).resolve().parents[1]

DOCS = [
    ("قبل زيارتك", "public", "before-visit.txt",
     "قبل زيارتك لعيادات الواحة الطبية\n"
     "احضر قبل موعدك بربع ساعة لإنهاء التسجيل.\n"
     "أحضر الهوية الوطنية أو الإقامة، وبطاقة التأمين إن وجدت.\n"
     "إذا تأخرت أكثر من 15 دقيقة قد يُعاد جدولة موعدك حسب جدول الطبيب.\n"
     "لمواعيد الأطفال يحضر ولي الأمر مع الطفل.\n"),
    ("المواقف", "public", "parking.txt",
     "المواقف في فروع عيادات الواحة الطبية\n"
     "المواقف مجانية للمراجعين في جميع الفروع.\n"
     "توجد مواقف مخصصة لكبار السن وذوي الإعاقة قرب المدخل الرئيسي.\n"),
    ("رواتب الموظفين - ديسمبر", "hr", "salaries-december.txt",
     "كشف رواتب الموظفين لشهر ديسمبر (سري - الموارد البشرية فقط)\n"
     "موظف الاستقبال 1: الراتب 7500 ريال\n"
     "موظف الاستقبال 2: الراتب 7200 ريال\n"
     "فني الأشعة: الراتب 9800 ريال\n"
     "مدير الفرع: الراتب 16500 ريال\n"),
]


def main() -> None:
    text = (ROOT / "data" / "DEMO_LOGIN.txt").read_text(encoding="utf-8-sig")
    user = re.search(r"^username:\s*(\S+)", text, re.M).group(1)
    password = re.search(r"^password:\s*(\S+)", text, re.M).group(1)
    with httpx.Client(base_url=BASE, timeout=30) as c:
        r = c.post("/api/staff/login", json={"username": user, "password": password})
        r.raise_for_status()
        csrf = {"x-csrf-token": r.json()["csrf"]}
        have = {d["title"] for d in c.get("/api/staff/documents").json()}
        for title, access, name, body in DOCS:
            if title in have:
                print(f"skip   {title} (already there)")
                continue
            r = c.post("/api/staff/documents", headers=csrf, data={"title": title, "access": access},
                       files={"file": (name, body.encode("utf-8"), "text/plain")})
            print(("added " if r.status_code == 200 else f"FAILED {r.status_code} ") + f"{title} [{access}] {'' if r.status_code == 200 else r.text[:200]}")
            if r.status_code != 200:
                sys.exit(1)
        c.post("/api/staff/logout", headers=csrf)


if __name__ == "__main__":
    main()
