"""端對端 API 測試：以暫存 SQLite 與上傳目錄執行。

執行：docker run --rm -v $PWD/api:/app -w /app <含 pytest 的映像> python -m pytest -q tests
"""
import io
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ["ADMIN_PASSWORD"] = "changeme123"
os.environ["DATABASE_PATH"] = os.path.join(_tmp, "test.sqlite3")
os.environ["UPLOAD_DIR"] = os.path.join(_tmp, "uploads")
os.environ.pop("SMTP_HOST", None)

from app import create_app  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


@pytest.fixture(scope="module")
def client():
    app = create_app()
    app.testing = True
    return app.test_client()


@pytest.fixture(scope="module")
def admin(client):
    res = client.post("/api/auth/login", json={"username": "admin", "password": "changeme123"})
    return {"Authorization": "Bearer " + res.get_json()["token"]}


def open_batch_id(client):
    return next(b["id"] for b in client.get("/api/batches").get_json()["batches"] if b["status"] == "open")


def register(client, id_number, **extra):
    data = {
        "batch_id": str(open_batch_id(client)), "name": "王小明", "id_number": id_number, "birth_date": "1990-05-12",
        "sex": "男", "phone": "0912-345-678", "email": "a@example.com", "district": "安樂區", "village": "樂一里",
        "address": "基隆市安樂區樂一里1號", "meal_pref": "葷食", "support_pref": "願意", "agree_consent": "true",
        "specialty": '["醫護或急救相關背景"]', "photo": (io.BytesIO(PNG), "p.png", "image/png"),
    }
    data.update(extra)
    return client.post("/api/registrations", data=data, content_type="multipart/form-data")


def test_public_endpoints(client):
    assert len(client.get("/api/public/villages").get_json()["districts"]["安樂區"]) == 25
    assert client.get("/api/public/sessions").status_code == 200
    assert client.get("/api/public/instructors").get_json()["instructors"]
    assert "material_key" not in client.get("/api/batches").get_json()["batches"][0]


def test_registration_rejects_wrong_village(client):
    res = register(client, "B123456789", village="仁壽里")
    assert res.status_code == 400


def test_registration_requires_keelung_and_register_window(client, admin):
    res = register(client, "C123456789", district="臺北市")
    assert res.status_code == 400 and "設籍基隆市" in res.get_json()["error"]

    batch_id = open_batch_id(client)
    batch = next(b for b in client.get("/api/batches").get_json()["batches"] if b["id"] == batch_id)
    client.patch(f"/api/batches/{batch_id}", json={"register_end": "2020-01-01"}, headers=admin)
    res = register(client, "C123456789")
    assert res.status_code == 400 and "非報名時間" in res.get_json()["error"]
    client.patch(f"/api/batches/{batch_id}", json={"register_end": batch["register_end"]}, headers=admin)


def test_registration_rejects_bad_birth_date(client):
    for bad in ("79-05-12", "0079-05-12", "1990-5-12", "1990-02-30", "2999-01-01", "x"):
        res = register(client, "F123456789", birth_date=bad)
        assert res.status_code == 400 and "出生年月日" in res.get_json()["error"], bad


