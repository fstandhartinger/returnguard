from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.billing import (
    PLANS,
    create_billing_portal_url,
    create_checkout_session,
    verify_api_token,
    verify_checkout_success,
)
from app.config import get_settings
from app.dm_client import LiveAPIError, analyze_damage_photo, audit_returns_csv
from app.metrics import MetricsAndRateLimiter
from app.samples import SAMPLE_PHOTOS, SAMPLE_RETURNS_CSV

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

settings = get_settings()
metrics = MetricsAndRateLimiter(settings.data_dir)
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

app = FastAPI(
    title="ReturnGuard — Damage Photo Gate & Return-Reason Audit",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _base_ctx(request: Request, path: str, title: str, description: str, og_type: str = "website") -> dict[str, Any]:
    canonical = f"{settings.app_base_url}{path}" if path != "/" else f"{settings.app_base_url}/"
    return {
        "request": request,
        "app_name": settings.app_name,
        "base_url": settings.app_base_url,
        "canonical_url": canonical,
        "page_path": path,
        "meta_title": title,
        "meta_description": description,
        "og_type": og_type,
        "og_image_url": f"{settings.app_base_url}/static/og-image.png",
        "plans": PLANS,
        "sample_photos": SAMPLE_PHOTOS,
        "free_photo_remaining": metrics.remaining_for(request, "photo_demo", settings.free_photo_limit_per_day),
        "free_photo_limit": settings.free_photo_limit_per_day,
        "free_csv_remaining": metrics.remaining_for(request, "csv_demo", settings.free_csv_limit_per_day),
        "free_csv_limit": settings.free_csv_limit_per_day,
        "free_csv_max_rows": settings.free_csv_max_rows,
        "git_sha": settings.git_sha,
    }


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "returnguard",
        "model": settings.dm_model,
        "region": settings.dm_region,
        "dm_api_configured": bool(settings.dm_api_key),
        "stripe_configured": bool(settings.stripe_secret_key),
        "git_sha": settings.git_sha,
    }


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/")
    ctx = _base_ctx(
        request,
        "/",
        "ReturnGuard — AI Damage Photo Gate & Return-Reason Audit for Shopify & 3PLs (€49/mo)",
        "Pre-screen customer damage photos and audit Shopify, ReturnGO, Loop & AfterShip returns CSVs in one attested EU-TEE call. €49/mo flat — no $300/mo enterprise upgrade.",
    )
    return templates.TemplateResponse(request, "index.html", ctx)


