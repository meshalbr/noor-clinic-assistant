"""Undo the bookings a demo or video-capture run made, so the demo clinic looks the same before every run.
Only appointments made by the assistant after the given time are removed, and their slots are freed again.

    python scripts/demo_undo.py <unix time the run started>
"""

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "data" / "clinic.db"


def undo(since: float) -> int:
    with sqlite3.connect(DB) as c:
        rows = c.execute("SELECT id, slot_id FROM appointments WHERE source='assistant' AND created_at>=?", (since,)).fetchall()
        for appt_id, slot_id in rows:
            c.execute("DELETE FROM appointments WHERE id=?", (appt_id,))
            c.execute("UPDATE slots SET booked=0 WHERE id=?", (slot_id,))
        # staff hand-offs the run caused (e.g. the model was busy) would sit in the dashboard queue
        handoffs = c.execute("DELETE FROM handoffs WHERE created_at>=?", (since,)).rowcount
    return len(rows), handoffs


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    booked, handed = undo(float(sys.argv[1]))
    print(f"demo_undo: removed {booked} booking(s) and {handed} staff hand-off(s) made by the run")