def test_places_and_waitlist(client, admin):
    res = client.post("/api/batches", headers=admin, json={
        "name": "名額測試", "start_date": "2099-01-01", "end_date": "2099-01-02", "location": "x",
        "capacity": "2", "reserved": "1", "status": "open", "register_end": "2098-12-31", "auto_close": True})
    assert res.status_code == 201
    bid = res.get_json()["batch"]["id"]

    def row():
        return next(b for b in client.get("/api/batches/admin", headers=admin).get_json()["batches"] if b["id"] == bid)

    def patch(**kw):
        return client.patch(f"/api/batches/{bid}", json=kw, headers=admin)

    assert (row()["applied_count"], row()["remaining"]) == (0, 1)
    ids = ["G100000001", "G100000002", "G100000003"]
    for i in ids[:2]:
        assert register(client, i, batch_id=str(bid)).status_code == 201
    assert row()["status"] == "full" and row()["remaining"] == 1  # 待審核者不佔名額
    # 已額滿仍可登記，且維持審核中
    assert register(client, ids[2], batch_id=str(bid)).get_json()["status"] == "pending"

    regs = client.get(f"/api/registrations?batch_id={bid}", headers=admin).get_json()["registrations"]
    for r, status in zip(regs, ("approved", "approved", "waitlist")):
        assert client.patch(f"/api/registrations/{r['id']}", json={"status": status}, headers=admin).status_code == 200
    b = row()
    assert (b["applied_count"], b["reviewing_count"], b["approved_count"], b["waitlist_count"], b["remaining"]) == (3, 0, 2, 1, -1)
    assert patch(reserved=0).status_code == 200 and row()["remaining"] == 0

    for bad in ({"reserved": 3}, {"reserved": -1}, {"reserved": "x"}, {"capacity": 0}, {"capacity": None}):
        assert patch(**bad).status_code == 400, bad
    assert (row()["capacity"], row()["reserved"]) == (2, 0)

    # 保留名額僅後台可見
    public = next(b for b in client.get("/api/batches").get_json()["batches"] if b["id"] == bid)
    assert not {"reserved", "remaining", "approved_count", "waitlist_count"} & public.keys()
    assert client.get("/api/batches/admin").status_code == 401

    # 報名期間已過、未設截止日或已關閉時，額滿梯次不再受理
    for change in ({"register_end": "2020-01-01"}, {"register_end": None}, {"status": "closed", "register_end": "2098-12-31"}):
        patch(**change)
        assert register(client, "G100000004", batch_id=str(bid)).status_code == 400, change


def test_hidden_batch(client, admin):
    b = client.post("/api/batches", headers=admin, json={
        "name": "不公開測試", "start_date": "2099-02-01", "end_date": "2099-02-02", "location": "x",
        "capacity": 5, "status": "open"}).get_json()["batch"]
    bid = b["id"]
    assert b["hidden"] == 0
    tutor = client.get("/api/public/instructors").get_json()["instructors"][0]
    assert client.post("/api/admin/courses", headers=admin, json={
        "batch_id": bid, "session_date": "2099-02-01", "start_time": "09:00", "topic": "不公開課程",
        "instructor_id": tutor["id"], "hours": 1}).status_code == 201
    client.post("/api/admin/courses/photos", data={"batch_id": bid, "photo": (io.BytesIO(PNG), "x.png", "image/png")},
                headers=admin, content_type="multipart/form-data")
    client.post(f"/api/batches/{bid}/schedule", data={"file": (io.BytesIO(b"%PDF-1.4"), "a.pdf")}, headers=admin,
                content_type="multipart/form-data")
    photo = client.get(f"/api/public/photos?batch_id={bid}").get_json()["photos"][0]["id"]
    assert register(client, "H100000001", batch_id=str(bid)).status_code == 201
    files = (f"/api/public/photos/{photo}", f"/api/public/batches/{bid}/schedule")

    def visible():
        get = lambda u: client.get(u).get_json()  # noqa: E731
        return [
            any(x["id"] == bid for x in get("/api/batches")["batches"]),
            any(x["batch_id"] == bid for x in get("/api/public/sessions")["sessions"]),
            bool(get(f"/api/public/sessions?batch_id={bid}")["sessions"]),
            any(x["batch_id"] == bid for x in get("/api/public/photos")["photos"]),
            bool(get(f"/api/public/photos?batch_id={bid}")["photos"]),
            any("不公開課程" in i["topics"] for i in get("/api/public/instructors")["instructors"]),
            *(client.get(f).status_code == 200 for f in files),
        ]

    assert all(visible())
    assert client.patch(f"/api/batches/{bid}", json={"hidden": True}, headers=admin).get_json()["batch"]["hidden"] == 1
    assert not any(visible())
    assert register(client, "H100000002", batch_id=str(bid)).status_code == 400

    # 後台仍看得到；學員 token 不算後台；已報名者仍可查詢與登入
    assert any(x["id"] == bid for x in client.get("/api/batches/admin", headers=admin).get_json()["batches"])
    assert all(client.get(f, headers=admin).status_code == 200 for f in files)
    assert client.get("/api/registrations/lookup?id_number=H100000001&birth_date=1990-05-12").status_code == 200
    login = client.post("/api/me/login", json={"id_number": "H100000001", "birth_date": "1990-05-12", "phone": "0912345678"})
    assert login.status_code == 200
    student = {"Authorization": "Bearer " + login.get_json()["token"]}
    assert all(client.get(f, headers=student).status_code == 404 for f in files)

    client.patch(f"/api/batches/{bid}", json={"hidden": False, "status": "closed"}, headers=admin)
    assert all(visible())
    assert client.delete(f"/api/batches/{bid}/schedule", headers=admin).status_code == 204


