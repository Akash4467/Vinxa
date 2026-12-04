"""Script-independent word keys, so Hinglish can be scored whichever script each word is in.

"plan" and "प्लान", "meeting" and "मीटिंग", "aaj" and "आज" get the same key. Devanagari is first
romanized (inherent vowel dropped at the end of a word, as Hindi is spoken), then both sides lose
the spelling differences romanization varies on: vowel length, aspiration, w/v, ph/f, a final
silent e.

shortcut: approximate. Some different words share a key (कर and करे), and some same words do not:
Hindi's dropped inner vowels ("kamra" for कमरा) and English spelling ("friday" for फ्राइडे). Use it
beside the exact WER, never instead of it.
"""

import re

CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j",
    "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t",
    "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh",
    "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v", "श": "sh", "ष": "sh",
    "स": "s", "ह": "h",
}  # fmt: skip
WITH_NUKTA = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f"}
VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu", "ऋ": "ri", "ए": "e",
    "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}  # fmt: skip
SIGNS = {
    "ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri", "े": "e", "ै": "ai",
    "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}  # fmt: skip
NASALS = {"ं": "n", "ँ": "n", "ः": "h"}
VIRAMA, NUKTA = "्", "़"
DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def romanize(word: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(word):
        ch = word[i]
        if ch in CONSONANTS:
            nukta = word[i + 1 : i + 2] == NUKTA
            out.append(WITH_NUKTA.get(ch, CONSONANTS[ch]) if nukta else CONSONANTS[ch])
            i += 1 + nukta
            following = word[i : i + 1]
            if following in SIGNS:
                out.append(SIGNS[following])
                i += 1
            elif following == VIRAMA:
                i += 1
            elif i < len(word):  # the inherent vowel, silent at the end of a word
                out.append("a")
            continue
        out.append(VOWELS.get(ch) or SIGNS.get(ch) or NASALS.get(ch) or ch)
        i += 1
    return "".join(out).translate(DIGITS)


def sound_key(word: str) -> str:
    key = romanize(word.casefold())
    key = re.sub(r"c(?!h)", "k", key).replace("ph", "f").replace("w", "v").replace("q", "k")
    key = re.sub(r"(?<=[bcdfgjklmnpqrstvxz])h", "", key)  # aspiration: kh, bh, th, sh, ch...
    key = re.sub(r"([bcdfgjklmnpqrstvxz])\1+", r"\1", key)  # doubled consonants
    key = re.sub(r"y(?![aeiou])", "i", key)
    # Vowel length is spelled differently in each script (ee, ii, i); vowel quality is kept, so
    # का (kaa) and की (kii) stay different words.
    key = key.replace("ee", "i").replace("oo", "u")
    key = re.sub(r"([aeiou])\1+", r"\1", key)
    return re.sub(r"(?<=[bcdfgjklmnprstvz])e$", "", key) if len(key) >= 4 else key  # phone
