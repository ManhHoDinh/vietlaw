"""Redaction of secrets and personal data (M7): what is masked, what legal text must keep, and settings secrets."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from vietlaw.config import Settings
from vietlaw.redaction import REDACTED, is_sensitive_key, redact, redact_text

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
BASE64 = "Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZmdoaWprbG1ub3A"

POSITIVES: list[tuple[str, str, str]] = [
    # (text, the secret part that must disappear, the placeholder that must appear)
    ("khoá của tôi là sk-abcdefghijklmnopqrstuvwx nhé", "sk-abcdefghijklmnopqrstuvwx", "[redacted:api_key]"),
    ("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWx", "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWx", "[redacted:api_key]"),
    ("sk-test-123456789012345678901234", "123456789012345678901234", "[redacted:api_key]"),
    ("google AIzaSyA1234567890abcdefghijklmnopqrstuv", "AIzaSyA1234567890abcdefghijklmnopqrstuv", "[redacted:api_key]"),
    ("Authorization: Bearer abc.def-ghi_jkl123456", "abc.def-ghi_jkl123456", "Bearer [redacted:token]"),
    (f"jwt {JWT}", JWT, "[redacted:jwt]"),
    ("gọi với api_key=hunter2hunter2 nhé", "hunter2hunter2", "api_key=[redacted:secret]"),
    ("url?token=abc123&x=1", "abc123", "token=[redacted:secret]"),
    ("password: Tr0ub4dor", "Tr0ub4dor", "password: [redacted:secret]"),
    ('{"client_secret": "s3cr3tvalue"}', "s3cr3tvalue", "[redacted:secret]"),
    ("hash 0123456789abcdef0123456789abcdef", "0123456789abcdef0123456789abcdef", "[redacted:secret]"),
    (f"blob {BASE64}=", BASE64, "[redacted:secret]"),
    ("postgresql://vietlaw:s3cret@db.example.com:5432/x", "vietlaw:s3cret", "postgresql://[redacted:credentials]@db"),
    ("https://user:pass@host.example.com/path", "user:pass", "https://[redacted:credentials]@host.example.com/path"),
    ("liên hệ nguyen.van.a@example.com.vn để biết", "nguyen.van.a@example.com.vn", "[redacted:email]"),
    ("số điện thoại 0912345678.", "0912345678", "[redacted:phone]"),
    ("gọi 0912 345 678 hoặc 0912.345.678", "345", "[redacted:phone]"),
    ("gọi +84912345678", "84912345678", "[redacted:phone]"),
    ("gọi +84 912 345 678", "912 345 678", "[redacted:phone]"),
    ("CMND 123456789 cấp năm 2010", "123456789", "[redacted:id_number]"),
    ("CCCD số 001099012345, cấp tại Hà Nội", "001099012345", "[redacted:id_number]"),
]  # fmt: skip


@pytest.mark.parametrize(("text", "secret", "placeholder"), POSITIVES)
def test_secrets_and_personal_data_are_masked(text: str, secret: str, placeholder: str) -> None:
    result = redact_text(text)
    assert secret not in result
    assert placeholder in result


NEGATIVES: list[str] = [
    "Bộ luật Lao động số 45/2019/QH14",
    "Nghị định 145/2020/NĐ-CP ngày 14 tháng 12 năm 2020",
    "Thông tư 09/2020/TT-BLĐTBXH và Quyết định 28/2021/QĐ-TTg",
    "có hiệu lực từ ngày 01/01/2021, tức 2021-01-01 (01-01-2021)",
    "ngày 01 tháng 01 năm 2021",
    "Khoản 1 Điều 113; điểm a khoản 2 Điều 35; Điều 1000",
    "mức lương cơ sở 1.800.000 đồng/tháng, phạt từ 20.000.000 đồng đến 40.000.000 đồng",
    "phạt 100000000 đồng hoặc 150000000 VND; tối đa 200000000000 đồng",
    "tăng 7,5% so với năm 2023; 1.234.567,89 đồng",
    "ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1",
    "ver:145-2020-nd-cp:2021-02-01#dieu-58/khoan-2/diem-a",
    "work:45-2019-qh14 doc:45-2019-qh14 idx-20261129-092858",
    "3f2b8c1e-9d4a-4b7c-8e21-123456789012",
    "run 00000000-0000-4000-8000-000000000000 finished",
    "https://congbao.chinhphu.vn/van-ban/luat-so-45-2019-qh14-bo-luat-lao-dong-nam-2019-12345.htm",
    "hybrid_search_legal get_version_as_of_date verify_claim_against_provision",
    "input_tokens 1200, output_tokens 300",
    "Người lao động được nghỉ 14 ngày làm việc; thời hạn 36 tháng; 12 ngày",
    "năm 2019, năm 2021 và giai đoạn 2021-2025",
    "2026-11-29T09:28:58.123456+00:00",
]


@pytest.mark.parametrize("text", NEGATIVES)
def test_legal_text_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


def test_random_uuid_run_ids_survive() -> None:
    for _ in range(200):
        value = str(uuid.uuid4())
        assert redact_text(value) == value


def test_redact_walks_nested_structures() -> None:
    value: dict[Any, Any] = {
        "question": "email tôi là a.b@example.com",
        "steps": [{"args": {"query": "gọi 0912345678"}, "summary": ("sk-abcdefghijklmnopqrstuvwx", 3)}],
        "count": 123456789,  # numbers are not strings: left as they are
        "nothing": None,
        "ok": True,
        1: "key 1",
    }
    result = redact(value)
    assert result["question"] == "email tôi là [redacted:email]"
    assert result["steps"][0]["args"]["query"] == "gọi [redacted:phone]"
    assert result["steps"][0]["summary"] == ("[redacted:api_key]", 3)
    assert result["count"] == 123456789 and result["nothing"] is None and result["ok"] is True
    assert result[1] == "key 1"
    assert value["question"].endswith("a.b@example.com")  # the input is not modified


def test_sensitive_keys_lose_their_value_but_token_counts_are_kept() -> None:
    value = {
        "api_key": "plain-words",
        "OPENAI_APIKEY": "x",
        "Authorization": "Bearer abcdefgh12345",
        "db_password": "p",
        "client_secret": {"nested": "value"},
        "admin_api_token": ["a", "b"],
        "usage": {"input_tokens": 1200, "output_tokens": 300, "plan_tokens": 80, "requests": 3},
        "model": "anthropic:claude",
    }
    result = redact(value)
    for key in ("api_key", "OPENAI_APIKEY", "Authorization", "db_password", "client_secret", "admin_api_token"):
        assert result[key] == REDACTED
    assert result["usage"] == {"input_tokens": 1200, "output_tokens": 300, "plan_tokens": 80, "requests": 3}
    assert result["model"] == "anthropic:claude"
    assert is_sensitive_key("access_token") and not is_sensitive_key("max_tokens")


def test_redaction_is_idempotent() -> None:
    for text, _secret, _placeholder in POSITIVES:
        once = redact_text(text)
        assert redact_text(once) == once
    combined = " | ".join(text for text, _s, _p in POSITIVES) + " | " + " | ".join(NEGATIVES)
    once = redact_text(combined)
    assert redact_text(once) == once
    nested = {"a": [combined, {"token": "x", "b": (combined,)}]}
    assert redact(redact(nested)) == redact(nested)


def test_settings_never_print_their_secrets() -> None:
    """Secrets are SecretStr: logging the settings object, its repr or its JSON dump cannot leak them."""
    llm_key, admin_token, anthropic_key = "sk-test-123456789012345678901234", "tok-admin-secret", "sk-ant-zzzzzzzzzzzz"
    # llm_api_key and anthropic_api_key are only read through their aliases (the environment variable names).
    aliased: dict[str, Any] = {"VIETLAW_LLM_API_KEY": llm_key, "ANTHROPIC_API_KEY": anthropic_key}
    settings = Settings(_env_file=None, admin_api_token=admin_token, **aliased)  # pyright: ignore[reportCallIssue, reportArgumentType]
    assert settings.llm_api_key is not None and settings.llm_api_key.get_secret_value() == llm_key
    assert settings.admin_api_token is not None and settings.admin_api_token.get_secret_value() == admin_token
    assert settings.anthropic_api_key is not None

    printed = [
        repr(settings),
        str(settings),
        settings.model_dump_json(),
        json.dumps(settings.model_dump(mode="json"), default=str),
        str(settings.model_dump()),
        f"{settings.llm_api_key} {settings.admin_api_token!r}",
    ]
    for text in printed:
        for secret in (llm_key, admin_token, anthropic_key):
            assert secret not in text
    # And if a secret is ever written into free text, redaction masks it.
    assert llm_key not in redact_text(f"calling the model with {llm_key}")
