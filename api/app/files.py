import os
import secrets
import time

UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "/app/uploads")

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png"}
MATERIAL_EXTS = {".pdf", ".doc", ".docx", ".odt", ".ppt", ".pptx", ".odp", ".xls", ".xlsx", ".ods", ".zip", ".jpg", ".png"}


def upload_path(subdir, filename=""):
    path = os.path.join(UPLOAD_DIR, subdir) if subdir else UPLOAD_DIR
    os.makedirs(path, exist_ok=True)
    return os.path.join(path, filename) if filename else path


def new_filename(ext):
    return f"{int(time.time() * 1000)}-{secrets.token_hex(4)}{ext}"


def save_image(file, subdir):
    """儲存 JPG/PNG 圖片，回傳檔名；格式不符回傳 None。"""
    ext = IMAGE_TYPES.get(file.mimetype)
    if not ext:
        return None
    filename = new_filename(ext)
    file.save(upload_path(subdir, filename))
    return filename


def save_material(file):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in MATERIAL_EXTS:
        return None
    filename = new_filename(ext)
    file.save(upload_path("materials", filename))
    return filename


def save_schedule(file):
    """課表檔：PDF 或圖片，民眾可直接在瀏覽器開啟。依檔案內容判斷格式，回傳檔名或 None。"""
    head = file.stream.read(8)
    file.stream.seek(0)
    ext = next((e for magic, e in ((b"%PDF-", ".pdf"), (b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"))
                if head.startswith(magic)), None)
    if not ext:
        return None
    filename = new_filename(ext)
    file.save(upload_path("schedules", filename))
    return filename


def remove_file(subdir, filename):
    if not filename:
        return
    try:
        os.remove(upload_path(subdir, filename))
    except FileNotFoundError:
        pass
