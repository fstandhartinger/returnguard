from __future__ import annotations

import base64
import hmac
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.billing import (
    PLANS,
    create_billing_portal_url_for_subscription,
    create_checkout_session,
    verify_api_token,
    verify_checkout_success,
    verify_portal_token,
)
from app.config import get_settings
from app.dm_client import (
    LiveAPIError,
    analyze_damage_photo,
    audit_returns_csv,
    fetch_photo_from_url,
    parse_auto_approve_max_eur,
    parse_optional_eur_value,
    parse_returns_csv,
)
from app.metrics import MetricsAndRateLimiter
from app.samples import SAMPLE_PHOTOS, SAMPLE_RETURNS_CSV

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

settings = get_settings()
metrics = MetricsAndRateLimiter(settings.data_dir, test_secret=settings.stats_token, hash_salt=settings.app_secret, database_url=settings.database_url)
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

app = FastAPI(
    title="DamageGate — AI Damage Photo Gate & Return-Reason Audit",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def host_redirect_and_security_headers(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if (
        host in settings.legacy_hosts
        and request.method in ("GET", "HEAD")
        and not request.url.path.startswith(settings.legacy_direct_prefixes)
    ):
        target = f"{settings.app_base_url}{request.url.path}"
        if request.url.query:
            target += f"?{request.url.query}"
        return RedirectResponse(url=target, status_code=301, headers={"Cache-Control": "public, max-age=3600"})

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "form-action 'self' https://checkout.stripe.com https://billing.stripe.com; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    )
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


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": f"http_{exc.status_code}", "message": str(exc.detail)}})
    if exc.status_code == 404:
        ctx = _base_ctx(
            request,
            request.url.path,
            "Page Not Found | DamageGate",
            "The requested DamageGate page could not be found.",
        )
        return templates.TemplateResponse(request, "404.html", ctx, status_code=404)
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc.detail)})


@app.api_route("/healthz", methods=["GET", "HEAD"])
async def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "damagegate",
        "storage": "postgres" if metrics.is_pg else "sqlite",
        "model": settings.dm_model,
        "region": settings.dm_region,
        "dm_api_configured": bool(settings.dm_api_key),
        "stripe_configured": bool(settings.stripe_secret_key),
        "git_sha": settings.git_sha,
    }


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    if request.method == "GET":
        metrics.record(request, "page_view", "/")
    ctx = _base_ctx(
        request,
        "/",
        "DamageGate — AI Damage Photo Gate & Return-Reason Audit",
        "Cut manual return photo triage & find hidden SKU defects in Shopify, ReturnGO, Loop & AfterShip CSVs. EU-TEE zero retention, €49/mo net.",
    )
    return templates.TemplateResponse(request, "index.html", ctx)


