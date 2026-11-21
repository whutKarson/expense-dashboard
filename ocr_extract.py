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
    "balance due", "total charges", "total cargos", "saldo a pagar",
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
    low = low + " " + re.sub(r"(?<=\b[a-z])\.(?=[a-z]\b)|(?<=\b[a-z])\.(?=\s|$)", "", low)   # I.V.A. -> iva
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


def _hotel_name(lines, brand):
    """在含品牌的行里截出酒店名，例如 "Marriott Toluca Airport, 20-11-26, 05:16 PM" -> "Marriott Toluca Airport"。"""
    best = None
    for line in lines:
        low = line.lower()
        k = low.find(brand)
        if k < 0 or "www." in low or "@" in low:
            continue
        # 从品牌所在位置往前找到这一段的开头，往后截到逗号 / 数字 / 句号 / 多个空格为止
        seg_start = max(line.rfind("  ", 0, k), line.rfind(",", 0, k), line.rfind(".", 0, k))
        name = re.split(r",|\.\s|\s{2,}|\d|#|\|", line[seg_start + 1:].strip())[0].strip(" -:")
        if 3 <= len(name) <= 50 and (best is None or len(name) > len(best)):
            best = name
    return best or brand.title()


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
            return _hotel_name(lines, brand), "HOTEL", None
    if _has(low, HOTEL_KW):
        for line in lines:
            if "hotel" in line.lower() and 3 < len(line.strip()) <= 50:
                return line.strip(), "HOTEL", None
        return None, "HOTEL", None
    if _has(low, MEAL_KW):
        return None, "MEAL", None
    return None, None, None


# ---------- 酒店账单（folio）明细 ----------
_FOLIO_DATE = r"(?:\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}[- ](?:" + _MON + r")[- ]\d{2,4})"
_AMT = r"-?\(?\$?\s?\d{1,3}(?:[,，]\d{3})*(?:\.\d{2})\)?|-?\(?\$?\s?\d+\.\d{2}\)?"
FOLIO_ROW_RE = re.compile(
    r"^\s*(?P<date>" + _FOLIO_DATE + r")\s+(?P<desc>.*?[^\d\s,.$-].*?)\s+(?P<a1>" + _AMT + r")(?:\s+(?P<a2>" + _AMT + r"))?\s*$",
    re.I,
)
LODGING_KW = ["hospedaje", "habitación", "habitacion", "alojamiento", "room", "lodging", "accommodation",
              "tarifa", "renta", "noche", "night", "房费", "住宿", "客房"]
FOLIO_MEAL_KW = ["restaurante", "restaurant", "bar", "alimentos", "bebidas", "room service", "servicio a cuarto",
                 "servicio a habitación", "desayuno", "comida", "cena", "minibar", "food", "beverage", "breakfast",
                 "餐", "早餐"]
FOLIO_TRANSPORT_KW = ["estacionamiento", "parking", "transporte", "traslado", "shuttle", "taxi", "停车"]
PAYMENT_KW = ["pago", "payment", "visa", "master", "amex", "american express", "efectivo", "cash", "depósito",
              "deposito", "deposit", "anticipo", "abono", "tarjeta", "card", "transfer", "paid", "付款", "预付"]
TAX_RE = re.compile(r"\b(?:iva|ish|vat|tax|taxes|impuestos?|hospedaje tax)\b|i\.v\.a|i\.s\.h|税", re.I)
STATED_TOTAL_RE = re.compile(r"\b(?:balance|total|importe total|total a pagar|saldo a pagar|grand total)\b", re.I)
ARRIVAL_RE = re.compile(r"(?:arrival|llegada|check[- ]?in|entrada)[^\d]{0,20}(" + _FOLIO_DATE + r")", re.I)
DEPARTURE_RE = re.compile(r"(?:departure|salida|check[- ]?out)[^\d]{0,20}(" + _FOLIO_DATE + r")", re.I)


def _amt_minor(tok):
    if not tok:
        return None
    neg = tok.strip().startswith("-") or tok.strip().startswith("(")
    v = _to_minor(re.sub(r"[^\d.,，]", "", tok))
    if v is None:
        return None
    return -v if neg else v


def _parse_folio_date(raw, order):
    raw = raw.strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", raw)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.fullmatch(r"(\d{1,2})[- ](" + _MON + r")[- ](\d{2,4})", raw, re.I)
        if m:
            y = int(m.group(3))
            return date(y + 2000 if y < 100 else y, MONTHS[m.group(2).lower()], int(m.group(1)))
        a, b, y = [int(x) for x in re.split(r"[-/.]", raw)]
        y = y + 2000 if y < 100 else y
        d, mo = (a, b) if order == "dmy" else (b, a)
        return date(y, mo, d)
    except (ValueError, KeyError):
        return None


def _date_order(raws, today):
    """同一张账单里日期格式一致：有第一位 >12 的就是 日-月，有第二位 >12 的就是 月-日；
    都 ≤12 时两种读法都试，选日期跨度最小、且不在未来的那种（同分时按墨西哥习惯 日-月）。"""
    for r in raws:
        parts = re.split(r"[-/.]", r)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and len(parts[0]) <= 2:
            if int(parts[0]) > 12:
                return "dmy"
            if int(parts[1]) > 12:
                return "mdy"

    def cost(order):
        ds = [d for d in (_parse_folio_date(r, order) for r in raws) if d]
        if not ds:
            return (1, 0, 0)
        future = sum(1 for d in ds if d > today + timedelta(days=60))
        return (future, (max(ds) - min(ds)).days, abs((today - max(ds)).days))
    return "mdy" if cost("mdy") < cost("dmy") else "dmy"


