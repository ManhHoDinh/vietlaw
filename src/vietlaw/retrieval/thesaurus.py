"""Concept expansion: everyday words people use → the terms the law uses (query expansion for lexical search).

People ask about "nghỉ phép" and "tăng ca"; the Labour Code says "nghỉ hằng năm" and "làm thêm giờ". Dense
retrieval often bridges this; BM25 cannot. Each entry adds the legal wording to the lexical query at a reduced
weight, so the user's own words still count most.

Kept deliberately small and general. Entries were chosen from common usage and the dev split only; whoever adds
one should not look at the test split (the author of these entries also wrote the test queries, so test results
for expansion are reported with that caveat). Matching is accent-free on whole words.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from vietlaw.retrieval.lexical import STOPWORDS, WeightedTerm, tokenize
from vietlaw.retrieval.query import plain_text

# accent-free trigger phrase -> legal wording added to the lexical query
CONCEPTS: dict[str, tuple[str, ...]] = {
    "nghi phep": ("nghỉ hằng năm",),
    "phep nam": ("nghỉ hằng năm",),
    "nghi de": ("thai sản", "sinh con"),
    "tang ca": ("làm thêm giờ",),
    "ot": ("làm thêm giờ",),
    "ca dem": ("ban đêm",),
    "duoi viec": ("đơn phương chấm dứt hợp đồng lao động", "sa thải"),
    "cho nghi viec": ("đơn phương chấm dứt hợp đồng lao động",),
    "xin nghi viec": ("đơn phương chấm dứt hợp đồng lao động",),
    # not "nghi viec" alone: it is also "nghỉ việc riêng" and "nghỉ việc hưởng chế độ ốm đau"
    "cong ty": ("người sử dụng lao động",),
    "doanh nghiep": ("người sử dụng lao động",),
    "sep": ("người sử dụng lao động",),
    "chu lao dong": ("người sử dụng lao động",),
    "nhan vien": ("người lao động",),
    "cong nhan": ("người lao động",),
    "ky hop dong": ("giao kết hợp đồng lao động",),
    "luong huu": ("hưu trí",),
    "rut bao hiem": ("bảo hiểm xã hội một lần",),
    "rut bhxh": ("bảo hiểm xã hội một lần",),
    "qua doi": ("tử tuất", "chết"),  # not "mất": accent-free it is also "mất việc làm"
    "dam cuoi": ("kết hôn",),
    "cuoi vo": ("kết hôn",),
    "cuoi chong": ("kết hôn",),
    "nguoi nuoc ngoai": ("lao động nước ngoài", "giấy phép lao động"),
    "bi om": ("ốm đau",),
    "nghi om": ("ốm đau",),
}


@dataclass(frozen=True, slots=True)
class Expansion:
    trigger: str
    terms: tuple[str, ...]


def expansions(query: str) -> list[Expansion]:
    plain = f" {plain_text(re.sub(r'[^\w]+', ' ', query))} "
    found: list[Expansion] = []
    for trigger, terms in CONCEPTS.items():
        if f" {trigger} " in plain:
            found.append(Expansion(trigger, terms))
    return found


def expansion_terms(query: str, weight: float = 0.5) -> tuple[list[WeightedTerm], list[Expansion]]:
    """Weighted lexical terms for the expansions that fire, skipping words the query already contains."""
    present = set(tokenize(query))
    found = expansions(query)
    weights: dict[str, float] = {}
    for expansion in found:
        for phrase in expansion.terms:
            for token in tokenize(phrase):
                if token in STOPWORDS or token in present:
                    continue
                weights[token] = max(weights.get(token, 0.0), weight)
    return [WeightedTerm(token, w) for token, w in weights.items()], found
