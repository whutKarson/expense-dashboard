#!/usr/bin/env python3
"""本地消费看板：单文件后端，只依赖 Python 标准库（兼容 Python 3.9+）。

启动：python3 server.py        然后打开 http://127.0.0.1:8765
数据：data/expenses.db（SQLite） + data/attachments/YYYY/MM/<uuid>.<ext>
备份：停止程序后复制整个 data/ 目录。

API 与 DESIGN.md 第 5 节一致，唯一区别：附件用"原始字节 + ?name="上传，
而不是 multipart（这样不需要第三方库）。

小票识别（OCR）：POST /api/ocr 由 tools/ocr.swift 调用 macOS 自带的 Vision 完成，
首次使用时自动编译；识别出的文字由 ocr_extract.py 提取日期、金额、商家。
"""
import json
import mimetypes
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unicodedata
import uuid
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import exporter
from ocr_extract import extract_fields

HOST = "127.0.0.1"
PORT = int(os.environ.get("EXPENSE_PORT", "8765"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.environ.get("EXPENSE_DATA_DIR") or os.path.join(BASE_DIR, "data")
ATT_DIR = os.path.join(DATA_DIR, "attachments")
DB_PATH = os.path.join(DATA_DIR, "expenses.db")
TOOLS_DIR = os.path.join(BASE_DIR, "tools")
OCR_SRC = os.path.join(TOOLS_DIR, "ocr.swift")
OCR_BIN = os.path.join(TOOLS_DIR, "bin", "ocr")
OCR_CMD_OVERRIDE = os.environ.get("EXPENSE_OCR_CMD")   # 测试用：替换识别程序

CATEGORIES = ("HOTEL", "MEAL", "TRANSPORT", "OTHER")
# 凭证文件命名用的类别文字；想用中文可改成 {"HOTEL": "酒店", "MEAL": "餐饮", "TRANSPORT": "交通", "OTHER": "其他"}
FILE_CATEGORY_LABEL = {"HOTEL": "Hotel", "MEAL": "Meal", "TRANSPORT": "Transport", "OTHER": "Other"}
MAX_FILE = 10 * 1024 * 1024
MAX_JSON = 1024 * 1024
EXT_BY_MIME = {"image/png": "png", "image/jpeg": "jpg", "application/pdf": "pdf"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS expense (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  spent_on      TEXT    NOT NULL,              -- YYYY-MM-DD
  category      TEXT    NOT NULL,
  sub_category  TEXT,
  amount_minor  INTEGER NOT NULL,              -- 以"分"存储
  currency      TEXT    NOT NULL DEFAULT 'MXN',
  merchant      TEXT,
  note          TEXT,
  created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_expense_spent_on ON expense (spent_on);
CREATE INDEX IF NOT EXISTS idx_expense_cat_date ON expense (category, spent_on);
CREATE TABLE IF NOT EXISTS attachment (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  expense_id    INTEGER NOT NULL REFERENCES expense (id) ON DELETE CASCADE,
  original_name TEXT    NOT NULL,
  stored_path   TEXT    NOT NULL,              -- 相对 data/attachments/
  mime_type     TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL,
  created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachment_expense ON attachment (expense_id);
CREATE TABLE IF NOT EXISTS export_template (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT    NOT NULL UNIQUE,
  config        TEXT    NOT NULL,              -- JSON，见 exporter.py
  created_at    TEXT    NOT NULL,
  updated_at    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS app_setting (
  key           TEXT PRIMARY KEY,
  value         TEXT
);
"""

_lock = threading.Lock()
_conn = None


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_db():
    global _conn
    os.makedirs(ATT_DIR, exist_ok=True)
    _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA foreign_keys = ON")
    _conn.executescript(SCHEMA)
    _conn.commit()


# ---------- 校验 ----------
def parse_date(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ApiError(400, "INVALID_DATE", "%s 必须是 YYYY-MM-DD" % field)
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, "INVALID_DATE", "%s 不是有效日期" % field)
    return value


def clean_text(value, field, limit):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_FIELD", "%s 必须是文本" % field)
    value = value.strip()
    if len(value) > limit:
        raise ApiError(400, "INVALID_FIELD", "%s 不能超过 %d 个字符" % (field, limit))
    return value or None


def validate_expense(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_BODY", "请求体必须是 JSON 对象")
    amount = body.get("amountMinor")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0 or amount > 10 ** 12:
        raise ApiError(400, "INVALID_AMOUNT", "amountMinor 必须是大于 0 的整数（单位：分）")
    category = body.get("category")
    if category not in CATEGORIES:
        raise ApiError(400, "INVALID_CATEGORY", "category 必须是 %s 之一" % " / ".join(CATEGORIES))
    currency = body.get("currency") or "MXN"
    if currency != "MXN":
        raise ApiError(400, "INVALID_CURRENCY", "v1 只支持 MXN")
    return {
        "spent_on": parse_date(body.get("spentOn"), "spentOn"),
        "category": category,
        "sub_category": clean_text(body.get("subCategory"), "subCategory", 60),
        "amount_minor": amount,
        "currency": currency,
        "merchant": clean_text(body.get("merchant"), "merchant", 120),
        "note": clean_text(body.get("note"), "note", 1000),
    }


def sniff_mime(data):
    """按文件内容判断类型，不信任扩展名和 Content-Type。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:1024].lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"%PDF-"):
        return "application/pdf"
    return None


# ---------- 行 -> JSON ----------
def expense_json(row, attachments=None):
    out = {
        "id": row["id"],
        "spentOn": row["spent_on"],
        "category": row["category"],
        "subCategory": row["sub_category"],
        "amountMinor": row["amount_minor"],
        "currency": row["currency"],
        "merchant": row["merchant"],
        "note": row["note"],
        "createdAt": row["created_at"],
    }
    if "attachment_count" in row.keys():
        out["attachmentCount"] = row["attachment_count"]
    if attachments is not None:
        out["attachments"] = [attachment_json(a) for a in attachments]
        out["attachmentCount"] = len(attachments)
    return out


def attachment_json(row):
    return {
        "id": row["id"],
        "expenseId": row["expense_id"],
        "originalName": row["original_name"],
        "fileName": os.path.basename(row["stored_path"]),
        "mimeType": row["mime_type"],
        "sizeBytes": row["size_bytes"],
        "createdAt": row["created_at"],
        "url": "/api/attachments/%d" % row["id"],
    }


def remove_files_if_unused(paths):
    """多条记录可以共用同一个凭证文件；只有没有任何附件行再引用它时才删除文件。调用时不要持有 _lock。"""
    for p in set(paths):
        with _lock:
            still = _conn.execute("SELECT 1 FROM attachment WHERE stored_path = ? LIMIT 1", (p,)).fetchone()
        if not still:
            remove_file(p)


def remove_file(stored_path):
    full = os.path.normpath(os.path.join(ATT_DIR, stored_path))
    if not full.startswith(os.path.normpath(ATT_DIR) + os.sep):
        return
    try:
        os.remove(full)
    except FileNotFoundError:
        pass
    except OSError as err:
        print("警告：附件文件删除失败 %s: %s" % (full, err), file=sys.stderr)


# ---------- 凭证文件命名 ----------
# 文件按消费日期归档并重命名，例如：
#   data/attachments/2026/11/2026-11-20_Transport_Uber_125.53.pdf
#   data/attachments/2026/11/2026-11-13~11-19_Hotel_Courtyard-by-Marriott-Toluca-Airport_14988.40.pdf （多条记录共用）
# 同名时追加 _2、_3。记录的日期、类别、商家、金额改动后会自动重命名；数据库只存相对路径。
def _name_part(text, limit=40):
    """把商家名等转成安全的文件名片段：只保留文字、数字、- 和 &，空白变成 -。"""
    s = unicodedata.normalize("NFC", text or "")
    s = re.sub(r"[^\w\s&-]", " ", s)                 # \w 支持中文和带重音字母
    s = re.sub(r"[\s_]+", "-", s.strip())
    s = re.sub(r"-{2,}", "-", s).strip("-.")
    return s[:limit].rstrip("-.")


def _desired_location(stored_path):
    """根据引用这个文件的所有记录，算出 (相对目录, 文件名主干)；没有记录引用时返回 None。调用方持有 _lock。"""
    rows = _conn.execute(
        "SELECT e.spent_on, e.category, e.merchant, e.sub_category, e.amount_minor FROM attachment a "
        "JOIN expense e ON e.id = a.expense_id WHERE a.stored_path = ? ORDER BY e.spent_on, e.id", (stored_path,)).fetchall()
    if not rows:
        return None
    first, last = rows[0]["spent_on"], rows[-1]["spent_on"]
    if first == last:
        date_part = first
    else:
        date_part = "%s~%s" % (first, last[5:] if last[:4] == first[:4] else last)
    cats = {r["category"] for r in rows}
    cat = FILE_CATEGORY_LABEL.get(cats.pop(), "Other") if len(cats) == 1 else "Mixed"
    who = next((r["merchant"] for r in rows if r["merchant"]), None) or next((r["sub_category"] for r in rows if r["sub_category"]), "")
    amount = "%.2f" % (sum(r["amount_minor"] for r in rows) / 100.0)
    base = "_".join(p for p in (date_part, cat, _name_part(who), amount) if p)
    return "%s/%s" % (first[:4], first[5:7]), base


def organize_file(stored_path):
    """把一个凭证文件移动 / 重命名到规范位置，并更新所有引用它的附件行。返回新的相对路径。"""
    with _lock:
        loc = _desired_location(stored_path)
        if loc is None:
            return stored_path
        rel_dir, base = loc
        ext = os.path.splitext(stored_path)[1].lower()
        cur_dir, cur_name = os.path.split(stored_path)
        cur_stem = os.path.splitext(cur_name)[0]
        if cur_dir == rel_dir and re.fullmatch(re.escape(base) + r"(_\d+)?", cur_stem):
            return stored_path                       # 已经是规范名称
        root = os.path.normpath(ATT_DIR)
        src = os.path.normpath(os.path.join(root, stored_path))
        if not os.path.isfile(src):
            return stored_path
        n = 1
        while True:
            name = base + ("" if n == 1 else "_%d" % n) + ext
            rel = "%s/%s" % (rel_dir, name)
            dst = os.path.normpath(os.path.join(root, rel))
            taken = os.path.exists(dst) or _conn.execute(
                "SELECT 1 FROM attachment WHERE stored_path = ? LIMIT 1", (rel,)).fetchone()
            if not taken:
                break
            n += 1
        if not dst.startswith(root + os.sep):
            return stored_path
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
        try:
            _conn.execute("UPDATE attachment SET stored_path = ? WHERE stored_path = ?", (rel, stored_path))
            _conn.commit()
        except Exception:
            _conn.rollback()
            os.rename(dst, src)                      # 写库失败：文件改回原名
            raise
        old_dir = os.path.dirname(src)
        while old_dir != root and old_dir.startswith(root + os.sep):   # 清理变空的旧月份目录
            try:
                os.rmdir(old_dir)
            except OSError:
                break
            old_dir = os.path.dirname(old_dir)
        return rel


def organize_files(paths):
    for p in dict.fromkeys(paths):
        try:
            organize_file(p)
        except OSError as err:
            print("警告：凭证文件重命名失败 %s: %s" % (p, err), file=sys.stderr)


def seed_templates():
    """首次启动时写入预置的可编辑导出模板（每个只写一次；用户删掉后不会再出现）。
    若数据库里的模板仍是旧版预置配置（用户没改过），升级为新版配置。"""
    with _lock:
        for t in exporter.SEED_TEMPLATES:
            cfg = exporter.validate_config(t["config"])
            row = _conn.execute("SELECT id, config FROM export_template WHERE name = ?", (t["name"],)).fetchone()
            if row is not None:
                current = json.loads(row["config"])
                if any(current == exporter.validate_config(old) for old in t.get("replaces", [])):
                    _conn.execute("UPDATE export_template SET config = ?, updated_at = ? WHERE id = ?",
                                  (json.dumps(cfg, ensure_ascii=False), now_iso(), row["id"]))
                    print("已更新预置导出模板「%s」。" % t["name"])
            key = "seeded_template:" + t["name"]
            if _conn.execute("SELECT 1 FROM app_setting WHERE key = ?", (key,)).fetchone():
                continue
            if row is None:
                _conn.execute("INSERT INTO export_template (name, config, created_at, updated_at) VALUES (?, ?, ?, ?)",
                              (t["name"], json.dumps(cfg, ensure_ascii=False), now_iso(), now_iso()))
            _conn.execute("INSERT INTO app_setting (key, value) VALUES (?, ?)", (key, now_iso()))
        _conn.commit()


def organize_all():
    """启动时把旧的随机文件名（uuid）整理成规范名称。"""
    with _lock:
        paths = [r[0] for r in _conn.execute("SELECT DISTINCT stored_path FROM attachment")]
    before = set(paths)
    organize_files(paths)
    with _lock:
        after = {r[0] for r in _conn.execute("SELECT DISTINCT stored_path FROM attachment")}
    changed = len(after - before)
    if changed:
        print("已按日期 / 类别整理 %d 个凭证文件。" % changed)


# ---------- 业务 ----------
def get_expense_row(expense_id):
    row = _conn.execute("SELECT * FROM expense WHERE id = ?", (expense_id,)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "消费记录 %d 不存在" % expense_id)
    return row


def list_expenses(q):
    where, args = [], []
    if q.get("from"):
        where.append("e.spent_on >= ?")
        args.append(parse_date(q["from"], "from"))
    if q.get("to"):
        where.append("e.spent_on <= ?")
        args.append(parse_date(q["to"], "to"))
    if q.get("category"):
        if q["category"] not in CATEGORIES:
            raise ApiError(400, "INVALID_CATEGORY", "category 无效")
        where.append("e.category = ?")
        args.append(q["category"])
    sql = (
        "SELECT e.*, (SELECT COUNT(*) FROM attachment a WHERE a.expense_id = e.id) AS attachment_count "
        "FROM expense e %s ORDER BY e.spent_on DESC, e.id DESC" % ("WHERE " + " AND ".join(where) if where else "")
    )
    with _lock:
        return [expense_json(r) for r in _conn.execute(sql, args).fetchall()]


def get_expense(expense_id):
    with _lock:
        row = get_expense_row(expense_id)
        atts = _conn.execute("SELECT * FROM attachment WHERE expense_id = ? ORDER BY id", (expense_id,)).fetchall()
        return expense_json(row, atts)


def create_expense(body):
    v = validate_expense(body)
    with _lock:
        cur = _conn.execute(
            "INSERT INTO expense (spent_on, category, sub_category, amount_minor, currency, merchant, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (v["spent_on"], v["category"], v["sub_category"], v["amount_minor"], v["currency"], v["merchant"], v["note"], now_iso()),
        )
        _conn.commit()
        new_id = cur.lastrowid
    return get_expense(new_id)


def update_expense(expense_id, body):
    v = validate_expense(body)
    with _lock:
        get_expense_row(expense_id)
        _conn.execute(
            "UPDATE expense SET spent_on = ?, category = ?, sub_category = ?, amount_minor = ?, currency = ?, merchant = ?, note = ? WHERE id = ?",
            (v["spent_on"], v["category"], v["sub_category"], v["amount_minor"], v["currency"], v["merchant"], v["note"], expense_id),
        )
        _conn.commit()
        paths = [r[0] for r in _conn.execute("SELECT stored_path FROM attachment WHERE expense_id = ?", (expense_id,))]
    organize_files(paths)          # 日期 / 类别 / 商家 / 金额变了，凭证文件名跟着改
    return get_expense(expense_id)


def delete_expense(expense_id):
    with _lock:
        get_expense_row(expense_id)
        paths = [r["stored_path"] for r in _conn.execute("SELECT stored_path FROM attachment WHERE expense_id = ?", (expense_id,))]
        _conn.execute("DELETE FROM attachment WHERE expense_id = ?", (expense_id,))
        _conn.execute("DELETE FROM expense WHERE id = ?", (expense_id,))
        _conn.commit()
    remove_files_if_unused(paths)
    organize_files(paths)          # 仍被其他记录共用的文件，按剩下的记录重新命名


def add_attachment(expense_id, name, data):
    if not data:
        raise ApiError(400, "EMPTY_FILE", "文件是空的")
    if len(data) > MAX_FILE:
        raise ApiError(413, "FILE_TOO_LARGE", "单个文件不能超过 10MB")
    mime = sniff_mime(data)
    if mime is None:
        raise ApiError(415, "UNSUPPORTED_TYPE", "只支持 png / jpg / pdf")
    name = os.path.basename((name or "").replace("\\", "/")).strip()[:200] or ("attachment." + EXT_BY_MIME[mime])
    with _lock:
        get_expense_row(expense_id)
    today = date.today()
    rel = "%04d/%02d/%s.%s" % (today.year, today.month, uuid.uuid4().hex, EXT_BY_MIME[mime])
    full = os.path.join(ATT_DIR, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    # 先落盘再写库；写库失败则删除已落盘文件
    with open(full, "wb") as f:
        f.write(data)
    try:
        with _lock:
            cur = _conn.execute(
                "INSERT INTO attachment (expense_id, original_name, stored_path, mime_type, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (expense_id, name, rel, mime, len(data), now_iso()),
            )
            _conn.commit()
            att_id = cur.lastrowid
    except Exception:
        with _lock:
            _conn.rollback()
        remove_file(rel)
        raise
    organize_files([rel])
    return attachment_json(get_attachment_row(att_id))


def get_attachment_row(att_id):
    with _lock:
        row = _conn.execute("SELECT * FROM attachment WHERE id = ?", (att_id,)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "附件 %d 不存在" % att_id)
    return row


def delete_attachment(att_id):
    row = get_attachment_row(att_id)
    with _lock:
        _conn.execute("DELETE FROM attachment WHERE id = ?", (att_id,))
        _conn.commit()
    remove_files_if_unused([row["stored_path"]])
    organize_files([row["stored_path"]])


def reveal_attachment(att_id):
    """在 Finder 中显示凭证文件（仅 macOS）。"""
    row = get_attachment_row(att_id)
    full = os.path.normpath(os.path.join(ATT_DIR, row["stored_path"]))
    if not full.startswith(os.path.normpath(ATT_DIR) + os.sep) or not os.path.isfile(full):
        raise ApiError(404, "FILE_MISSING", "附件文件已不在磁盘上")
    if sys.platform != "darwin":
        raise ApiError(501, "UNSUPPORTED", "只有 macOS 支持在 Finder 中显示")
    subprocess.run(["open", "-R", full], timeout=10)
    return {"path": full}


def link_attachment(att_id, body):
    """把已上传的凭证同时挂到其他记录上（同一个文件，不复制）。用于酒店账单按晚拆分。"""
    ids = body.get("expenseIds") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids or len(ids) > 400 or \
            not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ApiError(400, "INVALID_BODY", "expenseIds 必须是非空整数数组")
    row = get_attachment_row(att_id)
    out = []
    with _lock:
        for eid in dict.fromkeys(ids):
            get_expense_row(eid)
        for eid in dict.fromkeys(ids):
            if eid == row["expense_id"]:
                continue
            cur = _conn.execute(
                "INSERT INTO attachment (expense_id, original_name, stored_path, mime_type, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (eid, row["original_name"], row["stored_path"], row["mime_type"], row["size_bytes"], now_iso()),
            )
            out.append(cur.lastrowid)
        _conn.commit()
    organize_files([row["stored_path"]])     # 共用后按日期范围重新命名
    with _lock:
        rows = [_conn.execute("SELECT * FROM attachment WHERE id = ?", (i,)).fetchone() for i in out]
    return [attachment_json(r) for r in rows]


def stats_daily(q):
    if not q.get("from") or not q.get("to"):
        raise ApiError(400, "MISSING_PARAM", "需要 from 和 to（YYYY-MM-DD）")
    f, t = parse_date(q["from"], "from"), parse_date(q["to"], "to")
    with _lock:
        rows = _conn.execute(
            "SELECT spent_on, category, SUM(amount_minor) AS total, COUNT(*) AS n FROM expense "
            "WHERE spent_on BETWEEN ? AND ? GROUP BY spent_on, category ORDER BY spent_on, category",
            (f, t),
        ).fetchall()
    days = {}
    for r in rows:
        d = days.setdefault(r["spent_on"], {"date": r["spent_on"], "totalMinor": 0, "byCategory": {}})
        d["byCategory"][r["category"]] = r["total"]
        d["totalMinor"] += r["total"]
    return {"from": f, "to": t, "days": list(days.values())}


def stats_summary(q):
    month = q.get("month") or date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise ApiError(400, "INVALID_MONTH", "month 必须是 YYYY-MM")
    year, mon = int(month[:4]), int(month[5:])
    days_in_month = (date(year + (mon == 12), mon % 12 + 1, 1) - date(year, mon, 1)).days
    today = date.today()
    # 当月按"已过去的天数"算日均，其余月份按整月天数
    day_count = today.day if (today.year, today.month) == (year, mon) else days_in_month
    with _lock:
        rows = _conn.execute(
            "SELECT category, SUM(amount_minor) AS total, COUNT(*) AS n FROM expense WHERE spent_on LIKE ? GROUP BY category",
            (month + "-%",),
        ).fetchall()
        today_total = _conn.execute(
            "SELECT COALESCE(SUM(amount_minor), 0) FROM expense WHERE spent_on = ?", (today.isoformat(),)
        ).fetchone()[0]
    total = sum(r["total"] for r in rows)
    cats = [
        {"category": r["category"], "totalMinor": r["total"], "count": r["n"], "percent": round(r["total"] * 100.0 / total, 1) if total else 0}
        for r in sorted(rows, key=lambda r: -r["total"])
    ]
    return {
        "month": month,
        "currency": "MXN",
        "totalMinor": total,
        "count": sum(r["n"] for r in rows),
        "dayCount": day_count,
        "dailyAverageMinor": round(total / day_count) if day_count else 0,
        "todayMinor": today_total,
        "byCategory": cats,
    }


# ---------- CSV 导出（模板） ----------
def template_json(row):
    return {"id": row["id"], "name": row["name"], "builtin": False, "config": json.loads(row["config"]),
            "updatedAt": row["updated_at"]}


def list_templates():
    with _lock:
        rows = _conn.execute("SELECT * FROM export_template ORDER BY name COLLATE NOCASE").fetchall()
    return exporter.BUILTIN_TEMPLATES + [template_json(r) for r in rows]


def get_template(tid):
    for t in exporter.BUILTIN_TEMPLATES:
        if str(t["id"]) == str(tid):
            return t
    if not re.fullmatch(r"\d+", str(tid)):
        raise ApiError(404, "NOT_FOUND", "导出模板不存在")
    with _lock:
        row = _conn.execute("SELECT * FROM export_template WHERE id = ?", (int(tid),)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "导出模板 %s 不存在" % tid)
    return template_json(row)


def _validate_template_body(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_BODY", "请求体必须是 JSON 对象")
    name = clean_text(body.get("name"), "name", 60)
    if not name:
        raise ApiError(400, "INVALID_FIELD", "请填写模板名称")
    if any(name == t["name"] for t in exporter.BUILTIN_TEMPLATES):
        raise ApiError(409, "DUPLICATE_NAME", "不能和内置模板同名")
    try:
        cfg = exporter.validate_config(body.get("config"))
    except ValueError as e:
        raise ApiError(400, "INVALID_TEMPLATE", str(e))
    return name, cfg


def save_template(tid, body):
    name, cfg = _validate_template_body(body)
    now = now_iso()
    try:
        with _lock:
            if tid is None:
                cur = _conn.execute("INSERT INTO export_template (name, config, created_at, updated_at) VALUES (?, ?, ?, ?)",
                                    (name, json.dumps(cfg, ensure_ascii=False), now, now))
                tid = cur.lastrowid
            else:
                cur = _conn.execute("UPDATE export_template SET name = ?, config = ?, updated_at = ? WHERE id = ?",
                                    (name, json.dumps(cfg, ensure_ascii=False), now, tid))
                if cur.rowcount == 0:
                    raise ApiError(404, "NOT_FOUND", "导出模板 %s 不存在" % tid)
            _conn.commit()
    except sqlite3.IntegrityError:
        with _lock:
            _conn.rollback()
        raise ApiError(409, "DUPLICATE_NAME", "已有同名模板：%s" % name)
    return get_template(tid)


def delete_template(tid):
    with _lock:
        cur = _conn.execute("DELETE FROM export_template WHERE id = ?", (tid,))
        _conn.commit()
    if cur.rowcount == 0:
        raise ApiError(404, "NOT_FOUND", "导出模板 %s 不存在" % tid)


def export_rows(q):
    """按 from/to（或 month）和 category 取记录，返回 (范围标签, 行列表)。"""
    if q.get("from") or q.get("to"):
        if not q.get("from") or not q.get("to"):
            raise ApiError(400, "MISSING_PARAM", "from 和 to 需要同时提供")
        f, t = parse_date(q["from"], "from"), parse_date(q["to"], "to")
        if f > t:
            raise ApiError(400, "INVALID_RANGE", "开始日期不能晚于结束日期")
        label = "%s_%s" % (f, t)
    else:
        month = q.get("month") or date.today().strftime("%Y-%m")
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise ApiError(400, "INVALID_MONTH", "month 必须是 YYYY-MM")
        f, t, label = month + "-01", month + "-31", month
    where, args = ["e.spent_on BETWEEN ? AND ?"], [f, t]
    if q.get("category"):
        if q["category"] not in CATEGORIES:
            raise ApiError(400, "INVALID_CATEGORY", "category 无效")
        where.append("e.category = ?")
        args.append(q["category"])
    with _lock:
        rows = _conn.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM attachment a WHERE a.expense_id = e.id) AS attachment_count, "
            "(SELECT GROUP_CONCAT(original_name, '; ') FROM attachment a WHERE a.expense_id = e.id) AS attachment_names "
            "FROM expense e WHERE " + " AND ".join(where) + " ORDER BY e.spent_on, e.id", args).fetchall()
    return label, [dict(r) for r in rows]


def export_preview(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_BODY", "请求体必须是 JSON 对象")
    if body.get("config") is not None:
        try:
            cfg = exporter.validate_config(body["config"])
        except ValueError as e:
            raise ApiError(400, "INVALID_TEMPLATE", str(e))
    else:
        cfg = get_template(body.get("template") or "default")["config"]
    q = {k: body.get(k) for k in ("from", "to", "month", "category") if body.get(k)}
    _, rows = export_rows(q)
    rows = exporter.filter_rows(rows, cfg)
    header, data, count, total = exporter.build_table(rows, cfg)
    limit = 12
    shown = data[:limit]
    if cfg["totalRow"] and len(data) > limit:
        shown = data[:limit - 1] + [data[-1]]
    return {"header": header, "rows": shown, "count": count, "totalMinor": total,
            "truncated": len(data) > limit, "hasTotalRow": bool(cfg["totalRow"] and data)}


def export_csv(q):
    tpl = get_template(q.get("template") or "default")
    cfg = exporter.validate_config(tpl["config"])
    label, rows = export_rows(q)
    rows = exporter.filter_rows(rows, cfg)
    header, data, _, _ = exporter.build_table(rows, cfg)
    ascii_name = "expenses_%s_%s.csv" % (label, re.sub(r"[^A-Za-z0-9_-]+", "-", str(tpl["id"])))
    utf8_name = "%s_%s.csv" % (label, tpl["name"])
    return ascii_name, utf8_name, exporter.to_csv(header, data, cfg)


# ---------- 小票识别 ----------
_ocr_lock = threading.Lock()
_ocr_build_error = None


def ensure_ocr_tool():
    """返回识别程序的命令行；需要时先编译 tools/ocr.swift（只在第一次或源码变更后）。"""
    global _ocr_build_error
    if OCR_CMD_OVERRIDE:
        return shlex.split(OCR_CMD_OVERRIDE)
    if sys.platform != "darwin":
        raise ApiError(501, "OCR_UNAVAILABLE", "小票识别需要在 macOS 上运行")
    with _ocr_lock:
        if os.path.isfile(OCR_BIN) and os.path.getmtime(OCR_BIN) >= os.path.getmtime(OCR_SRC):
            return [OCR_BIN]
        if _ocr_build_error:
            raise ApiError(501, "OCR_UNAVAILABLE", _ocr_build_error)
        if shutil.which("xcrun"):
            cmd = ["xcrun", "swiftc"]
        elif shutil.which("swiftc"):
            cmd = ["swiftc"]
        else:
            _ocr_build_error = "没有找到 Swift 编译器。请在终端运行 xcode-select --install 安装命令行工具后重启看板"
            raise ApiError(501, "OCR_UNAVAILABLE", _ocr_build_error)
        os.makedirs(os.path.dirname(OCR_BIN), exist_ok=True)
        print("正在准备小票识别程序（只需一次，约半分钟）…", flush=True)
        try:
            res = subprocess.run(cmd + ["-O", OCR_SRC, "-o", OCR_BIN + ".tmp"],
                                 capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            raise ApiError(503, "OCR_BUILD_TIMEOUT", "准备识别程序超时，请稍后重试")
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip().splitlines()
            _ocr_build_error = "识别程序编译失败（可尝试运行 xcode-select --install 或更新命令行工具后重启看板）：" + \
                " / ".join(detail[-3:])[:500]
            print(_ocr_build_error, file=sys.stderr, flush=True)
            raise ApiError(501, "OCR_UNAVAILABLE", _ocr_build_error)
        os.replace(OCR_BIN + ".tmp", OCR_BIN)
        print("小票识别程序已就绪。", flush=True)
        return [OCR_BIN]


def warm_up_ocr():
    if OCR_CMD_OVERRIDE or sys.platform != "darwin":
        return

    def run():
        try:
            ensure_ocr_tool()
        except ApiError:
            pass
    threading.Thread(target=run, daemon=True).start()


def run_ocr(name, data):
    if not data:
        raise ApiError(400, "EMPTY_FILE", "文件是空的")
    if len(data) > MAX_FILE:
        raise ApiError(413, "FILE_TOO_LARGE", "单个文件不能超过 10MB")
    mime = sniff_mime(data)
    if mime is None:
        raise ApiError(415, "UNSUPPORTED_TYPE", "只支持 png / jpg / pdf")
    cmd = ensure_ocr_tool()
    tmp_dir = os.path.join(DATA_DIR, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix="." + EXT_BY_MIME[mime], dir=tmp_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            res = subprocess.run(cmd + [path], capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise ApiError(504, "OCR_TIMEOUT", "识别超时")
        if res.returncode != 0:
            msg = res.stderr.decode("utf-8", "replace").strip()[:300] or "识别程序异常退出"
            raise ApiError(422, "OCR_FAILED", msg)
        try:
            out = json.loads(res.stdout.decode("utf-8"))
        except ValueError:
            raise ApiError(500, "OCR_FAILED", "识别程序输出无法解析")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    text = out.get("text") or ""
    result = extract_fields(text)
    result.update({"source": out.get("source"), "text": text[:20000],
                   "fileName": os.path.basename((name or "").replace("\\", "/"))[:200]})
    return result


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    server_version = "ExpenseDashboard/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("EXPENSE_QUIET"):
            return
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    # -- 响应工具 --
    def send_bytes(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj):
        self.send_bytes(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def send_error_json(self, status, code, message):
        self.send_json(status, {"code": code, "message": message})

    def read_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "Content-Length 无效")
        if length > limit:
            self.close_connection = True
            raise ApiError(413, "FILE_TOO_LARGE" if limit == MAX_FILE else "BODY_TOO_LARGE", "请求体过大（上限 %d MB）" % max(1, limit // 1048576))
        return self.rfile.read(length) if length else b""

    def read_json(self):
        raw = self.read_body(MAX_JSON)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "INVALID_JSON", "请求体不是有效的 JSON")

    def check_local(self):
        """只接受发往本机地址、且来自本页面的请求（防 DNS rebinding 和跨站请求）。"""
        allowed = ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)
        if self.headers.get("Host", "") not in allowed:
            raise ApiError(403, "FORBIDDEN", "只允许通过 127.0.0.1 访问")
        origin = self.headers.get("Origin")
        if origin and origin not in tuple("http://" + a for a in allowed):
            raise ApiError(403, "FORBIDDEN", "不允许跨站请求")
        if self.command not in ("GET", "HEAD") and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            raise ApiError(403, "FORBIDDEN", "不允许跨站请求")

    # -- 路由 --
    def handle_any(self):
        try:
            self.check_local()
            url = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(url.query).items()}
            path = url.path
            if path.startswith("/api/"):
                self.route_api(path, q)
            elif self.command in ("GET", "HEAD"):
                self.serve_static(path)
            else:
                raise ApiError(405, "METHOD_NOT_ALLOWED", "不支持的方法")
        except ApiError as e:
            self.send_error_json(e.status, e.code, e.message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("内部错误: %r\n" % (e,))
            try:
                with _lock:
                    _conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            self.send_error_json(500, "INTERNAL_ERROR", "服务器内部错误：%s" % e)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_any

    def route_api(self, path, q):
        m = self.command
        if m == "HEAD":
            m = "GET"
        if path == "/api/health" and m == "GET":
            return self.send_json(200, {"app": "expense-dashboard", "status": "ok"})
        if path == "/api/expenses":
            if m == "GET":
                return self.send_json(200, list_expenses(q))
            if m == "POST":
                return self.send_json(201, create_expense(self.read_json()))
        hit = re.fullmatch(r"/api/expenses/(\d+)", path)
        if hit:
            eid = int(hit.group(1))
            if m == "GET":
                return self.send_json(200, get_expense(eid))
            if m == "PUT":
                return self.send_json(200, update_expense(eid, self.read_json()))
            if m == "DELETE":
                delete_expense(eid)
                return self.send_bytes(204, b"", "application/json")
        hit = re.fullmatch(r"/api/expenses/(\d+)/attachments", path)
        if hit and m == "POST":
            data = self.read_body(MAX_FILE)
            return self.send_json(201, add_attachment(int(hit.group(1)), q.get("name"), data))
        hit = re.fullmatch(r"/api/attachments/(\d+)/reveal", path)
        if hit and m == "POST":
            return self.send_json(200, reveal_attachment(int(hit.group(1))))
        hit = re.fullmatch(r"/api/attachments/(\d+)/link", path)
        if hit and m == "POST":
            return self.send_json(201, link_attachment(int(hit.group(1)), self.read_json()))
        hit = re.fullmatch(r"/api/attachments/(\d+)", path)
        if hit:
            aid = int(hit.group(1))
            if m == "GET":
                return self.serve_attachment(aid, q)
            if m == "DELETE":
                delete_attachment(aid)
                return self.send_bytes(204, b"", "application/json")
        if path == "/api/ocr" and m == "POST":
            data = self.read_body(MAX_FILE)
            return self.send_json(200, run_ocr(q.get("name"), data))
        if path == "/api/stats/daily" and m == "GET":
            return self.send_json(200, stats_daily(q))
        if path == "/api/stats/summary" and m == "GET":
            return self.send_json(200, stats_summary(q))
        if path == "/api/export.csv" and m == "GET":
            ascii_name, utf8_name, body = export_csv(q)
            return self.send_bytes(200, body, "text/csv; charset=utf-8", {
                "Content-Disposition": "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, quote(utf8_name))})
        if path == "/api/export/meta" and m == "GET":
            return self.send_json(200, exporter.meta())
        if path == "/api/export/preview" and m == "POST":
            return self.send_json(200, export_preview(self.read_json()))
        if path == "/api/export-templates":
            if m == "GET":
                return self.send_json(200, list_templates())
            if m == "POST":
                return self.send_json(201, save_template(None, self.read_json()))
        hit = re.fullmatch(r"/api/export-templates/(\d+)", path)
        if hit:
            tid = int(hit.group(1))
            if m == "GET":
                return self.send_json(200, get_template(tid))
            if m == "PUT":
                return self.send_json(200, save_template(tid, self.read_json()))
            if m == "DELETE":
                delete_template(tid)
                return self.send_bytes(204, b"", "application/json")
        raise ApiError(404, "NOT_FOUND", "接口不存在：%s %s" % (self.command, path))

    def serve_attachment(self, att_id, q):
        row = get_attachment_row(att_id)
        full = os.path.join(ATT_DIR, row["stored_path"])
        try:
            with open(full, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            raise ApiError(404, "FILE_MISSING", "附件文件已不在磁盘上")
        disp = "attachment" if q.get("download") else "inline"
        self.send_bytes(200, data, row["mime_type"], {
            "Content-Disposition": "%s; filename*=UTF-8''%s" % (disp, quote(os.path.basename(row["stored_path"]))),
        })

    def serve_static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.normpath(STATIC_DIR) + os.sep) or not os.path.isfile(full):
            raise ApiError(404, "NOT_FOUND", "页面不存在")
        with open(full, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self.send_bytes(200, data, ctype)


def main():
    init_db()
    seed_templates()
    organize_all()
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as err:
        print("无法监听 %s:%d：%s\n可能看板已经在运行，或旧版看板窗口还没关闭。" % (HOST, PORT, err), file=sys.stderr)
        sys.exit(1)
    httpd.daemon_threads = True
    warm_up_ocr()
    print("消费看板已启动：http://%s:%d" % (HOST, PORT))
    print("数据目录：%s" % DATA_DIR)
    print("按 Ctrl+C 或关闭窗口即停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
        _conn.close()


if __name__ == "__main__":
    main()