def _allocate(total, weights):
    """按权重把 total 分给每一项，四舍五入后用最大余数法保证合计不差一分。"""
    wsum = sum(weights)
    if not wsum or not total:
        return [0] * len(weights)
    raw = [total * w / wsum for w in weights]
    out = [int(x) for x in raw]
    rest = total - sum(out)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - out[i], reverse=True)
    for i in order[:rest]:
        out[i] += 1
    return out


def _folio_category(desc):
    if _has(desc, LODGING_KW):
        return "HOTEL", "住宿"
    if _has(desc, FOLIO_MEAL_KW):
        return "MEAL", None
    if _has(desc, FOLIO_TRANSPORT_KW):
        return "TRANSPORT", None
    return "OTHER", None


def extract_folio(lines, today=None):
    """识别酒店账单明细。不是账单（少于 2 条住宿明细）时返回 None。"""
    rows = []
    for line in lines:
        m = FOLIO_ROW_RE.match(line)
        if m:
            rows.append(m)
    if not rows:
        return None
    today = today or date.today()
    order = _date_order([m.group("date") for m in rows], today)
    items, dated_tax = [], 0
    for m in rows:
        desc = re.sub(r"\s{2,}", " ", m.group("desc")).strip()
        d = _parse_folio_date(m.group("date"), order)
        a1, a2 = _amt_minor(m.group("a1")), _amt_minor(m.group("a2"))
        if d is None or a1 is None:
            continue
        if _has(desc, PAYMENT_KW) or (a2 is not None and a1 == 0):
            continue                                   # 付款 / 押金 / 贷方，不是消费
        charge = a1
        if TAX_RE.search(desc):
            # 带日期的税费行：并入同一天的上一条消费
            target = next((it for it in reversed(items) if it["date"] == d), None)
            if target is not None:
                target["taxMinor"] += charge
                dated_tax += charge
                continue
        cat, sub = _folio_category(desc)
        items.append({"date": d, "description": desc, "category": cat, "subCategory": sub,
                      "baseMinor": charge, "taxMinor": 0})
    if sum(1 for it in items if it["category"] == "HOTEL") < 2:
        return None

    # 无日期的税费行（I.V.A. 16% 2,013.55 / I.S.H. 4% 390.25）按金额比例分摊到每一项
    undated_tax, tax_lines, stated, subtotal_stated = 0, [], None, None
    for line in lines:
        if FOLIO_ROW_RE.match(line):
            continue
        toks = [t for t in _money_tokens(line) if not t["neg"]]
        if not toks:
            continue
        low = line.lower()
        if re.search(r"sub\s*-?total|小计", low):
            subtotal_stated = toks[0]["minor"]
        elif TAX_RE.search(line):
            tax_lines.append((("total" in low or "合计" in low), toks[0]["minor"]))
        elif STATED_TOTAL_RE.search(line) or _has(line, ["总计", "合计", "应付"]):
            v = toks[0]["minor"]
            if v > 0 and (stated is None or v > stated):
                stated = v
    if not dated_tax and tax_lines:
        totals = [v for is_total, v in tax_lines if is_total]
        undated_tax = max(totals) if totals else sum(v for _, v in tax_lines)
    shares = _allocate(undated_tax, [it["baseMinor"] for it in items])
    for it, sh in zip(items, shares):
        it["taxMinor"] += sh
        it["amountMinor"] = it["baseMinor"] + it["taxMinor"]

    base = sum(it["baseMinor"] for it in items)
    total = sum(it["amountMinor"] for it in items)
    arrival = departure = None
    text = "\n".join(lines)
    am, dm = ARRIVAL_RE.search(text), DEPARTURE_RE.search(text)
    if am:
        arrival = _parse_folio_date(am.group(1), order)
    if dm:
        departure = _parse_folio_date(dm.group(1), order)
    items.sort(key=lambda it: it["date"])
    for it in items:
        it["date"] = it["date"].isoformat()
    return {
        "items": items,
        "nights": sum(1 for it in items if it["category"] == "HOTEL"),
        "baseMinor": base,
        "taxMinor": total - base,
        "totalMinor": total,
        "statedTotalMinor": stated,
        "statedSubtotalMinor": subtotal_stated,
        "matchesStated": stated is not None and abs(stated - total) <= 100,
        "taxAllocated": undated_tax > 0,
        "arrival": arrival.isoformat() if arrival else None,
        "departure": departure.isoformat() if departure else None,
        "firstDate": items[0]["date"],
        "lastDate": items[-1]["date"],
    }


def extract_fields(text, today=None):
    lines = [l for l in (text or "").replace("\r", "").split("\n") if l.strip()]
    amount, amount_line, amount_conf = extract_amount(lines)
    spent_on, date_line, date_conf = extract_date(lines, today)
    merchant, category, sub = extract_merchant(text or "", lines)
    folio = extract_folio(lines, today)
    if folio:
        # 账单：合计用明细加税费算出的金额（并与账单上的 Balance/Total 核对），日期取最后一晚
        amount = folio["totalMinor"]
        amount_conf = "high" if folio["matchesStated"] else "low"
        amount_line = "明细 %d 项 + 税费，合计" % len(folio["items"])
        spent_on, date_conf = folio["lastDate"], "high"
        date_line = "账单最后一项的日期"
        category, sub = "HOTEL", "住宿"
    return {
        "spentOn": spent_on,
        "amountMinor": amount,
        "merchant": merchant,
        "category": category,
        "subCategory": sub,
        "evidence": {"amountLine": amount_line, "dateLine": date_line},
        "confidence": {"amount": amount_conf, "date": date_conf},
        "folio": folio,
    }