@app.get("/shopify-return-damage-photo-verification", response_class=HTMLResponse)
async def seo_photo_verification(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/shopify-return-damage-photo-verification")
    ctx = _base_ctx(
        request,
        "/shopify-return-damage-photo-verification",
        "Shopify Return Damage Photo Verification | DamageGate",
        "Pre-screen Shopify & 3PL damage photos in one EU-TEE call. Spot blurry boxes, flag mismatches, keep human sign-off on denials. €49/mo net.",
    )
    return templates.TemplateResponse(request, "seo_photo.html", ctx)


@app.get("/returngo-loop-addon", response_class=HTMLResponse)
async def seo_returngo_loop_addon(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/returngo-loop-addon")
    ctx = _base_ctx(
        request,
        "/returngo-loop-addon",
        "ReturnGO & Loop Photo + Reason Audit Add-On | DamageGate",
        "Add EU-TEE damage photo screening & SKU CSV auditing alongside ReturnGO, Loop, AfterShip or Gorgias for €49/mo net — without $297–$340/mo tiers.",
    )
    return templates.TemplateResponse(request, "seo_addon.html", ctx)


@app.get("/ecommerce-return-reason-audit", response_class=HTMLResponse)
async def seo_reason_audit(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/ecommerce-return-reason-audit")
    ctx = _base_ctx(
        request,
        "/ecommerce-return-reason-audit",
        "E-Commerce Return-Reason & SKU Defect Audit | DamageGate",
        "Upload up to 100 Shopify, ReturnGO, Loop or AfterShip return rows free. Expose hidden SKU defects, bad size charts & fee-avoidance mismatches.",
    )
    return templates.TemplateResponse(request, "seo_audit.html", ctx)


@app.get("/return-fraud-check-calculator", response_class=HTMLResponse)
async def seo_calculator(request: Request) -> HTMLResponse:
    metrics.record(request, "page_view", "/return-fraud-check-calculator")
    ctx = _base_ctx(
        request,
        "/return-fraud-check-calculator",
        "Return Fraud & Damage Photo ROI Calculator | DamageGate",
        "Estimate CX hours saved and return leakage caught for your Shopify store or 3PL operation vs. manual review and $297–$340/mo portal tiers.",
    )
    return templates.TemplateResponse(request, "seo_calculator.html", ctx)


@app.get("/manage", response_class=HTMLResponse)
async def manage_subscription_page(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/manage",
        "Manage Subscription & API Quota | DamageGate",
        "Check monthly DamageGate check usage, open the Stripe Billing Portal to cancel or download invoices, or recover support access.",
    )
    return templates.TemplateResponse(request, "manage.html", ctx)


@app.get("/impressum", response_class=HTMLResponse)
async def legal_impressum(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/impressum",
        "Impressum (Legal Notice) | DamageGate",
        "Legal notice (Impressum) for DamageGate operated by productivity-boost.com Betriebs UG (haftungsbeschränkt) & Co. KG, Passau, Germany.",
    )
    return templates.TemplateResponse(request, "legal_impressum.html", ctx)


@app.get("/privacy", response_class=HTMLResponse)
async def legal_privacy(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/privacy",
        "Privacy Policy & Zero Retention | DamageGate",
        "Zero-retention EU-TEE processing on attested European hardware. Customer damage photos and CSV rows are discarded immediately after inference.",
    )
    return templates.TemplateResponse(request, "legal_privacy.html", ctx)


@app.get("/terms", response_class=HTMLResponse)
async def legal_terms(request: Request) -> HTMLResponse:
    ctx = _base_ctx(
        request,
        "/terms",
        "Terms of Service & GDPR Art. 28 DPA | DamageGate",
        "DamageGate B2B Terms of Service, full GDPR Art. 28 Data Processing Agreement (AVV), EU sub-processor list, and human-in-the-loop denial rule.",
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
        "Subscription Active — API Credentials | DamageGate",
        "Your DamageGate subscription is active. Copy your live Bearer API token and webhook recipes to connect Shopify Flow, Gorgias, or CSV automation.",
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


INDEXNOW_KEY = "a9cde18e73bf252dc56dd2c5c08892a9"  # public by design (indexnow.org)


@app.get(f"/{INDEXNOW_KEY}.txt", response_class=PlainTextResponse)
async def indexnow_key() -> PlainTextResponse:
    return PlainTextResponse(INDEXNOW_KEY)


@app.get("/sitemap.xml")
async def sitemap_xml() -> Response:
    urls = [
        ("/", "1.0", "weekly"),
        ("/shopify-return-damage-photo-verification", "0.9", "weekly"),
        ("/returngo-loop-addon", "0.9", "weekly"),
        ("/ecommerce-return-reason-audit", "0.9", "weekly"),
        ("/return-fraud-check-calculator", "0.85", "weekly"),
        ("/manage", "0.4", "monthly"),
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
    claimed_reason: str = Form(default=""),
    customer_note: str = Form(default=""),
    item_value_eur: str = Form(default=""),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    allowed, remaining, retry_after, rl_row_id = metrics.check_rate_limit(
        request, "photo_demo", settings.free_photo_limit_per_day
    )
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "code": "free_limit_reached",
                    "message": f"You used all {settings.free_photo_limit_per_day} free damage photo checks for today. Upgrade to Starter (€49/mo net for 1,000 checks/month + webhooks) to continue.",
                    "retry_after_seconds": retry_after,
                    "upgrade_url": "/#pricing",
                }
            },
        )

    parsed_val = parse_optional_eur_value(item_value_eur)
    raw_val_supplied = bool(item_value_eur.strip())

    image_bytes: bytes = b""
    if photo is not None and photo.filename:
        image_bytes = await photo.read(6 * 1024 * 1024 + 1)
    elif sample_id in SAMPLE_PHOTOS:
        sample = SAMPLE_PHOTOS[sample_id]
        sample_path = STATIC_DIR / "samples" / sample["filename"]
        if not sample_path.exists():
            metrics.refund_rate_limit(rl_row_id)
            raise HTTPException(status_code=500, detail="Sample photo missing.")
        image_bytes = sample_path.read_bytes()
        sku_code = sku_code or sample["sku_code"]
        sku_title = sku_title or sample["sku_title"]
        claimed_reason = claimed_reason or sample["claimed_reason"]
        customer_note = customer_note or sample["customer_note"]
        if not raw_val_supplied:
            parsed_val = sample["item_value_eur"]
        form_data = await request.form()
        if "item_value_eur" in form_data and not str(form_data.get("item_value_eur") or "").strip():
            parsed_val = None
    else:
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "missing_photo", "message": "Upload a JPEG/PNG/WebP photo or choose one of the 1-click sample scenarios."}},
        )

    if not claimed_reason:
        claimed_reason = "Arrived damaged / broken"

    try:
        result = await analyze_damage_photo(
            settings=settings,
            image_bytes=image_bytes,
            sku_code=sku_code,
            sku_title=sku_title,
            claimed_reason=claimed_reason,
            customer_note=customer_note,
            item_value_eur=parsed_val,
        )
    except LiveAPIError as exc:
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "retryable": exc.retryable}},
        )
    except Exception:
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "Unexpected error while screening photo. Please retry."}},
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
    allowed, remaining, retry_after, rl_row_id = metrics.check_rate_limit(
        request, "csv_demo", settings.free_csv_limit_per_day
    )
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "code": "free_limit_reached",
                    "message": f"You used all {settings.free_csv_limit_per_day} free CSV audits for today. Upgrade to Starter (€49/mo net for 1,000 checks/month + webhooks) to continue.",
                    "retry_after_seconds": retry_after,
                    "upgrade_url": "/#pricing",
                }
            },
        )

    raw_csv = ""
    if csv_file is not None and csv_file.filename:
        raw_bytes = await csv_file.read(2 * 1024 * 1024 + 1)
        if len(raw_bytes) > 2 * 1024 * 1024:
            metrics.refund_rate_limit(rl_row_id)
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
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "empty_csv", "message": "Upload a CSV export, paste CSV rows, or click 'Load & Audit Sample CSV'."}},
        )

    try:
        result = await audit_returns_csv(
            settings=settings,
            csv_text=raw_csv,
            max_rows=settings.free_csv_max_rows,
            reject_over_limit=False,
        )
    except LiveAPIError as exc:
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "retryable": exc.retryable}},
        )
    except Exception:
        metrics.refund_rate_limit(rl_row_id)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "Unexpected error while auditing CSV. Please retry."}},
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
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "checkout_unavailable", "message": "Checkout service is temporarily unavailable. Please retry shortly."}},
        )

    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept:
        return JSONResponse(content={"url": checkout_url, "plan": plan})
    return RedirectResponse(url=checkout_url, status_code=303)


