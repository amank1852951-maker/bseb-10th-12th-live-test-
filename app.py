import json
import os
import sqlite3
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, render_template, request

app = Flask(__name__)

IST = ZoneInfo("Asia/Kolkata")
DB_PATH = os.environ.get("DB_PATH", "bseb_live_test.db")
ROOM_PASS = os.environ.get("ROOM_PASS", "BSEB15").strip().upper()
ADMIN_PASS = os.environ.get("ADMIN_PASS", "admin123").strip()
SLOT_WINDOW_MINUTES = int(os.environ.get("SLOT_WINDOW_MINUTES", "15"))
MAX_SEATS = 60

SLOT_HOURS = {
    "SLOT0800": (8, 0),
    "SLOT1200": (12, 0),
    "SLOT1800": (18, 0),
    "SLOT2100": (21, 0),
}

DEFAULT_QUESTIONS = {
    "10th": [
        ("प्रकाश के परावर्तन के कितने नियम हैं?", ["1", "2", "3", "4"], 1),
        ("विद्युत धारा का SI मात्रक क्या है?", ["वोल्ट", "ओम", "एम्पियर", "वाट"], 2),
        ("लोहे की परमाणु संख्या कितनी है?", ["24", "25", "26", "28"], 2),
        ("मानव नेत्र में किस प्रकार का लेंस पाया जाता है?", ["अवतल", "उत्तल", "द्वि-फोकसी", "बेलनाकार"], 1),
        ("बिहार में कुल कितने प्रमंडल (Divisions) हैं?", ["7", "8", "9", "10"], 2),
    ],
    "12th": [
        ("विद्युत फ्लक्स का SI मात्रक क्या है?", ["न्यूटन/कूलॉम", "वोल्ट-मीटर", "कूलॉम/मीटर", "टेस्ला"], 1),
        ("DNA की द्विकुंडली संरचना किसने दी थी?", ["मेनडेल", "वाटसन और क्रिक", "डार्विन", "रॉबर्ट हुक"], 1),
        ("एथेनॉल का रासायनिक सूत्र क्या है?", ["CH3OH", "C2H5OH", "CH3CHO", "CH3COOH"], 1),
        ("फैराडे के विद्युत-चुंबकीय प्रेरण के नियम किससे संबंधित हैं?", ["प्रेरित EMF", "कूलॉम बल", "ओम प्रतिरोध", "प्रकाश वेग"], 0),
        ("प्रकाश-संश्लेषण की प्रकाश अभिक्रिया कहाँ होती है?", ["स्ट्रोमा", "थायलाकोइड ग्रेना", "माइटोकॉन्ड्रिया", "राइबोसोम"], 1),
    ],
}


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_name TEXT NOT NULL,
                q_text TEXT NOT NULL,
                opts_json TEXT NOT NULL,
                ans_index INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS room_tokens (
                token TEXT PRIMARY KEY,
                name_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                class_name TEXT NOT NULL,
                slot_code TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                class_name TEXT NOT NULL,
                slot_code TEXT NOT NULL,
                score INTEGER NOT NULL,
                total_q INTEGER NOT NULL,
                time_taken INTEGER NOT NULL,
                submitted_at TEXT NOT NULL,
                UNIQUE(name_key, class_name, slot_code)
            )
            """
        )

        for cls_name, q_list in DEFAULT_QUESTIONS.items():
            count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM questions WHERE class_name = ?",
                (cls_name,),
            ).fetchone()["cnt"]
            if count == 0:
                for q_text, opts, ans_idx in q_list:
                    conn.execute(
                        "INSERT INTO questions (class_name, q_text, opts_json, ans_index) VALUES (?, ?, ?, ?)",
                        (cls_name, q_text, json.dumps(opts, ensure_ascii=False), ans_idx),
                    )
        conn.commit()


def check_slot_open(slot_code):
    if slot_code not in SLOT_HOURS:
        return False, "अमान्य स्लॉट चुना गया है।"

    now = datetime.now(IST)
    # Wednesday = 2, Sunday = 6
    if now.weekday() not in (2, 6):
        return False, "लाइव टेस्ट केवल Wednesday और Sunday को निर्धारित समय पर होता है।"

    target_h, target_m = SLOT_HOURS[slot_code]
    slot_start = now.replace(hour=target_h, minute=target_m, second=0, microsecond=0)
    diff_mins = (now - slot_start).total_seconds() / 60.0

    if diff_mins < -5:
        mins_left = int(abs(diff_mins))
        return False, f"यह स्लॉट शुरू होने में अभी लगभग {mins_left} मिनट बाकी हैं।"
    if diff_mins > SLOT_WINDOW_MINUTES:
        return False, f"इस स्लॉट में जॉइन करने की समय-सीमा ({SLOT_WINDOW_MINUTES} मिनट) समाप्त हो चुकी है।"

    return True, "रूम खुला है — आप जॉइन कर सकते हैं।"


def prize_for_rank_and_entries(rank_idx, total_entries):
    collection = total_entries * 15
    if total_entries >= 13:
        full_prizes = ["₹75", "₹60", "₹50"]
        return full_prizes[rank_idx] if rank_idx < 3 else "—"

    if total_entries == 0 or rank_idx >= 3:
        return "—"

    # 13 से कम एंट्री होने पर कलेक्शन के 70% पूल में से 40% / 20% / 10%
    pool = int(collection * 0.70)
    shares = [0.40, 0.20, 0.10]
    amount = int(pool * shares[rank_idx])
    return f"₹{amount} (Pool)"


def fetch_leaderboard(slot_code, class_name):
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT display_name, class_name, score, total_q, time_taken
            FROM results
            WHERE slot_code = ? AND class_name = ?
            ORDER BY score DESC, time_taken ASC, id ASC
            """,
            (slot_code, class_name),
        ).fetchall()

    total_entries = len(rows)
    board = []
    for idx, r in enumerate(rows):
        board.append(
            {
                "rank": idx + 1,
                "name": r["display_name"],
                "cls": r["class_name"],
                "score": r["score"],
                "total_q": r["total_q"],
                "time": r["time_taken"],
                "prize": prize_for_rank_and_entries(idx, total_entries),
            }
        )
    return board