@app.get("/shopify-return-damage-photo-verification", response_class=HTMLResponse)
async def seo_photo_verification(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/shopify-return-damage-photo-verification")
    ctx = _base_ctx(
        request,
        "/shopify-return-damage-photo-verification",
        "Shopify Return Damage Photo Verification — EU-TEE Multimodal Photo Gate | ReturnGuard",
        "Automatically pre-screen Shopify & 3PL customer damage photos in one attested EU-TEE call (<$0.10/1,000 images). Flag blurry photos, spot mismatches, keep human review on denials.",
    )
    return templates.TemplateResponse(request, "seo_photo.html", ctx)


@app.get("/returngo-loop-addon", response_class=HTMLResponse)
async def seo_returngo_loop_addon(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/returngo-loop-addon")
    ctx = _base_ctx(
        request,
        "/returngo-loop-addon",
        "ReturnGO & Loop Returns Photo + Reason Audit Add-On (€49/mo Flat) | ReturnGuard",
        "Add AI damage photo verification and return-reason auditing to ReturnGO, Loop, AfterShip & Gorgias for €49/mo flat — instead of upgrading to $297–$340/mo enterprise tiers.",
    )
    return templates.TemplateResponse(request, "seo_addon.html", ctx)


@app.get("/ecommerce-return-reason-audit", response_class=HTMLResponse)
async def seo_reason_audit(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/ecommerce-return-reason-audit")
    ctx = _base_ctx(
        request,
        "/ecommerce-return-reason-audit",
        "E-Commerce Return-Reason & SKU Defect Audit — Free CSV Analyzer | ReturnGuard",
        "Upload your Shopify, ReturnGO, Loop, or AfterShip returns CSV to expose hidden SKU quality defects, misleading size charts, and fee-avoidance reason mismatches.",
    )
    return templates.TemplateResponse(request, "seo_audit.html", ctx)


@app.get("/return-fraud-check-calculator", response_class=HTMLResponse)
async def seo_calculator(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/return-fraud-check-calculator")
    ctx = _base_ctx(
        request,
        "/return-fraud-check-calculator",
        "Free Return Fraud & Damage Photo ROI Calculator for DTC Brands | ReturnGuard",
        "Calculate how much your Shopify or 3PL team saves by pre-screening damage photos and return-reason mismatches vs. manual CX review and $300+/mo return portals.",
    )
    return templates.TemplateResponse(request, "seo_calculator.html", ctx)


@app.get("/impressum", response_class=HTMLResponse)
async def legal_impressum(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/impressum",
        "Impressum & Legal Notice | ReturnGuard",
        "Legal notice (Impressum) for ReturnGuard operated by productivity-boost.com Betriebs UG (haftungsbeschränkt) & Co. KG, Passau, Germany.",
    )
    return templates.TemplateResponse(request, "legal_impressum.html", ctx)


@app.get("/privacy", response_class=HTMLResponse)
async def legal_privacy(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/privacy",
        "Privacy Policy & GDPR Art. 28 DPA (AVV) | ReturnGuard",
        "Zero-retention EU-TEE processing on attested European hardware. Customer damage photos and CSV rows are discarded immediately after inference.",
    )
    return templates.TemplateResponse(request, "legal_privacy.html", ctx)


@app.get("/terms", response_class=HTMLResponse)
async def legal_terms(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/terms",
        "Terms of Service & Click-Wrap DPA (AGB / AVV) | ReturnGuard",
        "ReturnGuard B2B Terms of Service, GDPR Art. 28 Data Processing Agreement, and mandatory human-in-the-loop rule for final consumer return denials.",
    )
    return templates.TemplateResponse(request, "legal_terms.html", ctx)


@app.get("/checkout/success", response_class=HTMLResponse)
async def checkout_success(request: Request, session_id: str = Query(default="")) -> HTMLResponse:
    verified = verify_checkout_success(settings, session_id)
    if verified:
        metrics.record(request, "checkout_paid", f"/checkout/{verified['plan']['slug']}")
    ctx = _base_ctx(
        request,
        "/checkout/success",
        "Subscription Active — Webhook Credentials | ReturnGuard",
        "Your ReturnGuard subscription is active. Copy your live Webhook URL and Bearer API token to connect ReturnGO, Loop, AfterShip, or Gorgias.",
    )
    ctx["verified"] = verified
    return templates.TemplateResponse(request, "checkout_success.html", ctx)


@app.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt() -> PlainTextResponse:
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /checkout/success\n"
        f"Sitemap: {settings.app_base_url}/sitemap.xml\n"
    )
    return PlainTextResponse(body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
async def sitemap_xml() -> Response:
    urls = [
        ("/", "1.0", "weekly"),
        ("/shopify-return-damage-photo-verification", "0.9", "weekly"),
        ("/returngo-loop-addon", "0.9", "weekly"),
        ("/ecommerce-return-reason-audit", "0.9", "weekly"),
        ("/return-fraud-check-calculator", "0.85", "weekly"),
        ("/impressum", "0.3", "monthly"),
        ("/privacy", "0.3", "monthly"),
        ("/terms", "0.3", "monthly"),
    ]
    items = "\n".join(
        f"  <url><loc>{settings.app_base_url}{p}</loc><lastmod>2026-12-28</lastmod><changefreq>{freq}</changefreq><priority>{prio}</priority></url>"
        for p, prio, freq in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml; charset=utf-8")


@app.get("/api/demo/sample-csv", response_class=PlainTextResponse)
async def get_sample_csv() -> PlainTextResponse:
    return PlainTextResponse(SAMPLE_RETURNS_CSV, media_type="text/csv; charset=utf-8")


@app.post("/api/demo/photo")
async def api_demo_photo(
    request: Request,
    sample_id: str = Form(default=""),
    sku_code: str = Form(default=""),
    sku_title: str = Form(default=""),
    claimed_reason: str = Form(default="Arrived damaged / broken"),
    customer_note: str = Form(default=""),
    item_value_eur: float = Form(default=39.0),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    allowed, remaining, retry_after = metrics.check_rate_limit(
        request, "photo_demo", settings.free_photo_limit_per_day
    )
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "code": "free_limit_reached",
                    "message": f"You used all {settings.free_photo_limit_per_day} free damage photo checks for today. Upgrade to Starter (€49/mo for 1,000 checks + webhooks) for instant unlimited testing.",
                    "retry_after_seconds": retry_after,
                    "upgrade_url": "/#pricing",
                }
            },
        )

    image_bytes: bytes = b""
    if photo is not None and photo.filename:
        image_bytes = await photo.read(6 * 1024 * 1024 + 1)
    elif sample_id in SAMPLE_PHOTOS:
        sample = SAMPLE_PHOTOS[sample_id]
        sample_path = STATIC_DIR / "samples" / sample["filename"]
        if not sample_path.exists():
            raise HTTPException(status_code=500, detail="Sample photo missing.")
        image_bytes = sample_path.read_bytes()
        sku_code = sku_code or sample["sku_code"]
        sku_title = sku_title or sample["sku_title"]
        claimed_reason = claimed_reason or sample["claimed_reason"]
        customer_note = customer_note or sample["customer_note"]
        if item_value_eur <= 0:
            item_value_eur = sample["item_value_eur"]
    else:
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "missing_photo", "message": "Upload a JPEG/PNG/WebP photo or choose one of the 1-click sample scenarios."}},
        )

    try:
        result = await analyze_damage_photo(
            settings=settings,
            image_bytes=image_bytes,
            sku_code=sku_code,
            sku_title=sku_title,
            claimed_reason=claimed_reason,
            customer_note=customer_note,
            item_value_eur=item_value_eur,
        )
    except LiveAPIError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "retryable": exc.retryable}},
        )
    finally:
        del image_bytes

    metrics.record(request, "photo_demo_run", sample_id or "upload")
    result["rate_limit"] = {
        "remaining": remaining,
        "limit": settings.free_photo_limit_per_day,
    }
    return JSONResponse(content=result)


