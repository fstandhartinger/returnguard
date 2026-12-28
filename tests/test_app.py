from __future__ import annotations

import io
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app


client = TestClient(app)


def _make_test_jpeg() -> bytes:
    im = Image.new("RGB", (640, 480), color=(210, 210, 210))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["model"] == "reax-1.5"
    assert data["region"] == "eu"


@pytest.mark.parametrize(
    "path,expected_snippet",
    [
        ("/", "Verify Return Damage Photos"),
        ("/shopify-return-damage-photo-verification", "Shopify Return Damage Photo Verification"),
        ("/returngo-loop-addon", "ReturnGO"),
        ("/ecommerce-return-reason-audit", "Hidden SKU Quality Defects"),
        ("/return-fraud-check-calculator", "ROI Calculator"),
        ("/impressum", "DE296812612"),
        ("/privacy", "Zero-Retention"),
        ("/terms", "Human-in-the-Loop"),
    ],
)
def test_ssr_routes_and_seo_meta(path: str, expected_snippet: str):
    r = client.get(path, headers={"X-RG-Internal-Test": "1"})
    assert r.status_code == 200
    body = r.text
    assert expected_snippet in body
    assert "<title>" in body
    assert 'rel="canonical"' in body
    assert 'property="og:image"' in body
    assert "X-Content-Type-Options" in r.headers
    assert r.headers["X-Frame-Options"] == "DENY"


def test_robots_and_sitemap():
    r_rob = client.get("/robots.txt")
    assert r_rob.status_code == 200
    assert "Sitemap:" in r_rob.text

    r_sm = client.get("/sitemap.xml")
    assert r_sm.status_code == 200
    for slug in (
        "/shopify-return-damage-photo-verification",
        "/returngo-loop-addon",
        "/ecommerce-return-reason-audit",
        "/return-fraud-check-calculator",
    ):
        assert slug in r_sm.text


def test_photo_demo_invalid_file_rejected():
    r = client.post(
        "/api/demo/photo",
        headers={"X-RG-Internal-Test": "1"},
        files={"photo": ("bad.txt", b"not-an-image", "text/plain")},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_image"


def test_photo_demo_with_mocked_upstream_and_value_guard():
    fake_dm_resp = (
        {
            "id": "dec_test_123",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "damage_consistent": {"type": "noul", "probability": 0.91},
                "photo_usable": {"type": "noul", "probability": 0.94},
                "routing_action": {
                    "type": "choice",
                    "choice": "auto_approve_low_value",
                    "confidence": 0.89,
                    "probabilities": {
                        "auto_approve_low_value": 0.89,
                        "request_clearer_photo": 0.04,
                        "human_review": 0.07,
                    },
                },
            },
            "usage": {"input_tokens": 350, "output_tokens": 0, "decisions": 3},
        },
        {
            "request_id": "dec_test_123",
            "region": "eu",
            "execution_region": "eu-tee-fi",
            "model": "reax-1.5",
            "gateway_latency_ms": "118",
        },
        130,
    )
    with patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)):
        # Low-value item auto-approves
        r_low = client.post(
            "/api/demo/photo",
            headers={"X-RG-Internal-Test": "1"},
            data={"sample_id": "cracked-mug", "item_value_eur": "24.00"},
        )
        assert r_low.status_code == 200
        d_low = r_low.json()
        assert d_low["decision"]["final_action"] == "auto_approve_low_value"
        assert d_low["telemetry"]["zero_retention"] is True

        # High-value item (> 80 EUR) MUST be overridden to human_review
        r_high = client.post(
            "/api/demo/photo",
            headers={"X-RG-Internal-Test": "1"},
            data={"sample_id": "cracked-mug", "item_value_eur": "149.00"},
        )
        assert r_high.status_code == 200
        d_high = r_high.json()
        assert d_high["decision"]["final_action"] == "human_review"
        assert d_high["deterministic_rules"]["high_value_guard_triggered"] is True


def test_photo_rate_limit_enforced():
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
        {"request_id": "dec_rl", "region": "eu", "execution_region": "eu-tee", "model": "reax-1.5", "gateway_latency_ms": "100"},
        110,
    )
    with patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)):
        headers = {"X-RG-RateLimit-Bucket": "pytest-rl-bucket-1"}
        for i in range(3):
            r = client.post("/api/demo/photo", headers=headers, data={"sample_id": "cracked-mug"})
            assert r.status_code == 200
        r4 = client.post("/api/demo/photo", headers=headers, data={"sample_id": "cracked-mug"})
        assert r4.status_code == 429
        assert r4.json()["error"]["code"] == "free_limit_reached"


def test_csv_demo_audit_with_mocked_upstream():
    fake_dm_resp = (
        {
            "id": "dec_csv",
            "model": "reax-1.5",
            "tier": "eu",
            "answers": {
                "reason_matches_comment": {"type": "noul", "probability": 0.12},
                "hidden_sku_defect": {"type": "noul", "probability": 0.91},
                "audit_category": {"type": "choice", "choice": "sku_quality_or_listing_defect", "confidence": 0.9},
            },
            "usage": {"input_tokens": 180, "output_tokens": 0, "decisions": 3},
        },
        {"request_id": "dec_csv", "region": "eu", "execution_region": "eu-tee", "model": "reax-1.5", "gateway_latency_ms": "90"},
        95,
    )
    with patch("app.dm_client._post_dm", new=AsyncMock(return_value=fake_dm_resp)):
        r = client.post(
            "/api/demo/csv",
            headers={"X-RG-Internal-Test": "1"},
            data={"csv_text": "order_id,sku,product_title,return_reason,customer_comment,item_value_eur\n#1,SKU-1,Linen Shirt,Changed mind,Seam tore on first wash,79"},
        )
        assert r.status_code == 200
        d = r.json()
        assert d["summary"]["sku_defect_count"] == 1
        assert d["sku_heatmap"][0]["severity"] == "critical"


def test_webhook_requires_auth():
    r = client.post(
        "/api/v1/webhook/return-photo",
        files={"photo": ("test.jpg", _make_test_jpeg(), "image/jpeg")},
    )
    assert r.status_code == 401