def _extract_bearer(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


@app.post("/api/billing/portal")
async def api_billing_portal(
    request: Request,
    portal_token: str = Form(default=""),
    api_token: str = Form(default=""),
) -> Response:
    """M5: Strictly authenticated billing portal via signed portal_token OR valid active Bearer/form API token."""
    customer_id = ""
    subscription_id = ""

    bearer = _extract_bearer(request) or api_token.strip()
    if bearer:
        sub = verify_api_token(settings, bearer)
        if not sub:
            return JSONResponse(status_code=401, content={"error": {"code": "unauthorized", "message": "Invalid or inactive API token."}})
        customer_id = str(sub.get("customer_id") or "")
        subscription_id = str(sub.get("subscription_id") or "")
    elif portal_token.strip():
        verified_pair = verify_portal_token(settings, portal_token)
        if not verified_pair:
            return JSONResponse(status_code=401, content={"error": {"code": "unauthorized", "message": "Invalid or expired portal session token. Open /manage with your API token."}})
        customer_id, subscription_id = verified_pair
    else:
        return JSONResponse(status_code=401, content={"error": {"code": "unauthorized", "message": "Authentication required to open the billing portal."}})

    try:
        portal_url = create_billing_portal_url_for_subscription(settings, customer_id, subscription_id)
    except PermissionError:
        return JSONResponse(status_code=403, content={"error": {"code": "forbidden", "message": "Subscription access denied."}})
    except Exception:
        return JSONResponse(status_code=503, content={"error": {"code": "portal_unavailable", "message": "Could not open billing portal right now. Please retry or contact support."}})

    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept:
        return JSONResponse(content={"url": portal_url})
    return RedirectResponse(url=portal_url, status_code=303)


@app.get("/api/v1/usage")
async def api_v1_usage(request: Request) -> JSONResponse:
    token = _extract_bearer(request)
    sub = verify_api_token(settings, token)
    if not sub:
        return JSONResponse(status_code=401, content={"error": {"code": "unauthorized", "message": "Valid active DamageGate Bearer API token required."}})
    quota = metrics.get_subscription_usage(sub["subscription_id"], sub["checks_per_month"])
    return JSONResponse(content={"plan": sub["plan"], "plan_name": sub["plan_name"], "status": sub["status"], "quota": quota})


@app.post("/api/v1/webhook/return-photo")
async def webhook_return_photo(request: Request) -> JSONResponse:
    """M1 + M2 + Minor 2: Authenticates first, supports BOTH JSON (photo_url / photo_base64) and multipart file upload, enforces monthly quota."""
    token = _extract_bearer(request)
    sub = verify_api_token(settings, token)
    if not sub:
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "unauthorized", "message": "Valid active DamageGate Bearer API token required."}},
        )

    ctype = (request.headers.get("content-type") or "").lower()
    sku_code = ""
    sku_title = ""
    claimed_reason = "Arrived damaged"
    customer_note = ""
    item_value_eur: float | None = None
    auto_approve_max_eur: float | None = None
    image_bytes = b""

    try:
        if "application/json" in ctype:
            body = await request.json()
            if not isinstance(body, dict):
                raise LiveAPIError("JSON body must be an object.", status_code=400, code="invalid_request", retryable=False)
            sku_code = str(body.get("sku_code") or "")
            sku_title = str(body.get("sku_title") or "")
            claimed_reason = str(body.get("claimed_reason") or "Arrived damaged")
            customer_note = str(body.get("customer_note") or "")
            item_value_eur = parse_optional_eur_value(body.get("item_value_eur"))
            auto_approve_max_eur = parse_auto_approve_max_eur(body.get("auto_approve_max_eur"))
            if body.get("photo_url"):
                image_bytes = await fetch_photo_from_url(str(body["photo_url"]))
            elif body.get("photo_base64"):
                raw_b64 = str(body["photo_base64"])
                if "," in raw_b64 and raw_b64.startswith("data:"):
                    raw_b64 = raw_b64.split(",", 1)[1]
                try:
                    image_bytes = base64.b64decode(raw_b64, validate=True)
                except Exception as exc:
                    raise LiveAPIError("Invalid photo_base64 payload.", status_code=400, code="invalid_image", retryable=False) from exc
            else:
                raise LiveAPIError("JSON request must include photo_url (HTTPS) or photo_base64.", status_code=400, code="missing_photo", retryable=False)
        else:
            form = await request.form()
            sku_code = str(form.get("sku_code") or "")
            sku_title = str(form.get("sku_title") or "")
            claimed_reason = str(form.get("claimed_reason") or "Arrived damaged")
            customer_note = str(form.get("customer_note") or "")
            item_value_eur = parse_optional_eur_value(form.get("item_value_eur"))
            auto_approve_max_eur = parse_auto_approve_max_eur(form.get("auto_approve_max_eur"))
            photo_field = form.get("photo")
            photo_url_field = str(form.get("photo_url") or "").strip()
            if hasattr(photo_field, "read"):
                image_bytes = await photo_field.read(6 * 1024 * 1024 + 1)
            elif photo_url_field:
                image_bytes = await fetch_photo_from_url(photo_url_field)
            else:
                raise LiveAPIError("Provide a multipart 'photo' file or 'photo_url'.", status_code=400, code="missing_photo", retryable=False)
    except LiveAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    except Exception:
        return JSONResponse(status_code=400, content={"error": {"code": "invalid_request", "message": "Malformed request body."}})

    # M2: Enforce monthly subscription quota
    ok_quota, quota_info = metrics.consume_subscription_quota(sub["subscription_id"], sub["checks_per_month"], 1)
    if not ok_quota:
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "monthly_quota_exceeded",
                    "message": f"Monthly quota of {sub['checks_per_month']} checks reached for {quota_info['month']}. Upgrade via /manage.",
                    "quota": quota_info,
                }
            },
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
            auto_approve_max_eur=auto_approve_max_eur,
        )
    except LiveAPIError as exc:
        metrics.refund_subscription_quota(sub["subscription_id"], 1)
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    except Exception:
        metrics.refund_subscription_quota(sub["subscription_id"], 1)
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "Unexpected error while screening photo."}})
    finally:
        del image_bytes

    result["subscription_plan"] = sub["plan"]
    result["quota"] = quota_info
    return JSONResponse(content=result)


