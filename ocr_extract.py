"""从小票识别出的文字里提取日期、总金额、商家和类别。只依赖 Python 标准库。

支持中文 / 西班牙文 / 英文小票，例如：
  总计  MX$125.53        Total a pagar $1,234.50        Total  MXN 87.00
  2026 年 11 月 20 日     20/11/2026     15 de noviembre de 2026     Nov 15, 2026

提取策略都是"打分挑最可能的"，结果只用来预填表单，最终以用户核对为准。
"""
import re
from collections import Counter
from datetime import date, timedelta

# ---------- 金额 ----------
_CUR = r"(?:MX\$|MXN\s*\$?|M\.N\.\s*\$?|US\$|USD\s*\$?|\$|＄|￥)"
_NUM = (
    r"(?:\d{1,3}(?:[,，]\d{3})+(?:\.\d{1,2})?"   # 1,234.56
    r"|\d{1,3}(?:\.\d{3})+,\d{2}"                # 1.234,56
    r"|\d+[.,]\d{2}"                              # 123.45 / 123,45
    r"|\d+)"
)
MONEY_RE = re.compile(
    r"(?P<neg>[-−–]\s*)?(?P<cur>" + _CUR + r")?\s*(?P<num>" + _NUM + r")(?![\d])"
    r"(?P<suffix>\s*(?:MXN|M\.N\.|pesos|USD)\b)?(?P<unit>\s*(?:%|％|km|公里|min|minutes|分钟|kg|ml|cm|L\b))?",
    re.I,
)

TOTAL_KW = [
    "总计", "合计", "总额", "总金额", "总价", "实付", "实收", "应付", "支付金额", "付款金额",
    "total a pagar", "importe total", "monto total", "total pagado", "total mxn", "grand total",
    "amount charged", "amount paid", "total", "pagaste", "cobro total", "importe a pagar",
]
WEAK_TOTAL_KW = ["importe", "monto", "amount", "金额"]
NEG_KW = [
    "小计", "税", "小费", "优惠", "折扣", "消费金", "已获得", "找零", "现金", "抵扣", "调整",
    "subtotal", "sub total", "sub-total", "iva", "impuesto", "tax", "propina", "tip", "descuento",
    "discount", "saldo", "cambio", "change", "efectivo", "cash", "credit", "crédito", "ahorr",
    "promo", "por persona", "unitario", "precio unit", "p. unit", "cantidad",
]


INCLUDED_PHRASES = ["含税", "含消费税", "税后", "价税合计", "iva incluido", "incluye iva", "incl. iva", "con iva",
                    "tax included", "incl. tax", "including tax", "impuestos incluidos"]


def _has(line, words):
    low = line.lower()
    if words is NEG_KW:
        for p in INCLUDED_PHRASES:            # "总计（含税）" 不算税费行
            low = low.replace(p, " ")
    return any(w in low for w in words)


def _to_minor(num):
    s = num.replace("，", ",")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{2}", s):          # 1.234,56
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{2}", s):                          # 123,45
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        value = round(float(s) * 100)
    except ValueError:
        return None
    return value if 0 < value < 10 ** 10 else None


def _money_tokens(line):
    out = []
    for m in MONEY_RE.finditer(line):
        if m.group("unit"):
            continue
        has_cur = bool(m.group("cur") or m.group("suffix"))
        num = m.group("num")
        has_dec = bool(re.search(r"[.,]\d{2}$", num))
        if not has_cur and not has_dec:
            continue                      # 纯整数（邮编、电话、数量）不算金额
        # 跳过日期 / 时间里的数字，例如 20.11.2026、9.15
        tail = line[m.end():m.end() + 3]
        if not has_cur and re.match(r"[./]\d", tail):
            continue
        minor = _to_minor(num)
        if minor is None:
            continue
        out.append({"minor": minor, "cur": has_cur, "neg": bool(m.group("neg"))})
    return out


