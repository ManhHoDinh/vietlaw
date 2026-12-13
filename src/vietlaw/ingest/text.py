"""Deterministic text normalization and hashing shared by parsing, chunking, and change detection."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_SPACE_CHARS = re.compile(r"[ \t  -   　]+")
_ZERO_WIDTH = re.compile(r"[​-‍﻿­]")
_MANY_NEWLINES = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    """NFC-normalize, unify whitespace and line endings, and trim each line.

    Keeps line structure (the parser needs it) and never changes letters, so legal wording is preserved.
    """
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
    text = _ZERO_WIDTH.sub("", text)
    # PDF fonts sometimes emit the Icelandic Eth (Ð/ð) for the Vietnamese Đ/đ; they look identical.
    text = text.replace("Ð", "Đ").replace("ð", "đ")
    lines = [_SPACE_CHARS.sub(" ", line).strip() for line in text.split("\n")]
    return _MANY_NEWLINES.sub("\n\n", "\n".join(lines)).strip()


def sha256_hex(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_hash(text: str) -> str:
    """Hash of normalized text, insensitive to whitespace and line-wrapping differences."""
    canonical = " ".join(normalize_text(text).split())
    return sha256_hex(canonical.encode("utf-8"))


def strip_accents(text: str) -> str:
    """Remove Vietnamese diacritics (đ -> d) for accent-insensitive matching."""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", stripped).replace("đ", "d").replace("Đ", "D")


def slugify(text: str) -> str:
    """ASCII slug: '45/2019/QH14' -> '45-2019-qh14', 'Chương IV' -> 'chuong-iv'."""
    ascii_text = strip_accents(text).lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")


_WORD = re.compile(r"\w+")


def word_tokens(text: str) -> list[str]:
    """Lower-cased word tokens; the single tokenizer shared by BM25 scoring and stored chunk lengths."""
    return _WORD.findall(text.lower())


def normalize_label(text: str) -> str:
    """Comparable form of a term label: NFC, lower case, single spaces. Accents are kept: "lương" is not "luong"."""
    return " ".join(unicodedata.normalize("NFC", text).lower().split())
