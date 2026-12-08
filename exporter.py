"""按模板生成 CSV。只依赖 Python 标准库。

模板（config）示例：
{
  "columns": [
    {"field": "date", "header": "Fecha"},
    {"field": "constant", "header": "Empleado", "value": "Karson"},
    {"field": "amount", "header": "Importe"}
  ],
  "dateFormat": "DD/MM/YYYY",      # 见 DATE_FORMATS
  "language": "es",                # 类别 / 星期 / 合计 的文字：zh / en / es / code
  "amountFormat": "plain",         # plain 1234.56 / comma 1234,56 / currency $1,234.56
  "delimiter": ",",                # , / ; / tab
  "dayFilter": "all",              # all / weekday / weekend
  "sort": "asc",                   # asc / desc（按日期）
  "header": true,                  # 是否输出表头行
  "totalRow": false,               # 末尾是否加合计行
  "bom": true                      # UTF-8 BOM，Excel 直接打开不乱码
}
"""
import csv
import io
from datetime import date

FIELDS = [
    ("date", "日期"),
    ("weekday", "星期"),
    ("day_type", "工作日/周末"),
    ("category", "类别"),
    ("summary", "摘要（类别 - 商家）"),
    ("sub_category", "子类别"),
    ("merchant", "商家"),
    ("amount", "金额"),
    ("amount_minor", "金额（分）"),
    ("currency", "币种"),
    ("note", "备注"),
    ("attachment_count", "凭证数"),
    ("receipt_missing", "缺少凭证（是/否）"),
    ("attachment_names", "凭证文件名"),
    ("id", "记录编号"),
    ("created_at", "创建时间"),
    ("constant", "固定值"),
    ("blank", "空列"),
]
FIELD_KEYS = {k for k, _ in FIELDS}
DATE_FORMATS = {
    "YYYY-MM-DD": "%Y-%m-%d",
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "YYYY/MM/DD": "%Y/%m/%d",
    "DD-MM-YYYY": "%d-%m-%Y",
    "DD.MM.YYYY": "%d.%m.%Y",
    "MMM D, YYYY": None,       # Nov 15, 2026
    "DD-MMM-YYYY": None,       # 15-Nov-2026
}
MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def format_date(d, fmt):
    if fmt == "MMM D, YYYY":
        return "%s %d, %d" % (MONTH_ABBR[d.month - 1], d.day, d.year)
    if fmt == "DD-MMM-YYYY":
        return "%02d-%s-%d" % (d.day, MONTH_ABBR[d.month - 1], d.year)
    return d.strftime(DATE_FORMATS[fmt])
LANGUAGES = {
    "zh": {"label": "中文",
           "cats": {"HOTEL": "酒店", "MEAL": "餐饮", "TRANSPORT": "交通", "OTHER": "其他"},
           "weekdays": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
           "day_type": ("工作日", "周末"), "total": "合计"},
    "en": {"label": "English",
           "cats": {"HOTEL": "Lodging", "MEAL": "Meals", "TRANSPORT": "Transportation", "OTHER": "Other"},
           "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
           "day_type": ("Weekday", "Weekend"), "total": "Total"},
    "es": {"label": "Español",
           "cats": {"HOTEL": "Hospedaje", "MEAL": "Alimentos", "TRANSPORT": "Transporte", "OTHER": "Otros"},
           "weekdays": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
           "day_type": ("Entre semana", "Fin de semana"), "total": "Total"},
    "code": {"label": "代码（HOTEL / MEAL …）",
             "cats": {"HOTEL": "HOTEL", "MEAL": "MEAL", "TRANSPORT": "TRANSPORT", "OTHER": "OTHER"},
             "weekdays": ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"],
             "day_type": ("WEEKDAY", "WEEKEND"), "total": "TOTAL"},
}
AMOUNT_FORMATS = {"plain": "1234.56", "thousands": "1,234.56", "comma": "1234,56", "currency": "$1,234.56"}
DELIMITERS = {",": ",", ";": ";", "tab": "\t"}
DAY_FILTERS = {"all": "全部日期", "weekday": "仅工作日", "weekend": "仅周末"}
BOOL_STYLES = {"YN": ("Y", "N"), "YesNo": ("Yes", "No"), "TrueFalse": ("True", "False"), "TF": ("TRUE", "FALSE"),
               "10": ("1", "0"), "zh": ("是", "否")}