def is_admin_authorized():
    provided = request.headers.get("X-Admin-Pass", "").strip()
    return bool(ADMIN_PASS) and provided == ADMIN_PASS


init_db()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/admin")
def admin():
    return render_template("admin.html")


@app.route("/api/slot-status")
def api_slot_status():
    slot_code = request.args.get("slot_code", "").strip().upper()
    class_name = request.args.get("class_name", "10th").strip()
    is_open, message = check_slot_open(slot_code)

    with get_conn() as conn:
        used = conn.execute(
            "SELECT COUNT(*) AS cnt FROM results WHERE slot_code = ? AND class_name = ?",
            (slot_code, class_name),
        ).fetchone()["cnt"]

    if used >= MAX_SEATS:
        is_open = False
        message = "इस स्लॉट की सभी 60 सीटें भर चुकी हैं।"

    return jsonify(
        {
            "ok": True,
            "is_open": is_open,
            "message": message,
            "used": used,
            "max_seats": MAX_SEATS,
        }
    )


@app.route("/api/join", methods=["POST"])
def api_join():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    class_name = (data.get("class_name") or "").strip()
    slot_code = (data.get("slot_code") or "").strip().upper()
    passcode = (data.get("passcode") or "").strip().upper()

    if not name or len(name) < 2:
        return jsonify({"ok": False, "error": "कृपया अपना सही नाम लिखें।"}), 400
    if class_name not in ("10th", "12th"):
        return jsonify({"ok": False, "error": "अमान्य क्लास चुनी गई है।"}), 400
    if passcode != ROOM_PASS:
        return jsonify({"ok": False, "error": "रूम पास / एंट्री कोड गलत है।"}), 401

    is_open, message = check_slot_open(slot_code)
    if not is_open:
        return jsonify({"ok": False, "error": message}), 403

    name_key = " ".join(name.lower().split())

    with get_conn() as conn:
        used = conn.execute(
            "SELECT COUNT(*) AS cnt FROM results WHERE slot_code = ? AND class_name = ?",
            (slot_code, class_name),
        ).fetchone()["cnt"]
        if used >= MAX_SEATS:
            return jsonify({"ok": False, "error": "इस स्लॉट की सभी 60 सीटें भर चुकी हैं।"}), 403

        existing = conn.execute(
            "SELECT id FROM results WHERE name_key = ? AND class_name = ? AND slot_code = ?",
            (name_key, class_name, slot_code),
        ).fetchone()
        if existing:
            return jsonify({"ok": False, "error": "आप इस स्लॉट में पहले ही टेस्ट सबमिट कर चुके हैं।"}), 409

        q_rows = conn.execute(
            "SELECT id, q_text, opts_json FROM questions WHERE class_name = ? ORDER BY id ASC",
            (class_name,),
        ).fetchall()
        if not q_rows:
            return jsonify({"ok": False, "error": "इस क्लास के लिए अभी सवाल उपलब्ध नहीं हैं।"}), 400

        token = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO room_tokens (token, name_key, display_name, class_name, slot_code, used, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (token, name_key, name, class_name, slot_code, datetime.now(IST).isoformat()),
        )
        conn.commit()

    questions = [
        {"id": r["id"], "q": r["q_text"], "opts": json.loads(r["opts_json"])}
        for r in q_rows
    ]
    return jsonify({"ok": True, "room_token": token, "questions": questions})


