from __future__ import annotations

import io
import os
from unittest.mock import AsyncMock, patch

os.environ.setdefault("APP_SECRET", "pytest-ephemeral-signing-key-only")

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main as main_mod
from app.dm_client import _validate_public_https_url, LiveAPIError, parse_optional_eur_value, parse_returns_csv
from app.samples import SAMPLE_RETURNS_CSV

# Configure a deterministic test secret on the running metrics instance for unit tests
main_mod.metrics._test_secret = "unit-test-secret-xyz"
client = TestClient(main_mod.app)
TEST_HDR = {"X-DG-Test-Secret": "unit-test-secret-xyz"}


def _make_test_jpeg() -> bytes:
    im = Image.new("RGB", (640, 480), color=(210, 210, 210))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def test_healthz_get_and_head():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["service"] == "damagegate"
    r_head = client.head("/healthz")
    assert r_head.status_code == 200
    r_root_head = client.head("/")
    assert r_root_head.status_code == 200


def test_legacy_host_redirects_301():
    for host in ("returnguard.app.mintapis.com", "damagegate.app.mintapis.com"):
        r = client.get("/returngo-loop-addon?ref=x", headers={"Host": host}, follow_redirects=False)
        assert r.status_code == 301
        assert r.headers["location"] == "https://damagegate.decisionmodels.io/returngo-loop-addon?ref=x"


def test_legacy_host_serves_api_and_checkout_without_redirect():
    h = {"Host": "damagegate.app.mintapis.com"}
    for path in ("/api/v1/webhook/return-photo", "/api/v1/webhook/return-csv"):
        assert client.post(path, headers=h, json={}, follow_redirects=False).status_code == 401
    assert client.get("/api/v1/usage", headers=h, follow_redirects=False).status_code == 401
    assert client.get("/checkout/success?session_id=x", headers=h, follow_redirects=False).status_code == 200
    assert client.get("/static/samples/cracked-mug.jpg", headers=h, follow_redirects=False).status_code == 200


def test_html_404_page():
    r = client.get("/does-not-exist-xyz")
    assert r.status_code == 404
    assert "text/html" in r.headers["content-type"]
    assert "Page Not Found" in r.text


@pytest.mark.parametrize(
    "path,expected_snippet",
    [
        ("/", "Cut Manual Return Photo Reviews"),
        ("/shopify-return-damage-photo-verification", "Shopify Return Damage Photo Verification"),
        ("/returngo-loop-addon", "From $297 / mo"),
        ("/ecommerce-return-reason-audit", "Hidden SKU Quality Defects"),
        ("/return-fraud-check-calculator", "ROI Calculator"),
        ("/manage", "Manage Your DamageGate Subscription"),
        ("/impressum", "DE296812612"),
        ("/privacy", "MVK Data"),
        ("/terms", "MVK Data"),
    ],
)
def test_ssr_routes_seo_and_security_headers(path: str, expected_snippet: str):
    r = client.get(path, headers=TEST_HDR)
    assert r.status_code == 200
    body = r.text
    assert expected_snippet in body
    assert "<title>" in body
    assert 'rel="canonical"' in body
    assert "Strict-Transport-Security" in r.headers
    assert "Content-Security-Policy" in r.headers
    assert r.headers["X-Frame-Options"] == "DENY"


def test_sample_csv_parses_all_18_rows_cleanly_m8():
    rows, total, warnings = parse_returns_csv(SAMPLE_RETURNS_CSV, max_rows=100)
    assert total == 18
    assert len(rows) == 18
    assert warnings == []
    by_id = {r["order_id"]: r for r in rows}
    assert by_id["#10495"]["item_value_eur"] == 64.0
    assert "daily commute" in by_id["#10495"]["customer_comment"]
    assert by_id["#10498"]["item_value_eur"] == 139.0
    assert "Returning unworn" in by_id["#10498"]["customer_comment"]


def test_currency_parser_minor4():
    assert parse_optional_eur_value("1,299.00") == 1299.0
    assert parse_optional_eur_value("€79,50") == 79.5
    assert parse_optional_eur_value("nan") is None
    assert parse_optional_eur_value("inf") is None
    assert parse_optional_eur_value("") is None
    assert parse_optional_eur_value("-5") is None