@app.post("/api/demo/csv")
async def api_demo_csv(
    request: Request,
    use_sample: str = Form(default=""),
    csv_text: str = Form(default=""),
    csv_file: UploadFile | None = File(default=None),
) -> JSONResponse:
    allowed, remaining, retry_after = metrics.check_rate_limit(
        request, "csv_demo", settings.free_csv_limit_per_day
    )
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "code": "free_limit_reached",
                    "message": f"You used all {settings.free_csv_limit_per_day} free CSV audits for today. Upgrade to Starter (€49/mo) for 1,000 monthly checks + webhooks.",
                    "retry_after_seconds": retry_after,
                    "upgrade_url": "/#pricing",
                }
            },
        )

    raw_csv = ""
    if csv_file is not None and csv_file.filename:
        raw_bytes = await csv_file.read(2 * 1024 * 1024 + 1)
        if len(raw_bytes) > 2 * 1024 * 1024:
            return JSONResponse(status_code=413, content={"error": {"code": "payload_too_large", "message": "CSV file exceeds 2 MiB limit."}})
        try:
            raw_csv = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw_csv = raw_bytes.decode("latin-1", errors="replace")
    elif csv_text.strip():
        raw_csv = csv_text
    elif use_sample in ("1", "true", "yes"):
        raw_csv = SAMPLE_RETURNS_CSV
    else:
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "empty_csv", "message": "Upload a CSV export, paste CSV rows, or click 'Load Sample Shopify CSV'."}},
        )

    try:
        result = await audit_returns_csv(
            settings=settings,
            csv_text=raw_csv,
            max_rows=settings.free_csv_max_rows,
            ai_cap=settings.free_csv_ai_sample_cap,
        )
    except LiveAPIError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "retryable": exc.retryable}},
        )

    metrics.record(request, "csv_demo_run", "sample" if use_sample else "upload")
    result["rate_limit"] = {
        "remaining": remaining,
        "limit": settings.free_csv_limit_per_day,
    }
    return JSONResponse(content=result)


