"""Arabic text helpers: normalisation for matching, digit folding, masking of personal numbers."""

from __future__ import annotations

import re

_TASHKEEL = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩]")


def fold_digits(s: str) -> str:
    """Arabic-Indic and Persian digits to ASCII digits."""
    return s.translate(_DIGITS)


def clean_input(s: str) -> str:
    """Remove control and bidi-override characters (used to hide text from people), collapse spaces."""
    s = _CONTROL.sub("", s or "")
    return re.sub(r"[ \t]+", " ", s).strip()


def normalize(s: str) -> str:
    """Loose form for matching: no diacritics or tatweel, one alef, ya and ha forms, ASCII digits, lower case."""
    s = fold_digits(s or "")
    s = _TASHKEEL.sub("", s).replace("ـ", "")
    s = re.sub("[إأآٱ]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return re.sub(r"\s+", " ", s.lower()).strip()


def tokens(s: str) -> list[str]:
    """Normalised word tokens, with the Arabic definite article and a few clitics stripped."""
    out = []
    for w in re.findall(r"\w+", normalize(s)):
        for p in ("وال", "بال", "فال", "كال", "لل", "ال"):
            if w.startswith(p) and len(w) - len(p) >= 2:
                w = w[len(p):]
                break
        out.append(w)
    return out


# Saudi kinds are 10 digits: national ID starts 1, Iqama 2, border number (visitors) 3 or 4. A GCC citizen's ID is
# 8-15 digits (only looked for when the clinic accepts it: it looks like any long number). A passport keeps its
# letters: «A12345678», «AB1234567», «P1234567A». A child without any ID gets a file number of the same shape.
# Mobile: 05xxxxxxxx or +9665xxxxxxxx.
# People type numbers in groups: «1012 345 678», «1012-345-678», «055 123 4567», «+966 55 123 4567», digit by digit
# from a voice note «1 0 1 2 ...». Groups joined by ONE space, dash or dot (the same one all along) are read as one
# number (_numbers below); dates (1990-01-31) and times (10:00) never are.
_PASSPORT = re.compile(r"(?<![A-Za-z\d])[A-Za-z]{1,2}\d{6,8}[A-Za-z]?(?![A-Za-z\d])")
ID_KINDS = ("national", "iqama", "border", "gcc", "passport", "none")
_SEPS = " -."
_SHAPES = {"phone": re.compile(r"(?:00966|966|0)5\d{8}"), "nid": re.compile(r"[1-4]\d{9}"),
           "gcc": re.compile(r"[1-9]\d{7,14}"), "long": re.compile(r"\d{11,15}")}


def _chains(s: str) -> list[list[tuple[int, int]]]:
    """Runs of digit groups, each joined to the next by exactly one space, dash or dot."""
    out: list[list[tuple[int, int]]] = []
    for m in re.finditer(r"\d+", s):
        if out and m.start() - out[-1][-1][1] == 1 and s[m.start() - 1] in _SEPS:
            out[-1].append(m.span())
        else:
            out.append([m.span()])
    return out


def _date_like(s: str, groups: list[tuple[int, int]]) -> bool:
    n = [b - a for a, b in groups]
    return len(n) == 3 and ((n[0] == 4 and n[1] <= 2 and n[2] <= 2) or (n[0] <= 2 and n[1] <= 2 and n[2] == 4))


def _numbers(s: str, kinds: tuple[str, ...]) -> list[tuple[str, int, int, str]]:
    """Phone and ID-like numbers in `s` (digits already folded), typed whole or in groups: (shape, start, end, digits).
    Phones are taken first, so their digits never become part of an ID; a number after «+» is a phone, never an ID."""
    found: list[tuple[str, int, int, str]] = []
    for chain in _chains(s):
        used = [False] * len(chain)
        seps = [s[chain[k][1]] for k in range(len(chain) - 1)]
        for shape in ("phone", "intl") + kinds:
            for i in range(len(chain)):
                if used[i] or (chain[i][0] and s[chain[i][0] - 1].isascii() and s[chain[i][0] - 1].isalpha()):
                    continue   # part of a passport or a code like «A1234567»
                plus = chain[i][0] > 0 and s[chain[i][0] - 1] == "+"
                if plus != (shape == "intl") and not (plus and shape == "phone"):
                    continue
                ends = [j for j in range(i, min(len(chain), i + 15))
                        if all(not used[k] for k in range(i, j + 1)) and all(seps[k] == seps[i] for k in range(i, j))]
                if shape in ("gcc", "long", "intl"):
                    ends.reverse()   # the longest number that fits (an Emirates ID «784-1990-1234567-1»)
                for j in ends:
                    digits = "".join(s[a:b] for a, b in chain[i:j + 1])
                    ok = 8 <= len(digits) <= 15 if shape == "intl" else bool(_SHAPES[shape].fullmatch(digits))
                    if not ok or (j > i and _date_like(s, chain[i:j + 1])):
                        continue
                    if shape == "gcc" and re.fullmatch(r"(?:00)?9665\d{8}", digits):
                        continue
                    for k in range(i, j + 1):
                        used[k] = True
                    found.append((shape, chain[i][0] - plus, chain[j][1], digits))
                    break
    return sorted(found, key=lambda f: f[1])


def _hide(m: re.Match) -> str:
    return m.group(0)[:2] + "******" + m.group(0)[-2:]


def mask_personal(s: str) -> str:
    """Hide ID numbers (every kind) and phone numbers before anything is written to the log or the history, whether
    typed whole or in groups («1012 345 678», «055-123-4567»)."""
    s = fold_digits(s or "")
    for shape, a, b, _ in reversed(_numbers(s, ("nid", "long"))):
        raw = s[a:b]
        s = s[:a] + (raw[:3] + "*****" + raw[-2:] if shape == "phone" else raw[:2] + "******" + raw[-2:]) + s[b:]
    return _PASSPORT.sub(_hide, s)


def id_kind(number: str) -> str | None:
    """The kind of an already normalised ID number (see normalize_national_id), or None if it is no ID at all."""
    if re.fullmatch(r"1\d{9}", number):
        return "national"
    if re.fullmatch(r"2\d{9}", number):
        return "iqama"
    if re.fullmatch(r"[34]\d{9}", number):
        return "border"
    if re.fullmatch(r"[A-Z]{1,2}\d{6,8}[A-Z]?", number):
        return "passport"
    if re.fullmatch(r"[1-9]\d{7,14}", number) and not re.fullmatch(r"9665\d{8}", number):
        return "gcc"
    return None


def find_ids(s: str, kinds) -> list[tuple[str, str, str]]:
    """Every ID number in a message: (kind, number as stored, text as written). Saudi kinds and passports are always
    found (so they can be taken out of the message even when the clinic does not accept them); GCC numbers only when
    `kinds` has "gcc". Phone numbers are never taken for an ID. Numbers typed in groups («1012 345 678»,
    «1012-345-678») are found too: the number is stored as digits, the text as written is what the caller replaces."""
    s = fold_digits(s or "")
    nums = _numbers(s, ("nid", "gcc") if "gcc" in kinds else ("nid",))
    out = [(id_kind(d), d, s[a:b]) for shape, a, b, d in nums if shape == "nid"]
    for m in _PASSPORT.finditer(s):
        raw = m.group(0)
        if id_kind(raw.upper()) and not any(raw in o[2] for o in out):
            out.append((id_kind(raw.upper()), raw.upper(), raw))
    out += [(id_kind(d), d, s[a:b]) for shape, a, b, d in nums if shape == "gcc" and id_kind(d)]
    return out


def find_phones(s: str) -> list[tuple[str, str]]:
    """Mobile numbers in a message, whole or in groups («055 123 4567», «+966 55 123 4567»): (text as written after
    digit folding, the number with «+» for an international one). IDs are never taken for a phone (_numbers)."""
    s = fold_digits(s or "")
    return [(s[a:b], ("+" if shape == "intl" else "") + d) for shape, a, b, d in _numbers(s, ()) if shape in ("phone", "intl")]


def find_national_id(s: str) -> str | None:
    found = [f for f in find_ids(s, ()) if f[0] != "passport"]
    return found[0][1] if found else None