def test_full_training_flow(client, admin):
    res = register(client, "A123456789")
    assert res.status_code == 201, res.get_json()
    reg_no = res.get_json()["reg_no"]
    reg = client.get(f"/api/registrations?q={reg_no}", headers=admin).get_json()["registrations"][0]
    assert reg["village"] == "樂一里"

    # 審核 → 正取
    assert client.patch(f"/api/registrations/{reg['id']}", json={"status": "approved"}, headers=admin).status_code == 200

    # 學員登入（手機格式不同仍可比對）
    res = client.post("/api/me/login", json={"id_number": "a123456789", "birth_date": "1990-05-12", "phone": "0912345678"})
    assert res.status_code == 200
    student = {"Authorization": "Bearer " + res.get_json()["token"]}
    assert client.post("/api/me/login", json={"id_number": "A123456789", "birth_date": "1990-05-12",
                                              "phone": "0900000000"}).status_code == 401
    # 學員 token 不可呼叫後台 API
    assert client.get("/api/registrations", headers=student).status_code == 403
    assert client.get("/api/me/overview", headers=admin).status_code == 403

    # 題庫 + 開放線上測驗
    client.post("/api/admin/quiz/questions", json={"qtype": "tf", "question": "Q1", "answer": "O"}, headers=admin)
    client.post("/api/admin/quiz/questions", json={"qtype": "choice", "question": "Q2", "options": ["a", "b", "c", "d"],
                                                   "answer": "D"}, headers=admin)
    batch_id = reg["batch_id"]
    client.patch(f"/api/batches/{batch_id}", json={"quiz_open": True, "survey_open": True}, headers=admin)

    ov = client.get("/api/me/overview", headers=student).get_json()
    mine = ov["registrations"][0]
    assert mine["quiz_available"] and mine["survey_available"] and mine["material_key"]
    quiz = client.get(f"/api/me/quiz/{reg['id']}", headers=student).get_json()
    assert all("answer" not in q for q in quiz["questions"])
    answers = {str(q["id"]): ("O" if q["qtype"] == "tf" else "D") for q in quiz["questions"]}
    assert client.post(f"/api/me/quiz/{reg['id']}", json={"answers": answers}, headers=student).get_json()["passed"]
    assert client.post(f"/api/me/quiz/{reg['id']}", json={"answers": answers}, headers=student).status_code == 409

    # 問卷
    qs = client.get("/api/me/survey").get_json()["questions"]
    ans = {}
    for q in qs:
        ans[q["id"]] = {"single": lambda q: q["options"][0], "multi": lambda q: [q["options"][0]],
                        "rating": lambda q: 5, "text": lambda q: ""}[q["type"]](q)
    assert client.post(f"/api/me/survey/{reg['id']}", json={"answers": ans}, headers=student).status_code == 201

    # 參訓證明：報到與術科結果未登錄前不開放
    mine = client.get("/api/me/overview", headers=student).get_json()["registrations"][0]
    assert mine["proof"] is None and mine["proof_missing"] == ["尚未登錄報到", "尚未登錄術科測驗結果"]

    # 報到、術科
    client.patch(f"/api/registrations/{reg['id']}/training", json={"checked_in": True, "practical_passed": False},
                 headers=admin)

    # 完訓即可下載（不論合格與否）；未設定期別時用梯次名稱
    def my_proof():
        return client.get("/api/me/overview", headers=student).get_json()["registrations"][0]
    proof = my_proof()["proof"]
    assert (proof["name"], proof["id_number"], proof["agency"]) == ("王小明", "A123456789", "基隆市消防局")
    assert proof["term"] == mine["batch_name"]
    for bad in ("abc", 0, -1, 1.5):
        assert client.patch(f"/api/batches/{batch_id}", json={"term_no": bad}, headers=admin).status_code == 400
    client.patch(f"/api/batches/{batch_id}", json={"term_no": "19"}, headers=admin)
    assert my_proof()["proof"]["term"] == "第19期"
    # 課程結束前不開放
    end_date = mine["end_date"]
    client.patch(f"/api/batches/{batch_id}", json={"end_date": "2999-01-01"}, headers=admin)
    assert my_proof()["proof"] is None and my_proof()["proof_missing"] == ["課程尚未結束"]
    client.patch(f"/api/batches/{batch_id}", json={"end_date": end_date, "term_no": None}, headers=admin)
    assert my_proof()["proof"]["term"] == mine["batch_name"]
    client.patch(f"/api/registrations/{reg['id']}/training", json={"practical_passed": True}, headers=admin)

    # 證照：申請中 → 已核發 → 列入防災士名冊
    cert = client.post("/api/admin/certs", json={"reg_no": reg_no}, headers=admin).get_json()["certificate"]
    assert cert["apply_status"] == "applying"
    client.patch(f"/api/admin/certs/{cert['id']}", json={"apply_status": "issued"}, headers=admin)
    members = client.get("/api/admin/members?q=王小明", headers=admin).get_json()
    assert members["total"] == 1 and members["members"][0]["support_willing"] == 1
    stats = client.get("/api/admin/members/stats", headers=admin).get_json()
    assert stats["by_village"][0]["village"] == "樂一里"
    assert len(client.get("/api/admin/certs/unclaimed", headers=admin).get_json()["certificates"]) == 1

    # 學員申請補發；參訓證明改為自行下載，不再受理申請
    for kind, code in (("reissue", 201), ("attendance_proof", 400)):
        assert client.post("/api/me/applications", json={"registration_id": reg["id"], "kind": kind},
                           headers=student).status_code == code
    apps = client.get("/api/admin/applications", headers=admin).get_json()["applications"]
    assert len(apps) == 1
    client.patch(f"/api/admin/applications/{apps[0]['id']}", json={"status": "done"}, headers=admin)

    # 通知（未設定 SMTP → 待發送）
    rec = client.get(f"/api/admin/notify/recipients?kind=approved&batch_id={batch_id}", headers=admin).get_json()
    ids = [r["registration_id"] for r in rec["recipients"]]
    res = client.post("/api/admin/notify/send", json={"channel": "sms", "category": "approved", "body": "{name} 正取",
                                                      "registration_ids": ids}, headers=admin).get_json()
    assert res["queued"] == len(ids)
    csv_text = client.get("/api/admin/notify/export.csv?channel=sms", headers=admin).get_data(as_text=True)
    assert "王小明 正取" in csv_text
    # 證照已核發未領取 → 證照領取提醒名單
    rec = client.get("/api/admin/notify/recipients?kind=cert_pickup_reminder", headers=admin).get_json()["recipients"]
    assert [r["registration_id"] for r in rec] == [reg["id"]]
    templates = client.get("/api/admin/notify/config", headers=admin).get_json()["templates"]
    for kind in ("course_reminder_3d", "needs_more_info_reminder", "cert_pickup_reminder", "cert_mailed"):
        assert kind in templates
        assert client.get(f"/api/admin/notify/recipients?kind={kind}", headers=admin).status_code == 200

    # 報表
    for path in ("registrations.xlsx", "roster.xlsx", "written.xlsx", "consent.xlsx", "survey.xlsx",
                 "roster-photos.zip", "practical.html", "consent.html", "summary.html", "registrations.html"):
        res = client.get(f"/api/admin/reports/{path}?batch_id={batch_id}", headers=admin)
        assert res.status_code == 200, path
    assert "王小明" in client.get(f"/api/admin/reports/registrations.html?batch_id={batch_id}",
                                  headers=admin).get_data(as_text=True)