def extract_amount(lines):
    """返回 (amount_minor, 所在行, 把握)；把握为 high / low。"""
    cands = []
    for i, line in enumerate(lines):
        toks = _money_tokens(line)
        if not toks:
            continue
        # 关键词可能在同一行，也可能是上一两行单独的标签（"总计" 换行 "MX$125.53"）
        labels = []
        for back in (1, 2):
            if i - back >= 0 and not _money_tokens(lines[i - back]):
                labels.append(lines[i - back])
            else:
                break
        label = next((l for l in labels if _has(l, TOTAL_KW) or _has(l, WEAK_TOTAL_KW)), None)
        if _has(line, NEG_KW):
            score = -80
        elif _has(line, TOTAL_KW):
            score = 100
        elif label is not None and _has(label, NEG_KW):
            score = -40
        elif label is not None and _has(label, TOTAL_KW):
            score = 90
        elif _has(line, WEAK_TOTAL_KW):
            score = 40
        elif label is not None:
            score = 30
        else:
            score = 0
        # 金额在上、说明在下的排版（"MX$4.89" 换行 "已获得的 Uber One 消费金"）
        if i + 1 < len(lines) and not _money_tokens(lines[i + 1]) and _has(lines[i + 1], NEG_KW) \
                and not _has(line, TOTAL_KW):
            score -= 50
        for t in toks:
            if t["neg"]:
                continue
            s = score + (10 if t["cur"] else 0)
            cands.append((s, t["minor"], i, line))
    if not cands:
        return None, None, None
    best = max(cands, key=lambda c: (c[0], c[1], -c[2]))
    conf = "high" if best[0] >= 90 else "low"
    return best[1], best[3].strip(), conf


