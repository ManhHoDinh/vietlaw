"""Built-in legal sources. Registration is idempotent; existing rows are left as configured."""

from __future__ import annotations

from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import SourceType, TrustLevel
from vietlaw.sources import congbao

MANUAL_SOURCE_ID = "manual"

DEFAULT_SOURCES: list[dict[str, object]] = [
    {
        "id": congbao.SOURCE_ID,
        "name": congbao.SOURCE_NAME,
        "url": congbao.BASE_URL,
        "source_type": SourceType.OFFICIAL_PORTAL,
        "trust_level": TrustLevel.OFFICIAL,
        "allowed_hosts": sorted(congbao.ALLOWED_HOSTS),
        "monitoring_strategy": {
            "kind": "listing",
            "listings": ["/van-ban-dang-cong-bao/luat-l13.htm", "/van-ban-dang-cong-bao/nghi-dinh-l1.htm"],
            "min_interval_seconds": 1.0,
        },
    },
    {
        "id": MANUAL_SOURCE_ID,
        "name": "Manual upload",
        "url": None,
        "source_type": SourceType.MANUAL_UPLOAD,
        "trust_level": TrustLevel.MEDIUM,
        "allowed_hosts": [],
        "monitoring_strategy": {"kind": "none"},
        "enabled": True,
    },
]


def ensure_default_sources(session: Session) -> list[str]:
    created: list[str] = []
    for spec in DEFAULT_SOURCES:
        if session.get(m.LegalSource, spec["id"]) is None:
            session.add(m.LegalSource(**spec))
            created.append(str(spec["id"]))
    session.flush()
    return created
