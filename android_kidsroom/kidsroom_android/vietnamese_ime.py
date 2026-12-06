"""Built-in Vietnamese Telex IME for Kivy TextInput on Android & Desktop.

Kivy's SDL2 TextInput on Android does not consistently support Android IME
composing spans (setComposingText), which prevents Gboard / Laban Key from
typing accented Vietnamese characters in Telex/VNI mode.

This module implements standard Vietnamese Telex rules directly in pure Python
so students and parents can type accented Vietnamese smoothly on any Android
touchscreen keyboard or external Bluetooth/USB keyboard.
"""

from __future__ import annotations

import unicodedata


# Vowel table: base -> (none, sắc, huyền, hỏi, ngã, nặng)
_VOWEL_TONES: dict[str, tuple[str, str, str, str, str, str]] = {
    "a": ("a", "á", "à", "ả", "ã", "ạ"),
    "ă": ("ă", "ắ", "ằ", "ẳ", "ẵ", "ặ"),
    "â": ("â", "ấ", "ầ", "ẩ", "ẫ", "ậ"),
    "e": ("e", "é", "è", "ẻ", "ẽ", "ẹ"),
    "ê": ("ê", "ế", "ề", "ể", "ễ", "ệ"),
    "i": ("i", "í", "ì", "ỉ", "ĩ", "ị"),
    "o": ("o", "ó", "ò", "ỏ", "õ", "ọ"),
    "ô": ("ô", "ố", "ồ", "ổ", "ỗ", "ộ"),
    "ơ": ("ơ", "ớ", "ờ", "ở", "ỡ", "ợ"),
    "u": ("u", "ú", "ù", "ủ", "ũ", "ụ"),
    "ư": ("ư", "ứ", "ừ", "ử", "ữ", "ự"),
    "y": ("y", "ý", "ỳ", "ỷ", "ỹ", "ỵ"),
}

_CHAR_INFO: dict[str, tuple[str, int, bool]] = {}
for _base, _forms in _VOWEL_TONES.items():
    for _tone_idx, _ch in enumerate(_forms):
        _CHAR_INFO[_ch] = (_base, _tone_idx, False)
        _CHAR_INFO[_ch.upper()] = (_base, _tone_idx, True)

_TONE_KEYS: dict[str, int] = {
    "s": 1,  # sắc
    "f": 2,  # huyền
    "r": 3,  # hỏi
    "x": 4,  # ngã
    "j": 5,  # nặng
    "z": 0,  # xóa dấu
}

_CIRCUMFLEX_MAP = {"a": "â", "e": "ê", "o": "ô"}
_CIRCUMFLEX_UNDO = {"â": "a", "ê": "e", "ô": "o"}
_HORN_MAP = {"u": "ư", "o": "ơ", "a": "ă"}
_HORN_UNDO = {"ư": "u", "ơ": "o", "ă": "a"}
_MODIFIED_VOWELS = {"â", "ê", "ô", "ơ", "ư", "ă"}


def _make_vowel(base: str, tone: int, is_upper: bool) -> str:
    ch = _VOWEL_TONES[base][tone]
    return ch.upper() if is_upper else ch


def _is_vietnamese_letter(ch: str) -> bool:
    return ch.isalpha()


def _strip_all_tones(chars: list[str]) -> tuple[list[str], int]:
    """Remove tones from all vowels in chars; return (new_chars, previous_tone_or_0)."""
    prev_tone = 0
    out = list(chars)
    for idx, ch in enumerate(out):
        info = _CHAR_INFO.get(ch)
        if info and info[1] != 0:
            prev_tone = info[1]
            out[idx] = _make_vowel(info[0], 0, info[2])
    return out, prev_tone


def _choose_tone_index(chars: list[str]) -> int | None:
    """Choose the standard Vietnamese vowel index to receive the tone mark."""
    vowel_indices = [i for i, ch in enumerate(chars) if ch in _CHAR_INFO]
    if not vowel_indices:
        return None

    lower_word = "".join(ch.lower() for ch in chars)

    # Ignore 'u' in 'qu' when followed by another vowel (quả, quốc, quyền)
    if lower_word.startswith("qu") and len(vowel_indices) >= 2 and vowel_indices[0] == 1:
        vowel_indices = vowel_indices[1:]
    # Ignore 'i' in 'gi' when followed by another vowel (giá, giới, giữ)
    elif lower_word.startswith("gi") and len(vowel_indices) >= 2 and vowel_indices[0] == 1:
        vowel_indices = vowel_indices[1:]

    if len(vowel_indices) == 1:
        return vowel_indices[0]

    # Prefer modified vowels (â, ê, ô, ơ, ư, ă). For 'ươ', prefer 'ơ'.
    modified = [i for i in vowel_indices if _CHAR_INFO[chars[i]][0] in _MODIFIED_VOWELS]
    if len(modified) == 1:
        return modified[0]
    if len(modified) >= 2:
        for i in modified:
            if _CHAR_INFO[chars[i]][0] == "ơ":
                return i
        return modified[-1]

    if len(vowel_indices) >= 3:
        return vowel_indices[1]

    # Exactly 2 plain vowels
    i1, i2 = vowel_indices[0], vowel_indices[1]
    has_final_consonant = i2 < len(chars) - 1
    if has_final_consonant:
        return i2

    pair = _CHAR_INFO[chars[i1]][0] + _CHAR_INFO[chars[i2]][0]
    if pair in {"oa", "oe"}:
        return i2
    # Open syllables like ai, ao, au, ay, eo, eu, ia, iu, oi, ua, ui, uy -> first vowel (mái, của, lũy)
    return i1