def test_materials_and_photos(client, admin):
    batches = client.get("/api/batches/admin", headers=admin).get_json()["batches"]
    b = batches[0]
    client.post("/api/admin/courses/materials", data={"title": "講義", "visibility": "public", "batch_id": b["id"],
                                                      "file": (io.BytesIO(b"%PDF-1.4"), "a.pdf")},
                headers=admin, content_type="multipart/form-data")
    client.post("/api/admin/courses/materials", data={"title": "學員教材", "visibility": "enrolled", "batch_id": b["id"],
                                                      "file": (io.BytesIO(b"%PDF-1.4"), "b.pdf")},
                headers=admin, content_type="multipart/form-data")
    pub = client.get("/api/public/materials").get_json()
    assert pub == {"enrolled": [], "batch_name": None}  # 不對外提供講義
    enrolled = client.get(f"/api/public/materials?batch_id={b['id']}&key={b['material_key']}").get_json()["enrolled"]
    assert len(enrolled) == 2
    assert client.get(f"/api/public/materials/{enrolled[0]['id']}/download").status_code == 403
    # 先前設為公開的講義也不再提供
    from app.db import get_db
    conn = get_db()
    conn.execute("UPDATE course_materials SET visibility = 'public' WHERE id = ?", (enrolled[1]["id"],))
    conn.commit()
    conn.close()
    assert client.get(f"/api/public/materials/{enrolled[1]['id']}/download?key={b['material_key']}").status_code == 403
    assert client.get(f"/api/public/materials/{enrolled[0]['id']}/download?key={b['material_key']}").status_code == 200

    res = client.post("/api/admin/courses/photos", data={"batch_id": b["id"], "photo": (io.BytesIO(PNG), "x.png", "image/png")},
                      headers=admin, content_type="multipart/form-data")
    assert res.status_code == 201
    photo = client.get("/api/public/photos").get_json()["photos"][0]
    assert client.get(f"/api/public/photos/{photo['id']}").status_code == 200