@app.post("/api/v1/webhook/return-csv")
async def webhook_return_csv(request: Request) -> JSONResponse:
    """M2 + M3 + Minor 2: Auth first, accepts JSON {csv_text} or multipart csv_file/csv_text, enforces quota without silently dropping rows."""
    token = _extract_bearer(request)
    sub = verify_api_token(settings, token)
    if not sub:
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "unauthorized", "message": "Valid active DamageGate Bearer API token required."}},
        )

    ctype = (request.headers.get("content-type") or "").lower()
    raw_csv = ""
    try:
        if "application/json" in ctype:
            body = await request.json()
            raw_csv = str((body or {}).get("csv_text") or "")
        else:
            form = await request.form()
            csv_file = form.get("csv_file")
            if hasattr(csv_file, "read"):
                raw_bytes = await csv_file.read(4 * 1024 * 1024 + 1)
                if len(raw_bytes) > 4 * 1024 * 1024:
                    raise LiveAPIError("CSV file exceeds 4 MiB limit.", status_code=413, code="payload_too_large", retryable=False)
                raw_csv = raw_bytes.decode("utf-8-sig", errors="replace")
            else:
                raw_csv = str(form.get("csv_text") or "")
    except LiveAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    except Exception:
        return JSONResponse(status_code=400, content={"error": {"code": "invalid_request", "message": "Malformed CSV request."}})

    batch_cap = sub.get("max_csv_batch_rows", settings.paid_csv_max_batch_rows)
    try:
        parsed_rows, _, _ = parse_returns_csv(raw_csv, max_rows=batch_cap, reject_over_limit=True)
    except LiveAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})

    billable_units = sum(1 for r in parsed_rows if r["customer_comment"])
    ok_quota, quota_info = metrics.consume_subscription_quota(sub["subscription_id"], sub["checks_per_month"], billable_units)
    if not ok_quota:
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "monthly_quota_exceeded",
                    "message": f"Batch requires {billable_units} checks, but only {quota_info['remaining']} of {quota_info['limit']} remain for {quota_info['month']}.",
                    "quota": quota_info,
                }
            },
        )

    try:
        result = await audit_returns_csv(settings=settings, csv_text=raw_csv, max_rows=batch_cap, reject_over_limit=True)
    except LiveAPIError as exc:
        metrics.refund_subscription_quota(sub["subscription_id"], billable_units)
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})
    except Exception:
        metrics.refund_subscription_quota(sub["subscription_id"], billable_units)
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "Unexpected error while auditing CSV."}})

    result["subscription_plan"] = sub["plan"]
    result["quota"] = quota_info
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
    token = _extract_bearer(request)
    if not hmac.compare_digest(token, settings.stats_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return JSONResponse(content=metrics.snapshot())


@app.post("/api/internal/stats/reset")
async def internal_stats_reset(request: Request) -> JSONResponse:
    if not settings.stats_token:
        raise HTTPException(status_code=404, detail="Not found")
    token = _extract_bearer(request)
    if not hmac.compare_digest(token, settings.stats_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    metrics.reset()
    return JSONResponse(content={"ok": True, "reset": True})
