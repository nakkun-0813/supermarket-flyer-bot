import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))

# 範囲区切り記号（「・」「、」「,」は列挙扱いとするため含めない）
_RANGE_SEP = r"\s*(?:[~〜\-ー–—−▸▶→]|から)\s*"

# 年表記の除去用（例: 2026/12/25 -> 12/25, 2026年12月25日 -> 12月25日）
_YEAR_PREFIX_RE = re.compile(r"(?<!\d)20\d{2}\s*[/年]\s*")

# 曜日・祝日カッコの除去用（例: (木), （火・祝））。日付入りのカッコは消さない。
_WEEKDAY_PAREN_RE = re.compile(r"\(\s*[月火水木金土日祝・、,\s]+\s*\)")

# M/D〜(M/)D または M月D日〜(M月)D日
_MD_RANGE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?"
    + _RANGE_SEP
    + r"(?:(\d{1,2})\s*[/月]\s*)?(\d{1,2})\s*日?(?!間)"
)

# 開始日省略の終了日表記（例: 〜12/26まで, 12月26日まで, 〜1/3まで）
_MD_UNTIL_RE = re.compile(
    r"(?:[~〜]\s*)?(?<!\d)(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?\s*まで"
)

# 単日・列挙表記（例: 12/24, 12/24・26, 12月24日・26日, 12/24、12/26）
_MD_DISCRETE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?"
    r"((?:\s*[・、,]\s*(?:\d{1,2}\s*[/月]\s*)?\d{1,2}\s*日?(?!間))*)"
)
_MD_DISCRETE_TAIL_RE = re.compile(
    r"[・、,]\s*(?:(\d{1,2})\s*[/月]\s*)?(\d{1,2})\s*日?(?!間)"
)

# 月省略の日付範囲（例: 24日〜26日, 29日〜2日）
_DAY_ONLY_RANGE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*日(?!間)" + _RANGE_SEP + r"(\d{1,2})\s*日(?!間)"
)

# 月省略の終了日表記（例: 26日まで）
_DAY_ONLY_UNTIL_RE = re.compile(r"(?:[~〜]\s*)?(?<!\d)(\d{1,2})\s*日(?!間)\s*まで")

# 月省略の単日表記（例: 25日限り, 24日・26日）。「3日間」は除外。
_DAY_ONLY_SINGLE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*日(?!間)")


def get_today_jst() -> date:
    """日本時間（JST）の今日の日付を返します。"""
    return datetime.now(JST).date()


def format_today_jst(today: date | None = None) -> str:
    """日本時間の今日の日付を 'M/D' 形式で返します。"""
    d = today or get_today_jst()
    return f"{d.month}/{d.day}"


def normalize_date_text(text: str) -> str:
    """全角数字・記号・年表記・曜日カッコを正規化します。"""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = _YEAR_PREFIX_RE.sub("", normalized)
    normalized = _WEEKDAY_PAREN_RE.sub("", normalized)
    return normalized


def _is_valid_md(month: int, day: int) -> bool:
    return 1 <= month <= 12 and 1 <= day <= 31


def _in_md_range(
    today_md: tuple[int, int],
    start_md: tuple[int, int],
    end_md: tuple[int, int],
) -> bool:
    """年またぎ（例: 12/28〜1/3）を考慮して (month, day) が範囲内か判定します。"""
    if start_md <= end_md:
        return start_md <= today_md <= end_md
    return today_md >= start_md or today_md <= end_md


def _days_until_md(today: date, target_month: int, target_day: int) -> int | None:
    """today から直近の未来（当日含む）の (target_month, target_day) までの日数を返します。"""
    candidates: list[int] = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            candidate = date(year, target_month, target_day)
        except ValueError:
            continue
        diff = (candidate - today).days
        if diff >= 0:
            candidates.append(diff)
    return min(candidates) if candidates else None


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """マッチ済み範囲をスペースで置換して二重パースを防ぎます。"""
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            chars[i] = " "
    return "".join(chars)