def test_batch_details_and_schedule(client, admin):
    b = client.get("/api/batches/admin", headers=admin).get_json()["batches"][0]
    url = f"/api/batches/{b['id']}"

    def public():
        return next(x for x in client.get("/api/batches").get_json()["batches"] if x["id"] == b["id"])

    # 上課時段與報名資格
    assert client.patch(url, json={"class_start": "08:30", "class_end": "17:30", "eligibility": " 年滿 20 歲 "},
                        headers=admin).status_code == 200
    assert (public()["class_start"], public()["class_end"], public()["eligibility"]) == ("08:30", "17:30", "年滿 20 歲")
    for bad in ({"class_start": "25:00"}, {"class_end": "x"}, {"class_end": "08:00"}, {"class_start": "18:00"}):
        assert client.patch(url, json=bad, headers=admin).status_code == 400, bad
    client.patch(url, json={"eligibility": "", "class_end": None}, headers=admin)
    assert public()["eligibility"] is None and public()["class_end"] is None

    # 課表：依內容判斷格式，換檔時移除舊檔
    def upload(content, name, **kw):
        return client.post(f"{url}/schedule", data={"file": (io.BytesIO(content), name)},
                           content_type="multipart/form-data", **kw)
    folder = os.path.join(os.environ["UPLOAD_DIR"], "schedules")
    assert not public()["has_schedule"]
    assert client.get(f"/api/public/batches/{b['id']}/schedule").status_code == 404
    assert upload(b"%PDF-1.4 a", "課表.pdf").status_code == 401
    assert upload(b"<html><script>", "課表.pdf", headers=admin).status_code == 400
    assert upload(b"%PDF-1.4 a", "課表.pdf", headers=admin).status_code == 201
    assert upload(b"%PDF-1.4 b", "新課表.pdf", headers=admin).status_code == 201
    assert len(os.listdir(folder)) == 1 and public()["has_schedule"]
    res = client.get(f"/api/public/batches/{b['id']}/schedule")
    assert res.data == b"%PDF-1.4 b" and res.mimetype == "application/pdf"
    assert res.headers["Content-Disposition"].startswith("inline")
    assert "schedule_path" not in public()
    assert client.delete(f"{url}/schedule", headers=admin).status_code == 204
    assert os.listdir(folder) == [] and not public()["has_schedule"]
    assert client.post("/api/batches/9999/schedule", data={"file": (io.BytesIO(b"%PDF-1.4"), "a.pdf")}, headers=admin,
                       content_type="multipart/form-data").status_code == 404
    assert os.listdir(folder) == []