def test_truncated_jpeg_returns_400_minor1():
    jpeg = _make_test_jpeg()
    truncated = jpeg[: len(jpeg) // 2]
    r = client.post(
        "/api/demo/photo",
        headers=TEST_HDR,
        files={"photo": ("trunc.jpg", truncated, "image/jpeg")},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_image"


def test_missing_or_nan_item_value_forces_human_review_m7():
    fake_dm_resp = (
        {
            "id": "dec_val",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "damage_consistent": {"type": "noul", "probability": 0.95},
                "photo_usable": {"type": "noul", "probability": 0.96},
                "routing_action": {"type": "choice", "choice": "auto_approve_low_value", "confidence": 0.95},
            },
            "usage": {"input_tokens": 600, "output_tokens": 0, "decisions": 3},
        },
        {"request_id": "dec_val", "region": "eu", "execution_region": "eu-fin", "model": "reax-1.5", "gateway_latency_ms": "120"},
        130,
    )
    with patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)):
        for bad_val in ("", "nan", "inf"):
            r = client.post(
                "/api/demo/photo",
                headers=TEST_HDR,
                data={"sample_id": "cracked-mug", "item_value_eur": bad_val},
            )
            assert r.status_code == 200
            d = r.json()
            assert d["decision"]["final_action"] == "human_review"
            assert d["decision"]["recommended_tag"] == "dg:human-review"
            assert d["deterministic_rules"]["value_unknown_guard_triggered"] is True


def test_public_test_query_cannot_bypass_rate_limit_m6():
    fake_dm_resp = (
        {
            "id": "dec_rl",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "damage_consistent": {"type": "noul", "probability": 0.8},
                "photo_usable": {"type": "noul", "probability": 0.9},
                "routing_action": {"type": "choice", "choice": "auto_approve_low_value", "confidence": 0.85},
            },
            "usage": {"input_tokens": 300, "output_tokens": 0, "decisions": 3},
        },
        {"request_id": "dec_rl", "region": "eu", "execution_region": "eu-fin", "model": "reax-1.5", "gateway_latency_ms": "100"},
        110,
    )
    with patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)):
        # Public ?test=1 and X-RG-Internal-Test: 1 MUST NOT bypass rate limit
        fake_ip = {"X-Forwarded-For": "203.0.113.55", "X-RG-Internal-Test": "1", "X-RG-RateLimit-Bucket": "attacker-bypass"}
        for _ in range(3):
            r = client.post("/api/demo/photo?test=1", headers=fake_ip, data={"sample_id": "cracked-mug"})
            assert r.status_code == 200
        r4 = client.post("/api/demo/photo?test=1", headers=fake_ip, data={"sample_id": "cracked-mug"})
        assert r4.status_code == 429


def test_commentless_csv_rows_marked_not_audited_m9():
    r = client.post(
        "/api/demo/csv",
        headers=TEST_HDR,
        data={"csv_text": "order_id,sku,product_title,return_reason,item_value_eur\n#1,SKU-A,Mug,Arrived damaged,24\n#2,SKU-A,Mug,Defective,24"},
    )
    assert r.status_code == 200
    d = r.json()
    assert d["summary"]["rows_evaluated_by_ai"] == 0
    assert d["summary"]["rows_not_audited"] == 2
    assert d["sku_heatmap"][0]["severity"] == "not_audited"


def test_billing_portal_requires_auth_m5():
    r = client.post("/api/billing/portal", data={"customer_id": "cus_fake123"})
    assert r.status_code == 401
    r2 = client.post("/api/billing/portal", data={"api_token": "dg_live_fake_bad"})
    assert r2.status_code == 401


def test_webhook_auth_before_body_validation_minor2():
    # Missing BOTH auth and body must return 401, never 422
    r = client.post("/api/v1/webhook/return-photo")
    assert r.status_code == 401
    r_json = client.post("/api/v1/webhook/return-photo", json={"photo_url": "https://example.com/a.jpg"})
    assert r_json.status_code == 401
    r_csv = client.post("/api/v1/webhook/return-csv")
    assert r_csv.status_code == 401


def test_ssrf_blocks_private_photo_urls_m1():
    for bad in ("http://example.com/a.jpg", "https://127.0.0.1/a.jpg", "https://localhost/a.jpg", "https://169.254.169.254/latest"):
        with pytest.raises(LiveAPIError):
            _validate_public_https_url(bad)


