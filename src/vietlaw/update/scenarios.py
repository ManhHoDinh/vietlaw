"""Synthetic laws and fault injectors for the update demo, the benchmark and the tests (not real laws).

"Luật Thử nghiệm" (1/2010/QH12) is in force; later documents replace it, amend it or repeal it. The fault
injectors make transient failures happen on purpose, so retry, dead-lettering and resume can be shown.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from qdrant_client import QdrantClient

from vietlaw.retrieval.embedding import HashingEmbedder, Vector

LAW_OLD = """\
QUỐC HỘI
Luật số: 1/2010/QH12
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Chương I
QUY ĐỊNH CHUNG
Điều 1. Thời gian nghỉ
Người lao động được nghỉ 12 ngày.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2011.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2010.
"""

# Same number, one changed provision (a correction, or a new text under the old number: a reviewer decides).
LAW_OLD_CHANGED = LAW_OLD.replace("nghỉ 12 ngày", "nghỉ 13 ngày")

LAW_REPLACING = """\
QUỐC HỘI
Luật số: 2/2020/QH14
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Chương I
QUY ĐỊNH CHUNG
Điều 1. Thời gian nghỉ
1. Người lao động được nghỉ 14 ngày.
2. Xem thêm Luật số 1/2010/QH12.
Điều 2. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2021.
2. Luật Thử nghiệm số 1/2010/QH12 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành.
Luật này đã được Quốc hội thông qua ngày 20 tháng 11 năm 2020.
"""

LAW_AMENDING = """\
QUỐC HỘI
Luật số: 3/2025/QH15
LUẬT
SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA LUẬT THỬ NGHIỆM
Căn cứ Hiến pháp;
Quốc hội ban hành Luật sửa đổi, bổ sung một số điều của Luật Thử nghiệm số 1/2010/QH12.
Điều 1. Sửa đổi, bổ sung một số điều của Luật Thử nghiệm
1. Thay thế cụm từ “12 ngày” bằng cụm từ “13 ngày” tại Điều 1.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2026.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2025.
"""

LAW_REPEALING = """\
QUỐC HỘI
Luật số: 5/2025/QH15
LUẬT
BÃI BỎ LUẬT THỬ NGHIỆM
Căn cứ Hiến pháp;
Điều 1. Bãi bỏ văn bản
Luật Thử nghiệm số 1/2010/QH12 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 07 năm 2025.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2025.
"""

LAW_UNRELATED = """\
QUỐC HỘI
Luật số: 7/2022/QH15
LUẬT
THƯ VIỆN THỬ NGHIỆM
Căn cứ Hiến pháp;
Điều 1. Phạm vi điều chỉnh
Luật này quy định về thư viện công cộng thử nghiệm.
Điều 2. Giờ mở cửa
Thư viện mở cửa từ 8 giờ đến 17 giờ các ngày làm việc.
Điều 3. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2023.
Luật này đã được Quốc hội thông qua ngày 15 tháng 6 năm 2022.
"""

NOT_A_LAW = "Xin chào, đây không phải là văn bản pháp luật mà chỉ là một ghi chú."

# A provincial number with no issuer in the header: the same number exists in every province, so identity cannot
# be grounded and the document must not be merged into any work.
LOCAL_WITHOUT_ISSUER = """\
Số: 01/2024/QĐ-UBND
QUYẾT ĐỊNH
VỀ VIỆC THỬ NGHIỆM
Căn cứ Luật Tổ chức chính quyền địa phương;
Điều 1. Phạm vi
Quyết định này quy định việc thử nghiệm.
Điều 2. Hiệu lực thi hành
Quyết định này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2025.
"""


class FlakyEmbedder(HashingEmbedder):
    """Fails the next ``fail_times`` document-encoding calls with a transient error; counts what it encodes."""

    def __init__(self, fail_times: int = 0) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.encoded_texts = 0

    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[Vector]:
        if prompt_name == self.document_prompt and texts:
            if self.fail_times > 0:
                self.fail_times -= 1
                raise ConnectionError("embedding service unavailable (injected)")
            self.encoded_texts += len(texts)
        return super().encode(texts, prompt_name=prompt_name)


class FlakyQdrant(QdrantClient):
    """An in-memory Qdrant whose next ``fail_upserts`` upserts fail with a transient error."""

    def __init__(self) -> None:
        super().__init__(":memory:")
        self.fail_upserts = 0

    def upsert(self, collection_name: str, *args: Any, **kwargs: Any) -> Any:
        if self.fail_upserts > 0:
            self.fail_upserts -= 1
            raise ConnectionError("vector store unavailable (injected)")
        return super().upsert(collection_name, *args, **kwargs)
