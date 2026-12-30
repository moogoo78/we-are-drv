import json
import re
import secrets

from flask import Blueprint, g, jsonify, request

from ..auth import require_auth, require_role
from ..db import get_db
from ..files import remove_file, save_schedule
from ..log import log_action

batches_bp = Blueprint("batches", __name__)

EDITABLE_FIELDS = (
    "name", "start_date", "end_date", "location", "capacity", "register_start", "register_end",
    "status", "auto_close", "quiz_open", "survey_open", "term_no",
    "class_start", "class_end", "eligibility", "reserved", "hidden",
)
FLAG_FIELDS = ("auto_close", "quiz_open", "survey_open", "hidden")
ALLOWED_STATUS = {"upcoming", "open", "full", "closed"}


def parse_term_no(value):
    """期別（參訓證明「第 X 期」）：正整數，未填為 None。"""
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and 0 < int(text) < 10000):
        raise ValueError("期別請填正整數")
    return int(text)


def clean_details(data):
    """檢查並整理期別、上課時段與報名資格；格式錯誤時拋出 ValueError。"""
    out = {}
    if "term_no" in data:
        out["term_no"] = parse_term_no(data["term_no"])
    for k in ("class_start", "class_end"):
        if k in data:
            v = str(data[k] or "").strip()
            if v and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
                raise ValueError("上課時段格式錯誤，請填 時:分")
            out[k] = v or None
    if "eligibility" in data:
        out["eligibility"] = str(data["eligibility"] or "").strip()[:200] or None
    return out


def parse_places(data, capacity=None, reserved=0):
    """檢查名額與保留名額，回傳 (名額, 保留名額)；未提供者沿用傳入的現值。"""
    def number(value, minimum, message):
        text = str(value if value is not None else "").strip()
        if not (text.isascii() and text.isdigit() and minimum <= int(text) < 100000):
            raise ValueError(message)
        return int(text)

    if "capacity" in data:
        capacity = number(data["capacity"], 1, "名額請填正整數")
    if "reserved" in data:
        reserved = number(data["reserved"] or 0, 0, "保留名額請填 0 或正整數")
    if reserved > capacity:
        raise ValueError("保留名額不可超過名額")
    return capacity, reserved


def check_class_time(start, end):
    if start and end and end <= start:
        raise ValueError("下課時間須晚於上課時間")


@batches_bp.route("", methods=["GET"])
def list_batches():
    """前台梯次清單，不含設為不公開的梯次。"""
    conn = get_db()
    rows = conn.execute(
        """SELECT b.id, b.name, b.start_date, b.end_date, b.location, b.capacity, b.status,
                  b.register_start, b.register_end, b.auto_close, b.quiz_open, b.survey_open,
                  b.class_start, b.class_end, b.eligibility, b.schedule_path IS NOT NULL AS has_schedule,
                  (SELECT COUNT(*) FROM registrations r
                     WHERE r.batch_id = b.id AND r.status IN ('pending', 'approved')) AS registered_count
           FROM batches b
           WHERE b.hidden = 0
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
        details = clean_details(data)
        capacity, reserved = parse_places(data)
        check_class_time(details.get("class_start"), details.get("class_end"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    conn = get_db()
    cur = conn.execute(
        """INSERT INTO batches (name, start_date, end_date, location, capacity, register_start, register_end, status,
                                auto_close, material_key, term_no, class_start, class_end, eligibility, reserved, hidden)
           VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, 'upcoming'), ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            data["name"], data["start_date"], data["end_date"], data["location"], capacity,
            data.get("register_start") or None, data.get("register_end") or None, data.get("status") or None,
            1 if data.get("auto_close") in (True, 1, "1", "true", "on") else 0, secrets.token_urlsafe(12),
            *(details.get(k) for k in ("term_no", "class_start", "class_end", "eligibility")),
            reserved, 1 if data.get("hidden") in (True, 1, "1", "true", "on") else 0,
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
    try:
        fields.update(clean_details(data))
        if "capacity" in data or "reserved" in data:
            fields["capacity"], fields["reserved"] = parse_places(data, existing["capacity"], existing["reserved"])
        check_class_time(fields.get("class_start", existing["class_start"]), fields.get("class_end", existing["class_end"]))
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


def _replace_schedule(batch_id, new_path, new_name):
    """更新課表檔並移除舊檔；找不到梯次時回傳 None，否則回傳梯次名稱。"""
    conn = get_db()
    row = conn.execute("SELECT name, schedule_path FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if row:
        conn.execute("UPDATE batches SET schedule_path = ?, schedule_name = ? WHERE id = ?", (new_path, new_name, batch_id))
        conn.commit()
    conn.close()
    if not row:
        return None
    remove_file("schedules", row["schedule_path"])
    return row["name"]


@batches_bp.route("/<int:batch_id>/schedule", methods=["POST"])
@require_auth
@require_role("admin", "staff")
def upload_schedule(batch_id):
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "請選擇課表檔案"}), 400
    filename = save_schedule(file)
    if not filename:
        return jsonify({"error": "課表僅接受 PDF、JPG 或 PNG"}), 400
    name = _replace_schedule(batch_id, filename, file.filename)
    if name is None:
        remove_file("schedules", filename)
        return jsonify({"error": "找不到梯次"}), 404
    log_action(g.user["name"], "上傳課表", f"{name}：{file.filename}")
    return jsonify({"ok": True}), 201


@batches_bp.route("/<int:batch_id>/schedule", methods=["DELETE"])
@require_auth
@require_role("admin", "staff")
def delete_schedule(batch_id):
    name = _replace_schedule(batch_id, None, None)
    if name is None:
        return jsonify({"error": "找不到梯次"}), 404
    log_action(g.user["name"], "刪除課表", name)
    return "", 204


@batches_bp.route("/admin", methods=["GET"])
@require_auth
def list_batches_admin():
    """後台用梯次清單（含教材下載金鑰、保留名額與各狀態人數）。

    剩餘名額＝名額－保留名額－正取，可為負數（超收）；待審核者不佔名額。
    """
    conn = get_db()
    rows = conn.execute(
        """SELECT b.*,
                  COALESCE(c.reviewing, 0) AS reviewing_count,
                  COALESCE(c.approved, 0) AS approved_count,
                  COALESCE(c.waitlist, 0) AS waitlist_count,
                  COALESCE(c.reviewing + c.approved + c.waitlist, 0) AS applied_count,
                  b.capacity - b.reserved - COALESCE(c.approved, 0) AS remaining
           FROM batches b
           LEFT JOIN (SELECT batch_id,
                             SUM(status IN ('pending', 'needs_more_info')) AS reviewing,
                             SUM(status = 'approved') AS approved,
                             SUM(status = 'waitlist') AS waitlist
                      FROM registrations GROUP BY batch_id) c ON c.batch_id = b.id
           ORDER BY b.start_date DESC"""
    ).fetchall()
    conn.close()
    return jsonify({"batches": [dict(r) for r in rows]})