CATEGORY_KEYS = ("HOTEL", "MEAL", "TRANSPORT", "OTHER")
# 摘要（summary）里常用中文子类别的译名，英文 / 西语模板使用
SUB_TRANSLATIONS = {
    "早餐": ("Breakfast", "Desayuno"), "午餐": ("Lunch", "Comida"), "晚餐": ("Dinner", "Cena"),
    "咖啡": ("Coffee", "Café"), "零食": ("Snacks", "Botanas"), "外卖": ("Food delivery", "Comida a domicilio"),
    "住宿": ("Lodging", "Hospedaje"), "地铁": ("Metro", "Metro"), "公交": ("Bus", "Autobús"),
    "出租车": ("Taxi", "Taxi"), "打车": ("Taxi", "Taxi"), "机票": ("Airfare", "Boleto de avión"),
    "停车": ("Parking", "Estacionamiento"), "加油": ("Fuel", "Gasolina"), "高速费": ("Tolls", "Casetas"),
}

DEFAULTS = {
    "dateFormat": "YYYY-MM-DD", "language": "zh", "amountFormat": "plain", "delimiter": ",",
    "dayFilter": "all", "sort": "asc", "header": True, "totalRow": False, "bom": True,
    "boolStyle": "YN", "categoryMap": {},
}

# 首次启动时写入数据库的可编辑模板（公司费用导入格式），固定值留空，由用户在界面里填写
_COMPANY_V1 = dict(
    DEFAULTS, language="en", dateFormat="YYYY-MM-DD", amountFormat="plain", bom=False, totalRow=False,
    boolStyle="YN", categoryMap={"HOTEL": "Hotel", "MEAL": "Meals", "TRANSPORT": "Taxi", "OTHER": "Miscellaneous"},
    columns=[
        {"field": "constant", "header": "BusinessUnit", "value": ""},
        {"field": "constant", "header": "ExpenseTemplate", "value": ""},
        {"field": "category", "header": "ExpenseType"},
        {"field": "date", "header": "Date"},
        {"field": "amount", "header": "Amount"},
        {"field": "currency", "header": "Currency"},
        {"field": "summary", "header": "Description"},
        {"field": "constant", "header": "Justification", "value": ""},
        {"field": "merchant", "header": "MerchantName"},
        {"field": "constant", "header": "CostCenter", "value": ""},
        {"field": "constant", "header": "ProjectNumber", "value": ""},
        {"field": "constant", "header": "TaskNumber", "value": ""},
        {"field": "constant", "header": "Location", "value": ""},
        {"field": "receipt_missing", "header": "ReceiptMissing"},
    ])

# 公司费用导入格式：ExpenseType 为固定值；日期 2026-11-20；ReceiptMissing 为 True/False；
# Description 用中文摘要「类别 - 商家」（language=zh 决定摘要里的类别文字）
_COMPANY_V2 = dict(_COMPANY_V1, language="zh", boolStyle="TrueFalse", categoryMap={}, columns=[
    dict(c) if c["header"] != "ExpenseType" else {"field": "constant", "header": "ExpenseType", "value": ""}
    for c in _COMPANY_V1["columns"]])

# 首次启动时写入数据库的可编辑模板，固定值留空，由用户在界面里填写。
# replaces：旧版预置配置；数据库里的模板若仍与旧版完全相同（用户没改过），启动时自动升级。
SEED_TEMPLATES = [
    {"name": "Company expense import", "config": _COMPANY_V2, "replaces": [_COMPANY_V1]},
]