def is_valid_for_today(item: dict, today: date | None = None) -> bool:
    """
    抽出された特売商品が本日有効かどうかを判定します。

    - box_date_type が 'OTHER_DATE' なら常に False
    - 期間表記（年またぎ・月またぎ省略・漢字「月/日」表記対応）を厳密判定
    - 列挙表記（例: '12/24・26'）は中日を除外して該当単日のみ True
    - 終了日のみ表記（例: '〜12/26まで'）は当日以前かつ31日以内なら True
    - 日付表記を含まない常時特売ラベル（例: '毎日この価格'）は True
    """
    b_type = str(item.get("box_date_type", "")).upper()
    if b_type == "OTHER_DATE":
        return False

    d = today or get_today_jst()
    today_md = (d.month, d.day)
    label = normalize_date_text(str(item.get("box_date_label", "")))

    found_any_date = False
    remaining = label

    # 1. 月日付き範囲（例: 12/28〜1/3, 12/29〜3, 12月28日〜1月3日）
    range_spans: list[tuple[int, int]] = []
    for match in _MD_RANGE_RE.finditer(remaining):
        m1, d1 = int(match.group(1)), int(match.group(2))
        d2 = int(match.group(4))
        if match.group(3):
            m2 = int(match.group(3))
        else:
            m2 = (m1 % 12) + 1 if d2 < d1 else m1

        if _is_valid_md(m1, d1) and _is_valid_md(m2, d2):
            found_any_date = True
            range_spans.append(match.span())
            if _in_md_range(today_md, (m1, d1), (m2, d2)):
                return True

    if range_spans:
        remaining = _mask_spans(remaining, range_spans)

    # 2. 月日付き「〜まで」（例: 〜12/26まで, 1月3日まで）
    until_spans: list[tuple[int, int]] = []
    for match in _MD_UNTIL_RE.finditer(remaining):
        m_end, d_end = int(match.group(1)), int(match.group(2))
        if _is_valid_md(m_end, d_end):
            found_any_date = True
            until_spans.append(match.span())
            days_left = _days_until_md(d, m_end, d_end)
            if days_left is not None and 0 <= days_left <= 31:
                return True

    if until_spans:
        remaining = _mask_spans(remaining, until_spans)

    # 3. 月日付き単日・列挙（例: 12/24, 12/24・26, 12月24日・26日）
    discrete_spans: list[tuple[int, int]] = []
    for match in _MD_DISCRETE_RE.finditer(remaining):
        cur_m, cur_d = int(match.group(1)), int(match.group(2))
        if not _is_valid_md(cur_m, cur_d):
            continue
        found_any_date = True
        discrete_spans.append(match.span())
        dates_set = {(cur_m, cur_d)}

        tail = match.group(3) or ""
        for t_match in _MD_DISCRETE_TAIL_RE.finditer(tail):
            next_d = int(t_match.group(2))
            if t_match.group(1):
                cur_m = int(t_match.group(1))
            elif next_d < cur_d:
                cur_m = (cur_m % 12) + 1
            cur_d = next_d
            if _is_valid_md(cur_m, cur_d):
                dates_set.add((cur_m, cur_d))

        if today_md in dates_set:
            return True

    if discrete_spans:
        remaining = _mask_spans(remaining, discrete_spans)

    # 4. 月省略の日付表記（例: 24日〜26日, 29日〜2日, 25日限り）
    if not found_any_date:
        day_range_spans: list[tuple[int, int]] = []
        for match in _DAY_ONLY_RANGE_RE.finditer(remaining):
            d1, d2 = int(match.group(1)), int(match.group(2))
            if 1 <= d1 <= 31 and 1 <= d2 <= 31:
                found_any_date = True
                day_range_spans.append(match.span())
                if d1 <= d2:
                    if d1 <= d.day <= d2:
                        return True
                else:
                    if d.day >= d1 or d.day <= d2:
                        return True

        if day_range_spans:
            remaining = _mask_spans(remaining, day_range_spans)

        day_until_spans: list[tuple[int, int]] = []
        for match in _DAY_ONLY_UNTIL_RE.finditer(remaining):
            d_end = int(match.group(1))
            if 1 <= d_end <= 31:
                found_any_date = True
                day_until_spans.append(match.span())
                # 月省略の「N日まで」は当月内または翌月初旬を許容
                if d.day <= d_end or (d.day >= 25 and d_end <= 7):
                    return True

        if day_until_spans:
            remaining = _mask_spans(remaining, day_until_spans)

        for match in _DAY_ONLY_SINGLE_RE.finditer(remaining):
            day_val = int(match.group(1))
            if 1 <= day_val <= 31:
                found_any_date = True
                if d.day == day_val:
                    return True

    # いずれかの日付が含まれていたが本日と一致しなかった場合は False
    if found_any_date:
        return False

    # 日付の記載がない常時特売枠などは有効扱い
    return True
