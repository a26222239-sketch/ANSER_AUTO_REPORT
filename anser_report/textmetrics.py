"""文字寬度與換行的估計（不需要字型檔，在任何電腦上結果都一樣）。

表格的列高要在產生簡報時就算好：儲存格裡的圖片是疊在表格上方的獨立物件，
列高若被 PowerPoint 因為文字換行而撐高，圖片就會跟列對不齊。所以這裡要估得準、而且寧可略寬。

西文以 Arial（母片的西文字型；Liberation Sans 與它同寬）的字寬表計算，全形字一律 1 em。
"""

from __future__ import annotations

import unicodedata

# ASCII 32–126 的字寬（千分之一 em）：Arial／Helvetica
_REGULAR = (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
            556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
            1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
            667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
            333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
            556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584)
_BOLD = (278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
         556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611,
         975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778,
         667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556,
         333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611,
         611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584)
_OTHER = {"°": 400, "μ": 612, "µ": 576, "×": 584, "±": 549, "–": 556, "—": 1000, "·": 333,
          "…": 1000, "•": 350, "≤": 549, "≥": 549, "→": 1000, "←": 1000, " ": 278}

LINE_FACTOR = 1.2           # 行高／字級：西文（Arial 約 1.15）
LINE_FACTOR_WIDE = 1.35     # 含中文的行（微軟雅黑、正黑約 1.32）
SAFETY = 1.04               # 字寬再放大一點：估寬一點只會讓列稍高，估窄了圖片會對不齊


def is_wide(ch: str) -> bool:
    """全形字（中日韓文字與全形標點）。"""
    return unicodedata.east_asian_width(ch) in ("W", "F")


def char_width(ch: str, bold: bool = False) -> float:
    """單一字元的寬度（em）。"""
    code = ord(ch)
    if 32 <= code <= 126:
        return (_BOLD if bold else _REGULAR)[code - 32] / 1000.0
    if ch in _OTHER:
        return _OTHER[ch] / 1000.0
    if ch == "\t":
        return 1.0
    if is_wide(ch) or unicodedata.east_asian_width(ch) == "A":
        return 1.0
    if unicodedata.combining(ch):
        return 0.0
    return 0.65 if bold else 0.6


MIXED_GAP = 0.25            # 中文與西文相鄰處的自動間距（em）；LibreOffice 會加，估寬時一併算進去


def _advances(text: str, bold: bool) -> list[float]:
    """每個字元的前進寬度（em），中西文交界處的自動間距算在後面那個字上。"""
    out: list[float] = []
    previous = ""
    for ch in text:
        width = char_width(ch, bold)
        if previous and not ch.isspace() and not previous.isspace() and is_wide(ch) != is_wide(previous):
            width += MIXED_GAP
        out.append(width)
        previous = ch
    return out


def text_width(text: str, size_pt: float, bold: bool = False) -> float:
    """一行文字的寬度（pt）。"""
    return sum(_advances(text, bold)) * size_pt


def wrap(text: str, width_pt: float, size_pt: float, bold: bool = False) -> tuple[int, str | None]:
    """估計一段文字在指定寬度內會排成幾行。

    回傳 (行數, 被迫拆開的詞)。全形字可以逐字換行，西文只能在空白處換行；
    西文單詞比整行還寬時只能從中間拆開——排出來很難看，呼叫端應該提醒加寬欄位或縮小字級。
    """
    if not text:
        return 1, None
    limit = max(size_pt, width_pt)
    advances = [a * size_pt * SAFETY for a in _advances(text, bold)]
    # 切成不可分割的單位：(起, 迄, 不含尾端空白的迄)
    units: list[tuple[int, int, int]] = []
    start = 0
    for i, ch in enumerate(text):
        if is_wide(ch):
            if start < i:
                units.append((start, i, i))
            units.append((i, i + 1, i + 1))
            start = i + 1
        elif ch.isspace():
            units.append((start, i + 1, i))
            start = i + 1
    if start < len(text):
        units.append((start, len(text), len(text)))

    lines, used = 1, 0.0
    broken: str | None = None
    for a, b, visible in units:
        need = sum(advances[a:visible])
        full = sum(advances[a:b])
        if used + need <= limit:
            used += full
            continue
        if used > 0:                                    # 換到下一行再放
            lines += 1
            used = 0.0
        if need <= limit:
            used = full
            continue
        word = text[a:visible]                          # 整行都放不下的詞：逐字拆
        if broken is None and not all(is_wide(ch) for ch in word):
            broken = word
        for i in range(a, visible):
            if used + advances[i] > limit and used > 0:
                lines += 1
                used = 0.0
            used += advances[i]
        used += full - need
    return lines, broken


def line_height(size_pt: float, text: str = "") -> float:
    """一行的高度（pt）；含中文的行比較高。"""
    wide = any(is_wide(ch) for ch in text)
    return size_pt * (LINE_FACTOR_WIDE if wide else LINE_FACTOR)
