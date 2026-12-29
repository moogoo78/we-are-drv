import json
import secrets

from flask import Blueprint, g, jsonify, request

from ..auth import require_auth, require_role
from ..db import get_db
from ..log import log_action

batches_bp = Blueprint("batches", __name__)

EDITABLE_FIELDS = (
    "name", "start_date", "end_date", "location", "capacity", "register_start", "register_end",
    "status", "auto_close", "quiz_open", "survey_open", "term_no",
)
FLAG_FIELDS = ("auto_close", "quiz_open", "survey_open")
ALLOWED_STATUS = {"upcoming", "open", "full", "closed"}


def parse_term_no(value):
    """期別（參訓證明「第 X 期」）：正整數，未填為 None。"""
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and 0 < int(text) < 10000):
        raise ValueError("期別請填正整數")
    return int(text)


@batches_bp.route("", methods=["GET"])
def list_batches():
    conn = get_db()
    rows = conn.execute(
        """SELECT b.id, b.name, b.start_date, b.end_date, b.location, b.capacity, b.status,
                  b.register_start, b.register_end, b.auto_close, b.quiz_open, b.survey_open,
                  (SELECT COUNT(*) FROM registrations r
                     WHERE r.batch_id = b.id AND r.status IN ('pending', 'approved')) AS registered_count
           FROM batches b
           ORDER BY b.start_date DESC"""
    ).fetchall()
    conn.close()
    return jsonify({"batches": [dict(r) for r in rows]})


@batches_bp.route("", methods=["POST"])
@require_auth
@require_role("admin")
def create_batch():
    data = request.get_json(silent=True) or {}
    required = ["name", "start_date", "end_date", "location", "capacity"]
    if not all(data.get(f) for f in required):
        return jsonify({"error": "請填寫梯次名稱、日期、地點與名額"}), 400
    try:
        term_no = parse_term_no(data.get("term_no"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    conn = get_db()
    cur = conn.execute(
        """INSERT INTO batches (name, start_date, end_date, location, capacity, register_start, register_end, status,
                                auto_close, material_key, term_no)
           VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, 'upcoming'), ?, ?, ?)""",
        (
            data["name"], data["start_date"], data["end_date"], data["location"], data["capacity"],
            data.get("register_start") or None, data.get("register_end") or None, data.get("status") or None,
            1 if data.get("auto_close") in (True, 1, "1", "true", "on") else 0, secrets.token_urlsafe(12),
            term_no,
        ),
    )
    conn.commit()
    batch = conn.execute("SELECT * FROM batches WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    log_action(g.user["name"], "建立梯次", f'建立「{data["name"]}」')
    return jsonify({"batch": dict(batch)}), 201


@batches_bp.route("/<int:batch_id>", methods=["PATCH"])
@require_auth
@require_role("admin")
def update_batch(batch_id):
    data = request.get_json(silent=True) or {}
    conn = get_db()
    existing = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "找不到梯次"}), 404

    if "status" in data and data["status"] not in ALLOWED_STATUS:
        conn.close()
        return jsonify({"error": "無效的梯次狀態"}), 400
    fields = {k: data[k] for k in EDITABLE_FIELDS if k in data}
    if "term_no" in fields:
        try:
            fields["term_no"] = parse_term_no(fields["term_no"])
        except ValueError as e:
            conn.close()
            return jsonify({"error": str(e)}), 400
    for k in FLAG_FIELDS:
        if k in fields:
            fields[k] = 1 if fields[k] in (True, 1, "1", "true", "on") else 0
    if fields:
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE batches SET {set_clause} WHERE id = ?", (*fields.values(), batch_id))
        conn.commit()
    batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    conn.close()
    log_action(g.user["name"], "更新梯次", f"梯次 #{batch_id} → {json.dumps(data, ensure_ascii=False)}")
    return jsonify({"batch": dict(batch)})


@batches_bp.route("/admin", methods=["GET"])
@require_auth
def list_batches_admin():
    """後台用梯次清單（含教材下載金鑰）。"""
    conn = get_db()
    rows = conn.execute(
        """SELECT b.*,
                  (SELECT COUNT(*) FROM registrations r
                     WHERE r.batch_id = b.id AND r.status IN ('pending', 'approved')) AS registered_count
           FROM batches b ORDER BY b.start_date DESC"""
    ).fetchall()
    conn.close()
    return jsonify({"batches": [dict(r) for r in rows]})