BUILTIN_TEMPLATES = [
    {"id": "default", "name": "默认（与旧版相同）", "builtin": True, "config": dict(DEFAULTS, language="code", columns=[
        {"field": "date", "header": "date"},
        {"field": "category", "header": "category"},
        {"field": "sub_category", "header": "sub_category"},
        {"field": "amount", "header": "amount_mxn"},
        {"field": "merchant", "header": "merchant"},
        {"field": "note", "header": "note"},
        {"field": "attachment_count", "header": "attachments"},
    ])},
    {"id": "en-report", "name": "Expense report (English)", "builtin": True, "config": dict(
        DEFAULTS, language="en", dateFormat="MM/DD/YYYY", amountFormat="thousands", totalRow=True, columns=[
            {"field": "date", "header": "Date"},
            {"field": "category", "header": "Expense Type"},
            {"field": "merchant", "header": "Merchant"},
            {"field": "note", "header": "Description"},
            {"field": "amount", "header": "Amount"},
            {"field": "currency", "header": "Currency"},
            {"field": "attachment_names", "header": "Receipt"},
        ])},
    {"id": "zh-detail", "name": "中文明细（含星期、合计）", "builtin": True, "config": dict(DEFAULTS, totalRow=True, columns=[
        {"field": "date", "header": "日期"},
        {"field": "weekday", "header": "星期"},
        {"field": "category", "header": "类别"},
        {"field": "sub_category", "header": "子类别"},
        {"field": "merchant", "header": "商家"},
        {"field": "amount", "header": "金额（MXN）"},
        {"field": "note", "header": "备注"},
        {"field": "attachment_count", "header": "凭证数"},
    ])},
]
TEXT_FIELDS = {"sub_category", "merchant", "note", "attachment_names", "constant", "summary", "category"}
AMOUNT_FIELDS = {"amount", "amount_minor"}


def meta():
    """给前端模板编辑器用的选项清单。"""
    return {
        "fields": [{"key": k, "label": v} for k, v in FIELDS],
        "dateFormats": list(DATE_FORMATS),
        "languages": [{"key": k, "label": v["label"]} for k, v in LANGUAGES.items()],
        "amountFormats": [{"key": k, "label": v} for k, v in AMOUNT_FORMATS.items()],
        "delimiters": [{"key": ",", "label": "逗号 ,"}, {"key": ";", "label": "分号 ;（西语 / 欧洲版 Excel）"},
                       {"key": "tab", "label": "制表符 Tab"}],
        "dayFilters": [{"key": k, "label": v} for k, v in DAY_FILTERS.items()],
        "boolStyles": [{"key": k, "label": "%s / %s" % v} for k, v in BOOL_STYLES.items()],
        "categoryLabels": {k: {lk: lv["cats"][k] for lk, lv in LANGUAGES.items()} for k in CATEGORY_KEYS},
        "defaults": DEFAULTS,
    }


def validate_config(cfg):
    """校验并补全模板配置；不合法时抛 ValueError（中文说明）。"""
    if not isinstance(cfg, dict):
        raise ValueError("模板配置必须是对象")
    cols = cfg.get("columns")
    if not isinstance(cols, list) or not cols:
        raise ValueError("至少需要一列")
    if len(cols) > 40:
        raise ValueError("最多 40 列")
    out_cols = []
    for i, c in enumerate(cols, 1):
        if not isinstance(c, dict) or c.get("field") not in FIELD_KEYS:
            raise ValueError("第 %d 列的字段无效" % i)
        header = c.get("header")
        header = "" if header is None else str(header)
        if len(header) > 80:
            raise ValueError("第 %d 列的表头太长" % i)
        col = {"field": c["field"], "header": header}
        if c["field"] == "constant":
            value = "" if c.get("value") is None else str(c.get("value"))
            if len(value) > 200:
                raise ValueError("第 %d 列的固定值太长" % i)
            col["value"] = value
        out_cols.append(col)
    out = {"columns": out_cols}
    choices = {"dateFormat": DATE_FORMATS, "language": LANGUAGES, "amountFormat": AMOUNT_FORMATS,
               "delimiter": DELIMITERS, "dayFilter": DAY_FILTERS, "sort": {"asc": 1, "desc": 1}}
    for key, allowed in choices.items():
        v = cfg.get(key, DEFAULTS[key])
        if v == "\t":
            v = "tab"
        if v not in allowed:
            raise ValueError("%s 的取值无效：%s" % (key, v))
        out[key] = v
    for key in ("header", "totalRow", "bom"):
        out[key] = bool(cfg.get(key, DEFAULTS[key]))
    style = cfg.get("boolStyle", DEFAULTS["boolStyle"])
    if style not in BOOL_STYLES:
        raise ValueError("boolStyle 的取值无效：%s" % style)
    out["boolStyle"] = style
    cmap = cfg.get("categoryMap") or {}
    if not isinstance(cmap, dict):
        raise ValueError("categoryMap 必须是对象")
    out["categoryMap"] = {}
    for k in CATEGORY_KEYS:
        v = cmap.get(k)
        if v is None or str(v).strip() == "":
            continue
        v = str(v).strip()
        if len(v) > 80:
            raise ValueError("类别 %s 对应的值太长" % k)
        out["categoryMap"][k] = v
    return out