def test_member_import_official_template(client, admin):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["", "", "", "", "完訓日期(發證日期)", "", "", "", "", "出生日期"])
    ws.merge_cells("E1:G1")
    ws.merge_cells("J1:L1")
    ws.append(["*照片編號", "*證書編號", "*姓名", "*培訓計畫名稱", "*年(西元)", "*月", "*日", "*培訓單位", "*身分證字號",
               "*年(西元)", "*月", "*日", "*性別", "市內電話", "*行動電話", "*E-mail", "*所屬縣市", "*居住地址",
               "最高學歷", "服務單位", "職稱", "*參與防災工作意願"])
    ws.append([1, "C-001", "陳大文", "112年第1期", 2023, 5, 20, "基隆市消防局", "C123456789", 1970, 1, 2, "男", "",
               "0911111111", "c@example.com", "基隆市", "基隆市信義區孝忠里3號", "", "里辦公處", "", "有"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    res = client.post("/api/admin/members/import", data={"file": (buf, "hist.xlsx")}, headers=admin,
                      content_type="multipart/form-data").get_json()
    assert res["inserted"] == 1, res
    m = client.get("/api/admin/members?q=陳大文", headers=admin).get_json()["members"][0]
    assert (m["birth_date"], m["trained_on"], m["district"], m["village"], m["support_willing"]) == \
        ("1970-01-02", "2023-05-20", "信義區", "孝忠里", 1)


def test_member_import_city_roster(client, admin):
    """消防局年度名冊：意願欄位標題僅為「意願」，值為 有／無。"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["", "", "", "", "", "完訓日期(發證日期)", "", "", "", "", "出生日期"])
    ws.merge_cells("F1:H1")
    ws.merge_cells("K1:M1")
    ws.append(["上線", "意願", "證書編號", "姓名", "培訓計畫名稱", "年\n(西元)", "月", "日", "培訓單位", "身分證字號",
               "年\n(西元)", "月", "日", "性別", "居住地址"])
    for name, id_number, will in (("林有意", "D123456789", "有"), ("林無意", "E123456789", "無")):
        ws.append([1, will, "C-" + id_number, name, "115年第1期", 2026, 5, 20, "基隆市消防局", id_number,
                   1970, 1, 2, "男", "基隆市信義區孝忠里3號"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    res = client.post("/api/admin/members/import", data={"file": (buf, "city.xlsx")}, headers=admin,
                      content_type="multipart/form-data").get_json()
    assert res["inserted"] == 2, res
    for name, willing in (("林有意", 1), ("林無意", 0)):
        m = client.get(f"/api/admin/members?q={name}", headers=admin).get_json()["members"][0]
        assert (m["support_willing"], m["trained_on"], m["birth_date"]) == (willing, "2026-05-20", "1970-01-02")


def test_announcements(client, admin):
    client.post("/api/admin/announcements", json={"title": "未來公告", "published_at": "2999-01-01"}, headers=admin)
    client.post("/api/admin/announcements", json={"title": "今日公告", "category": "change"}, headers=admin)
    titles = [a["title"] for a in client.get("/api/public/announcements").get_json()["announcements"]]
    assert titles == ["今日公告"]