# ---------- 日期 ----------
MONTHS = {
    "enero": 1, "ene": 1, "january": 1, "jan": 1,
    "febrero": 2, "feb": 2, "february": 2,
    "marzo": 3, "mar": 3, "march": 3,
    "abril": 4, "abr": 4, "april": 4, "apr": 4,
    "mayo": 5, "may": 5,
    "junio": 6, "jun": 6, "june": 6,
    "julio": 7, "jul": 7, "july": 7,
    "agosto": 8, "ago": 8, "august": 8, "aug": 8,
    "septiembre": 9, "setiembre": 9, "sept": 9, "sep": 9, "set": 9, "september": 9,
    "octubre": 10, "oct": 10, "october": 10,
    "noviembre": 11, "nov": 11, "november": 11,
    "diciembre": 12, "dic": 12, "december": 12, "dec": 12,
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_PATTERNS = [
    # 2026 年 11 月 20 日 / 2026/11/20 / 2026-11-20 / 2026.11.20
    ("ymd", re.compile(r"(?<!\d)(20\d{2})\s*[年/\-.]\s*(\d{1,2})\s*[月/\-.]\s*(\d{1,2})(?!\d)")),
    # 20/11/2026 / 20-11-26（墨西哥习惯日在前）
    ("dmy", re.compile(r"(?<![\d/.\-])(\d{1,2})[/\-.](\d{1,2})[/\-.](20\d{2}|\d{2})(?![\d/.\-])")),
    # 15 de noviembre de 2026 / 15 nov 2026 / 15-Nov-2026
    ("d_mon_y", re.compile(r"(?<!\d)(\d{1,2})\s*(?:de\s+|[-/ ]\s*)?(" + _MON + r")\.?(?![a-záéíóú])"
                           r"(?:\s*(?:de|del|,|[-/])?\s*(20\d{2}))?", re.I)),
    # Nov 15, 2026 / November 15th 2026
    ("mon_d_y", re.compile(r"(?<![a-záéíóú])(" + _MON + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?!\d)(?:\s*,?\s*(20\d{2}))?", re.I)),
    # 11月20日（无年份）
    ("md_cn", re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日")),
]
DATE_KW = ["日期", "开票", "fecha", "date", "emisión", "emision", "emitido", "issued", "expedición",
           "salida", "check-out", "checkout", "check out", "departure", "离店", "退房"]
CHECKIN_KW = ["llegada", "entrada", "check-in", "checkin", "check in", "arrival", "入住"]


def _mk_date(y, m, d, today):
    try:
        if y is None:
            dt = date(today.year, m, d)
            if dt > today + timedelta(days=1):
                dt = date(today.year - 1, m, d)
        else:
            y = int(y)
            if y < 100:
                y += 2000
            dt = date(y, m, d)
    except ValueError:
        return None
    if dt > today + timedelta(days=1) or dt.year < 2000:
        return None
    return dt


def _dates_in(line, today):
    found = []
    for kind, rx in DATE_PATTERNS:
        for m in rx.finditer(line):
            g = m.groups()
            if kind == "ymd":
                dt = _mk_date(g[0], int(g[1]), int(g[2]), today)
            elif kind == "dmy":
                a, b = int(g[0]), int(g[1])
                d, mo = (a, b) if a > 12 or b <= 12 else (b, a)   # 默认日/月，第二位 >12 时视为 月/日
                dt = _mk_date(g[2], mo, d, today)
            elif kind == "d_mon_y":
                dt = _mk_date(g[2], MONTHS[g[1].lower()], int(g[0]), today)
            elif kind == "mon_d_y":
                dt = _mk_date(g[2], MONTHS[g[0].lower()], int(g[1]), today)
            else:
                dt = _mk_date(None, int(g[0]), int(g[1]), today)
            if dt:
                found.append(dt)
    return found


def extract_date(lines, today=None):
    """返回 (YYYY-MM-DD, 所在行, 把握)。"""
    today = today or date.today()
    counts, bonus, where = Counter(), Counter(), {}
    for i, line in enumerate(lines):
        for dt in set(_dates_in(line, today)):
            counts[dt] += 1
            ctx = line + " " + (lines[i - 1] if i else "")
            if _has(ctx, DATE_KW):
                bonus[dt] += 20
            if _has(ctx, CHECKIN_KW):
                bonus[dt] -= 5
            where.setdefault(dt, line.strip())
    if not counts:
        return None, None, None
    best = max(counts, key=lambda d: (bonus[d] + counts[d] * 5, d))
    conf = "high" if len(counts) == 1 or bonus[best] > 0 or counts[best] > 1 else "low"
    return best.isoformat(), where[best], conf


# ---------- 商家 / 类别 ----------
HOTEL_BRANDS = ["marriott", "hilton", "hyatt", "holiday inn", "fiesta inn", "fiesta americana", "city express",
                "one hotel", "camino real", "sheraton", "westin", "ibis", "novotel", "best western",
                "courtyard", "airbnb", "booking.com", "expedia", "krystal", "riu", "barceló", "barcelo"]
HOTEL_KW = ["hotel", "hospedaje", "habitación", "habitacion", "huésped", "huesped", "noches", "check-in",
            "check out", "checkout", "room", "nights", "酒店", "宾馆", "房费", "入住", "离店", "住宿"]
MEAL_KW = ["restaurante", "restaurant", "mesero", "comensal", "propina sugerida", "cocina", "taquer",
           "café", "cafe", "coffee", "starbucks", "餐厅", "餐饮", "堂食", "外卖", "菜品"]


def extract_merchant(text, lines):
    low = text.lower()
    if "uber eats" in low or "ubereats" in low:
        return "Uber Eats", "MEAL", None
    if "uber" in low:
        return "Uber", "TRANSPORT", "Uber"
    for name, label in (("didi", "DiDi"), ("cabify", "Cabify")):
        if name in low:
            return label, "TRANSPORT", label
    for brand in HOTEL_BRANDS:
        if brand in low:
            return brand.title(), "HOTEL", None
    if _has(low, HOTEL_KW):
        for line in lines:
            if "hotel" in line.lower() and 3 < len(line.strip()) <= 50:
                return line.strip(), "HOTEL", None
        return None, "HOTEL", None
    if _has(low, MEAL_KW):
        return None, "MEAL", None
    return None, None, None


def extract_fields(text, today=None):
    lines = [l for l in (text or "").replace("\r", "").split("\n") if l.strip()]
    amount, amount_line, amount_conf = extract_amount(lines)
    spent_on, date_line, date_conf = extract_date(lines, today)
    merchant, category, sub = extract_merchant(text or "", lines)
    return {
        "spentOn": spent_on,
        "amountMinor": amount,
        "merchant": merchant,
        "category": category,
        "subCategory": sub,
        "evidence": {"amountLine": amount_line, "dateLine": date_line},
        "confidence": {"amount": amount_conf, "date": date_conf},
    }