@app.post("/api/checkout")
async def api_checkout(request: Request, plan: str = Form(default="starter_49")) -> Response:
    if plan not in PLANS:
        return JSONResponse(status_code=400, content={"error": {"code": "invalid_plan", "message": "Unknown subscription plan."}})
    metrics.record(request, "checkout_click", plan)
    try:
        checkout_url = create_checkout_session(settings, plan)
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "checkout_unavailable", "message": f"Stripe Checkout could not be initialized: {exc}"}},
        )

    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept:
        return JSONResponse(content={"url": checkout_url, "plan": plan})
    return RedirectResponse(url=checkout_url, status_code=303)


@app.post("/api/billing/portal")
async def api_billing_portal(customer_id: str = Form(...)) -> Response:
    try:
        portal_url = create_billing_portal_url(settings, customer_id)
    except Exception as exc:
        return JSONResponse(status_code=503, content={"error": {"code": "portal_unavailable", "message": str(exc)}})
    return RedirectResponse(url=portal_url, status_code=303)


@app.post("/api/v1/webhook/return-photo")
async def webhook_return_photo(
    request: Request,
    sku_code: str = Form(default=""),
    sku_title: str = Form(default=""),
    claimed_reason: str = Form(default="Arrived damaged"),
    customer_note: str = Form(default=""),
    item_value_eur: float = Form(default=49.0),
    photo: UploadFile = File(...),
) -> JSONResponse:
    auth = request.headers.get("authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    sub = verify_api_token(settings, token)
    if not sub:
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "unauthorized", "message": "Valid active ReturnGuard Bearer API token required."}},
        )
    image_bytes = await photo.read(6 * 1024 * 1024 + 1)
    try:
        result = await analyze_damage_photo(
            settings=settings,
            image_bytes=image_bytes,
            sku_code=sku_code,
            sku_title=sku_title,
            claimed_reason=claimed_reason,
            customer_note=customer_note,
            item_value_eur=item_value_eur,
        )
    except LiveAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    finally:
        del image_bytes
    result["subscription_plan"] = sub["plan"]
    return JSONResponse(content=result)


@app.post("/api/v1/webhook/return-csv")
async def webhook_return_csv(
    request: Request,
    csv_text: str = Form(default=""),
    csv_file: UploadFile | None = File(default=None),
) -> JSONResponse:
    auth = request.headers.get("authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    sub = verify_api_token(settings, token)
    if not sub:
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "unauthorized", "message": "Valid active ReturnGuard Bearer API token required."}},
        )
    raw_csv = csv_text
    if csv_file is not None and csv_file.filename:
        raw_bytes = await csv_file.read(4 * 1024 * 1024 + 1)
        raw_csv = raw_bytes.decode("utf-8-sig", errors="replace")
    try:
        result = await audit_returns_csv(settings=settings, csv_text=raw_csv, max_rows=250, ai_cap=100)
    except LiveAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    result["subscription_plan"] = sub["plan"]
    return JSONResponse(content=result)


@app.post("/api/events")
async def track_event(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        event = str(body.get("event", "")).strip()
        route = str(body.get("route", "/")).strip()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False})
    if event in ("calculator_used", "webhook_copied", "tab_switched", "cta_clicked"):
        metrics.record(request, event, route)
    return JSONResponse(content={"ok": True})


@app.get("/api/internal/stats")
async def internal_stats(request: Request) -> JSONResponse:
    if not settings.stats_token:
        raise HTTPException(status_code=404, detail="Not found")
    auth = request.headers.get("authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not hmac.compare_digest(token, settings.stats_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return JSONResponse(content=metrics.snapshot())