def _find_existing_tone_index(chars: list[str]) -> int | None:
    for i, ch in enumerate(chars):
        info = _CHAR_INFO.get(ch)
        if info and info[1] != 0:
            return i
    return None


def _rebalance_tone(chars: list[str]) -> list[str]:
    """If the word has a tone, move it to the updated ideal vowel position after vowel changes."""
    tone_idx = _find_existing_tone_index(chars)
    if tone_idx is None:
        return chars
    stripped, tone = _strip_all_tones(chars)
    target = _choose_tone_index(stripped)
    if target is None:
        return chars
    info = _CHAR_INFO[stripped[target]]
    stripped[target] = _make_vowel(info[0], tone, info[2])
    return stripped


def apply_telex_char(word: str, ch: str) -> str:
    """
    Apply one incoming character `ch` to the current word before the cursor using Telex rules.
    If `ch` is already an accented Unicode character or non-ASCII, appends directly (NFC normalized).
    """
    word = unicodedata.normalize("NFC", word)
    ch = unicodedata.normalize("NFC", ch)
    if not word or len(ch) != 1 or not ch.isascii() or not ch.isalpha():
        return word + ch
    if len(word) > 9:
        return word + ch

    lower_ch = ch.lower()
    chars = list(word)

    # 1. 'dd' -> 'đ' / 'Đ' (and undo 'đ' + 'd' -> 'dd')
    if lower_ch == "d":
        if chars[0] in ("d", "D"):
            chars[0] = "Đ" if chars[0] == "D" else "đ"
            return "".join(chars)
        if chars[-1] in ("d", "D"):
            chars[-1] = "Đ" if chars[-1] == "D" else "đ"
            return "".join(chars)
        if chars[0] in ("đ", "Đ") and len(chars) == 1:
            return ("D" if chars[0] == "Đ" else "d") + ch
        return word + ch

    # 2. Circumflex: aa -> â, ee -> ê, oo -> ô (and undo)
    if lower_ch in _CIRCUMFLEX_MAP:
        target_circumflex = _CIRCUMFLEX_MAP[lower_ch]
        for idx in range(len(chars) - 1, -1, -1):
            info = _CHAR_INFO.get(chars[idx])
            if not info:
                continue
            base, tone, is_upper = info
            if base == lower_ch:
                chars[idx] = _make_vowel(target_circumflex, tone, is_upper)
                chars = _rebalance_tone(chars)
                return "".join(chars)
            if base == target_circumflex:
                chars[idx] = _make_vowel(_CIRCUMFLEX_UNDO[base], tone, is_upper)
                return "".join(chars) + ch
        return word + ch

    # 3. Horn/Breve: uo + w -> ươ, u + w -> ư, o + w -> ơ, a + w -> ă (and undo)
    if lower_ch == "w":
        # Check 'uo' -> 'ươ' pair first
        for idx in range(len(chars) - 2, -1, -1):
            i1 = _CHAR_INFO.get(chars[idx])
            i2 = _CHAR_INFO.get(chars[idx + 1])
            if i1 and i2 and i1[0] in ("u", "ư") and i2[0] in ("o", "ơ"):
                if i1[0] == "ư" and i2[0] == "ơ":
                    chars[idx] = _make_vowel("u", i1[1], i1[2])
                    chars[idx + 1] = _make_vowel("o", i2[1], i2[2])
                    return "".join(chars) + ch
                chars[idx] = _make_vowel("ư", i1[1], i1[2])
                chars[idx + 1] = _make_vowel("ơ", i2[1], i2[2])
                chars = _rebalance_tone(chars)
                return "".join(chars)

        for idx in range(len(chars) - 1, -1, -1):
            info = _CHAR_INFO.get(chars[idx])
            if not info:
                continue
            base, tone, is_upper = info
            if base in _HORN_MAP:
                chars[idx] = _make_vowel(_HORN_MAP[base], tone, is_upper)
                chars = _rebalance_tone(chars)
                return "".join(chars)
            if base in _HORN_UNDO:
                chars[idx] = _make_vowel(_HORN_UNDO[base], tone, is_upper)
                return "".join(chars) + ch
        return word + ch

    # 4. Tone marks: s, f, r, x, j, z
    if lower_ch in _TONE_KEYS:
        new_tone = _TONE_KEYS[lower_ch]
        target = _choose_tone_index(chars)
        if target is None:
            return word + ch
        stripped, prev_tone = _strip_all_tones(chars)
        if new_tone == 0:
            if prev_tone == 0:
                return word + ch
            return "".join(stripped)
        if prev_tone == new_tone:
            # Typing the same tone key twice undoes the tone and inserts the literal letter
            return "".join(stripped) + ch
        info = _CHAR_INFO[stripped[target]]
        stripped[target] = _make_vowel(info[0], new_tone, info[2])
        return "".join(stripped)

    return word + ch


def apply_telex_to_text(prefix: str, incoming: str) -> str:
    """
    Given text `prefix` immediately before cursor and incoming string `incoming`,
    apply Telex composition to the trailing word of `prefix` and return the new prefix.
    """
    if not incoming:
        return prefix
    result = unicodedata.normalize("NFC", prefix)
    for ch in unicodedata.normalize("NFC", incoming):
        if not ch.isascii() or not ch.isalpha():
            result += ch
            continue
        # Extract trailing alphabetic word
        i = len(result)
        while i > 0 and _is_vietnamese_letter(result[i - 1]):
            i -= 1
        word = result[i:]
        if not word:
            result += ch
        else:
            result = result[:i] + apply_telex_char(word, ch)
    return result