def _fmt_amount(minor, style):
    if style == "comma":
        return "%.2f" % (minor / 100.0)
    if style == "currency":
        return "${:,.2f}".format(minor / 100.0)
    if style == "thousands":
        return "{:,.2f}".format(minor / 100.0)
    return "%.2f" % (minor / 100.0)


def _amount(minor, style):
    s = _fmt_amount(minor, style)
    return s.replace(".", ",") if style == "comma" else s


def _safe_text(v):
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):   # 防止表格软件把文本当公式执行
        s = "'" + s
    return s


def _is_weekend(d):
    return d.weekday() >= 5


def filter_rows(rows, cfg):
    """rows: dict 列表（spent_on, category, ...）。按 dayFilter 过滤并排序。"""
    out = []
    for r in rows:
        d = date.fromisoformat(r["spent_on"])
        if cfg["dayFilter"] == "weekday" and _is_weekend(d):
            continue
        if cfg["dayFilter"] == "weekend" and not _is_weekend(d):
            continue
        out.append(r)
    out.sort(key=lambda r: (r["spent_on"], r["id"]), reverse=cfg["sort"] == "desc")
    return out


def build_table(rows, cfg):
    """返回 (表头或 None, 数据行, 条数, 合计分)。rows 已经过 filter_rows。"""
    lang = LANGUAGES[cfg["language"]]
    cols = cfg["columns"]
    data = []
    total = 0
    for r in rows:
        d = date.fromisoformat(r["spent_on"])
        total += r["amount_minor"]
        cat_label = cfg.get("categoryMap", {}).get(r["category"]) or lang["cats"].get(r["category"], r["category"])
        who = r.get("merchant") or r.get("sub_category") or ""
        if cfg["language"] in ("en", "es") and who in SUB_TRANSLATIONS:
            who = SUB_TRANSLATIONS[who][0 if cfg["language"] == "en" else 1]
        yes, no = BOOL_STYLES[cfg.get("boolStyle", "YN")]
        vals = {
            "date": format_date(d, cfg["dateFormat"]),
            "weekday": lang["weekdays"][d.weekday()],
            "day_type": lang["day_type"][1 if _is_weekend(d) else 0],
            "category": cat_label,
            "summary": "%s - %s" % (cat_label, who) if who else cat_label,
            "receipt_missing": yes if not r.get("attachment_count") else no,
            "sub_category": r.get("sub_category"),
            "merchant": r.get("merchant"),
            "amount": _amount(r["amount_minor"], cfg["amountFormat"]),
            "amount_minor": str(r["amount_minor"]),
            "currency": r.get("currency") or "MXN",
            "note": r.get("note"),
            "attachment_count": str(r.get("attachment_count") or 0),
            "attachment_names": r.get("attachment_names") or "",
            "id": str(r["id"]),
            "created_at": r.get("created_at") or "",
            "blank": "",
        }
        line = []
        for c in cols:
            f = c["field"]
            v = c.get("value", "") if f == "constant" else vals[f]
            line.append(_safe_text(v) if f in TEXT_FIELDS else ("" if v is None else v))
        data.append(line)
    if cfg["totalRow"] and data:
        line = [""] * len(cols)
        label_at = next((i for i, c in enumerate(cols) if c["field"] not in AMOUNT_FIELDS), None)
        for i, c in enumerate(cols):
            if c["field"] == "amount":
                line[i] = _amount(total, cfg["amountFormat"])
            elif c["field"] == "amount_minor":
                line[i] = str(total)
        if label_at is not None:
            line[label_at] = lang["total"]
        data.append(line)
    header = [c["header"] for c in cols] if cfg["header"] else None
    return header, data, len(rows), total


def to_csv(header, data, cfg):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=DELIMITERS[cfg["delimiter"]], lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    if header is not None:
        w.writerow(header)
    w.writerows(data)
    text = buf.getvalue()
    return (("﻿" if cfg["bom"] else "") + text).encode("utf-8")