def test_paid_webhook_json_and_quota_enforcement_m1_m2():
    fake_sub = {
        "subscription_id": "sub_unit_quota_1",
        "customer_id": "cus_unit_1",
        "status": "active",
        "plan": "starter_49",
        "plan_name": "DamageGate Starter",
        "checks_per_month": 2,  # Tight cap for test
        "max_csv_batch_rows": 250,
    }
    fake_dm_resp = (
        {
            "id": "dec_wh",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "damage_consistent": {"type": "noul", "probability": 0.94},
                "photo_usable": {"type": "noul", "probability": 0.95},
                "routing_action": {"type": "choice", "choice": "auto_approve_low_value", "confidence": 0.93},
            },
            "usage": {"input_tokens": 600, "output_tokens": 0, "decisions": 3},
        },
        {"request_id": "dec_wh", "region": "eu", "execution_region": "eu-fin", "model": "reax-1.5", "gateway_latency_ms": "120"},
        130,
    )
    img_bytes = _make_test_jpeg()
    with (
        patch("app.main.verify_api_token", return_value=fake_sub),
        patch("app.main.fetch_photo_from_url", new=AsyncMock(return_value=img_bytes)),
        patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)),
    ):
        for i in range(2):
            r = client.post(
                "/api/v1/webhook/return-photo",
                headers={"Authorization": "Bearer dg_live_test"},
                json={
                    "photo_url": "https://cdn.example.com/mug.jpg",
                    "sku_code": "SKU-1",
                    "sku_title": "Mug",
                    "claimed_reason": "Arrived damaged",
                    "item_value_eur": 24.0,
                    "auto_approve_max_eur": 50.0,
                },
            )
            assert r.status_code == 200
            d = r.json()
            assert d["decision"]["recommended_tag"] == "dg:auto-approve"
            assert d["quota"]["used"] == i + 1
        # 3rd call hits monthly quota cap -> 429
        r3 = client.post(
            "/api/v1/webhook/return-photo",
            headers={"Authorization": "Bearer dg_live_test"},
            json={"photo_url": "https://cdn.example.com/mug.jpg", "item_value_eur": 24.0},
        )
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "monthly_quota_exceeded"


def test_auto_approve_max_eur_zero_and_bounds_r2_2():
    fake_sub = {
        "subscription_id": "sub_unit_ceil_1",
        "customer_id": "cus_unit_c1",
        "status": "active",
        "plan": "starter_49",
        "plan_name": "DamageGate Starter",
        "checks_per_month": 50,
        "max_csv_batch_rows": 250,
    }
    fake_dm_resp = (
        {
            "id": "dec_c",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "damage_consistent": {"type": "noul", "probability": 0.96},
                "photo_usable": {"type": "noul", "probability": 0.96},
                "routing_action": {"type": "choice", "choice": "auto_approve_low_value", "confidence": 0.96},
            },
            "usage": {"input_tokens": 600, "output_tokens": 0, "decisions": 3},
        },
        {"request_id": "dec_c", "region": "eu", "execution_region": "eu-fin", "model": "reax-1.5", "gateway_latency_ms": "120"},
        130,
    )
    img_bytes = _make_test_jpeg()
    with (
        patch("app.main.verify_api_token", return_value=fake_sub),
        patch("app.main.fetch_photo_from_url", new=AsyncMock(return_value=img_bytes)),
        patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)),
    ):
        # 0 and "0" MUST disable auto-approval
        for zero_val in (0, "0"):
            r = client.post(
                "/api/v1/webhook/return-photo",
                headers={"Authorization": "Bearer dg_live_test"},
                json={"photo_url": "https://cdn.example.com/mug.jpg", "item_value_eur": 15.0, "auto_approve_max_eur": zero_val},
            )
            assert r.status_code == 200
            d = r.json()
            assert d["decision"]["final_action"] == "human_review"
            assert d["deterministic_rules"]["high_value_threshold_eur"] == 0.0
            assert d["deterministic_rules"]["high_value_guard_triggered"] is True

        # Invalid or out-of-range values MUST return 400
        for bad_val in (-5, "abc", 1000, "1000"):
            r = client.post(
                "/api/v1/webhook/return-photo",
                headers={"Authorization": "Bearer dg_live_test"},
                json={"photo_url": "https://cdn.example.com/mug.jpg", "item_value_eur": 15.0, "auto_approve_max_eur": bad_val},
            )
            assert r.status_code == 400
            assert r.json()["error"]["code"] == "invalid_auto_approve_max_eur"


def test_sqlite_rate_limit_shared_across_workers_r2_1(tmp_path):
    from starlette.requests import Request as StarletteRequest
    from app.metrics import MetricsAndRateLimiter

    w1 = MetricsAndRateLimiter(str(tmp_path), test_secret="s", hash_salt="salt")
    w2 = MetricsAndRateLimiter(str(tmp_path), test_secret="s", hash_salt="salt")
    req = StarletteRequest({"type": "http", "headers": [(b"x-forwarded-for", b"198.51.100.42")], "query_string": b""})

    results = [
        w1.check_rate_limit(req, "photo_demo", 3)[0],
        w2.check_rate_limit(req, "photo_demo", 3)[0],
        w1.check_rate_limit(req, "photo_demo", 3)[0],
        w2.check_rate_limit(req, "photo_demo", 3)[0],
        w1.check_rate_limit(req, "photo_demo", 3)[0],
    ]
    assert results == [True, True, True, False, False]


def test_empty_app_secret_fails_closed():
    from app.config import Settings
    from app.billing import derive_api_token, verify_api_token, verify_portal_token

    empty_s = Settings(app_secret="")
    with pytest.raises(RuntimeError):
        derive_api_token(empty_s, "sub_123")
    assert verify_api_token(empty_s, "dg_live_sub_123_deadbeef") is None
    assert verify_portal_token(empty_s, "cus_1.sub_1.9999999999.deadbeef") is None