@app.route("/api/submit", methods=["POST"])
def api_submit():
    data = request.get_json(silent=True) or {}
    token = (data.get("room_token") or "").strip()
    answers = data.get("answers") or {}
    raw_time = data.get("time_taken", 60)

    try:
        time_taken = max(1, min(60, int(raw_time)))
    except (TypeError, ValueError):
        time_taken = 60

    if not token:
        return jsonify({"ok": False, "error": "अमान्य रूम टोकन।"}), 400

    with get_conn() as conn:
        tok_row = conn.execute(
            "SELECT * FROM room_tokens WHERE token = ?",
            (token,),
        ).fetchone()
        if not tok_row:
            return jsonify({"ok": False, "error": "रूम सेशन नहीं मिला।"}), 404
        if tok_row["used"] == 1:
            return jsonify({"ok": False, "error": "यह टेस्ट पहले ही सबमिट किया जा चुका है।"}), 409

        q_rows = conn.execute(
            "SELECT id, ans_index FROM questions WHERE class_name = ?",
            (tok_row["class_name"],),
        ).fetchall()

        score = 0
        for q in q_rows:
            qid_str = str(q["id"])
            if qid_str in answers and answers[qid_str] == q["ans_index"]:
                score += 1

        total_q = len(q_rows)
        conn.execute("UPDATE room_tokens SET used = 1 WHERE token = ?", (token,))
        conn.execute(
            """
            INSERT OR IGNORE INTO results
            (name_key, display_name, class_name, slot_code, score, total_q, time_taken, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tok_row["name_key"],
                tok_row["display_name"],
                tok_row["class_name"],
                tok_row["slot_code"],
                score,
                total_q,
                time_taken,
                datetime.now(IST).isoformat(),
            ),
        )
        conn.commit()

        slot_code = tok_row["slot_code"]
        class_name = tok_row["class_name"]

    board = fetch_leaderboard(slot_code, class_name)
    return jsonify(
        {
            "ok": True,
            "score": score,
            "total_q": total_q,
            "time_taken": time_taken,
            "top_3": board[:3],
            "leaderboard": board,
        }
    )


@app.route("/api/leaderboard")
def api_leaderboard():
    slot_code = request.args.get("slot_code", "SLOT0800").strip().upper()
    class_name = request.args.get("class_name", "10th").strip()
    board = fetch_leaderboard(slot_code, class_name)
    return jsonify({"ok": True, "leaderboard": board})


@app.route("/api/admin/questions", methods=["GET", "POST"])
def admin_questions():
    if not is_admin_authorized():
        return jsonify({"ok": False, "error": "Admin password गलत है।"}), 401

    if request.method == "GET":
        class_name = request.args.get("class_name", "10th").strip()
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id, q_text, opts_json, ans_index FROM questions WHERE class_name = ? ORDER BY id ASC",
                (class_name,),
            ).fetchall()
        items = [
            {"id": r["id"], "q": r["q_text"], "opts": json.loads(r["opts_json"]), "ans": r["ans_index"]}
            for r in rows
        ]
        return jsonify({"ok": True, "questions": items})

    data = request.get_json(silent=True) or {}
    class_name = (data.get("class_name") or "10th").strip()
    q_text = (data.get("q_text") or "").strip()
    opts = [str(o).strip() for o in (data.get("opts") or [])]
    ans_index = data.get("ans_index", 0)

    if class_name not in ("10th", "12th"):
        return jsonify({"ok": False, "error": "अमान्य क्लास।"}), 400
    if not q_text or len(opts) != 4 or any(not o for o in opts):
        return jsonify({"ok": False, "error": "कृपया सवाल और चारों विकल्प (A, B, C, D) भरें।"}), 400
    if ans_index not in (0, 1, 2, 3):
        return jsonify({"ok": False, "error": "सही उत्तर 0 से 3 के बीच होना चाहिए।"}), 400

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO questions (class_name, q_text, opts_json, ans_index) VALUES (?, ?, ?, ?)",
            (class_name, q_text, json.dumps(opts, ensure_ascii=False), ans_index),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/admin/questions/<int:qid>", methods=["DELETE"])
def admin_delete_question(qid):
    if not is_admin_authorized():
        return jsonify({"ok": False, "error": "Admin password गलत है।"}), 401

    class_name = request.args.get("class_name", "10th").strip()
    with get_conn() as conn:
        conn.execute("DELETE FROM questions WHERE id = ? AND class_name = ?", (qid, class_name))
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/admin/reset", methods=["POST"])
def admin_reset():
    if not is_admin_authorized():
        return jsonify({"ok": False, "error": "Admin password गलत है।"}), 401

    data = request.get_json(silent=True) or {}
    class_name = (data.get("class_name") or "").strip()
    slot_code = (data.get("slot_code") or "").strip().upper()

    if class_name not in ("10th", "12th") or slot_code not in SLOT_HOURS:
        return jsonify({"ok": False, "error": "अमान्य क्लास या स्लॉट।"}), 400

    with get_conn() as conn:
        conn.execute("DELETE FROM results WHERE class_name = ? AND slot_code = ?", (class_name, slot_code))
        conn.execute("DELETE FROM room_tokens WHERE class_name = ? AND slot_code = ?", (class_name, slot_code))
        conn.commit()

    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
                                   
