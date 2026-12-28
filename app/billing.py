from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

import stripe

from app.config import Settings

ALLOWED_APP_METADATA = {"damagegate", "returnguard"}

PLANS = {
    "starter_49": {
        "slug": "starter_49",
        "name": "DamageGate Starter",
        "price_eur": 49,
        "checks_per_month": 1000,
        "max_csv_batch_rows": 250,
        "summary": "1,000 Damage Photo + CSV Reason checks/month, JSON & multipart webhooks, SKU defect audit.",
    },
    "scale_129": {
        "slug": "scale_129",
        "name": "DamageGate 3PL / Scale",
        "price_eur": 129,
        "checks_per_month": 5000,
        "max_csv_batch_rows": 500,
        "summary": "5,000 checks/month (5x Starter), multi-store & 3PL CSV batches up to 500 rows per call, SKU defect reports.",
    },
}

_SUB_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def derive_api_token(settings: Settings, subscription_id: str) -> str:
    if not settings.app_secret:
        raise RuntimeError("APP_SECRET is not configured.")
    sig = hmac.new(
        settings.app_secret.encode("utf-8"),
        f"dg-v1:{subscription_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    return f"dg_live_{subscription_id}_{sig}"


def derive_portal_token(settings: Settings, customer_id: str, subscription_id: str, expires_at: int) -> str:
    if not settings.app_secret:
        raise RuntimeError("APP_SECRET is not configured.")
    msg = f"dg-portal-v1:{customer_id}:{subscription_id}:{expires_at}".encode("utf-8")
    sig = hmac.new(settings.app_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return f"{customer_id}.{subscription_id}.{expires_at}.{sig}"


def verify_portal_token(settings: Settings, token: str) -> tuple[str, str] | None:
    if not settings.app_secret:
        return None
    parts = (token or "").strip().split(".")
    if len(parts) != 4:
        return None
    customer_id, subscription_id, exp_str, sig = parts
    try:
        exp = int(exp_str)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    expected = derive_portal_token(settings, customer_id, subscription_id, exp)
    if not hmac.compare_digest(token.strip(), expected):
        return None
    return customer_id, subscription_id


def verify_api_token(settings: Settings, token: str) -> dict[str, Any] | None:
    if not settings.app_secret:
        return None
    if not token or not (token.startswith("dg_live_") or token.startswith("rg_live_")):
        return None
    prefix = "dg_live_" if token.startswith("dg_live_") else "rg_live_"
    rest = token[len(prefix):]
    parts = rest.rsplit("_", 1)
    if len(parts) != 2:
        return None
    sub_id, _ = parts
    if prefix == "dg_live_":
        expected_token = derive_api_token(settings, sub_id)
    else:
        legacy_sig = hmac.new(
            settings.app_secret.encode("utf-8"),
            f"rg-v1:{sub_id}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]
        expected_token = f"rg_live_{sub_id}_{legacy_sig}"

    if not hmac.compare_digest(token, expected_token):
        return None

    now = time.time()
    cached = _SUB_CACHE.get(sub_id)
    if cached and cached[0] > now:
        return cached[1]

    if not settings.stripe_secret_key:
        return None
    stripe.api_key = settings.stripe_secret_key
    try:
        sub = stripe.Subscription.retrieve(sub_id)
    except Exception:
        return None

    meta = sub.get("metadata") or {}
    if meta.get("app") not in ALLOWED_APP_METADATA:
        return None
    if sub.get("status") not in ("active", "trialing"):
        return None

    plan_slug = meta.get("app_plan", "starter_49")
    plan_cfg = PLANS.get(plan_slug, PLANS["starter_49"])
    info = {
        "subscription_id": sub_id,
        "customer_id": sub.get("customer"),
        "status": sub.get("status"),
        "plan": plan_slug,
        "plan_name": plan_cfg["name"],
        "checks_per_month": plan_cfg["checks_per_month"],
        "max_csv_batch_rows": plan_cfg["max_csv_batch_rows"],
    }
    _SUB_CACHE[sub_id] = (now + 300, info)
    return info


def create_checkout_session(settings: Settings, plan_slug: str) -> str:
    if plan_slug not in PLANS:
        raise ValueError("Unknown plan")
    if not settings.stripe_secret_key:
        raise RuntimeError("Stripe billing is not configured on this instance.")

    price_id = settings.stripe_price_starter if plan_slug == "starter_49" else settings.stripe_price_scale
    stripe.api_key = settings.stripe_secret_key
    session = stripe.checkout.Session.create(
        mode="subscription",
        line_items=[{"price": price_id, "quantity": 1}],
        automatic_tax={"enabled": True},
        tax_id_collection={"enabled": True},
        billing_address_collection="required",
        allow_promotion_codes=True,
        consent_collection={"terms_of_service": "required"},
        custom_text={
            "terms_of_service_acceptance": {
                "message": f"I accept the DamageGate [Terms & GDPR Art. 28 DPA]({settings.app_base_url}/terms) (advisory routing only; final consumer denials remain human-reviewed)."
            }
        },
        subscription_data={
            "metadata": {
                "app": "damagegate",
                "app_plan": plan_slug,
            }
        },
        metadata={
            "app": "damagegate",
            "app_plan": plan_slug,
        },
        success_url=f"{settings.app_base_url}/checkout/success?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{settings.app_base_url}/#pricing",
    )
    return str(session["url"])


def verify_checkout_success(settings: Settings, session_id: str) -> dict[str, Any] | None:
    if not session_id or not settings.stripe_secret_key:
        return None
    stripe.api_key = settings.stripe_secret_key
    try:
        sess = stripe.checkout.Session.retrieve(session_id, expand=["subscription"])
    except Exception:
        return None

    # Minor 9: Ensure session belongs strictly to DamageGate / ReturnGuard
    meta = sess.get("metadata") or {}
    if meta.get("app") not in ALLOWED_APP_METADATA:
        return None
    if sess.get("payment_status") not in ("paid", "no_payment_required"):
        return None

    sub = sess.get("subscription")
    sub_id = sub.get("id") if isinstance(sub, dict) else str(sub or "")
    customer_id = str(sess.get("customer") or "")
    if not sub_id or not customer_id:
        return None

    plan_slug = meta.get("app_plan", "starter_49")
    plan_info = PLANS.get(plan_slug, PLANS["starter_49"])
    portal_token = derive_portal_token(settings, customer_id, sub_id, int(time.time()) + 3600)
    return {
        "session_id": session_id,
        "subscription_id": sub_id,
        "customer_id": customer_id,
        "plan": plan_info,
        "api_token": derive_api_token(settings, sub_id),
        "portal_token": portal_token,
    }


def create_billing_portal_url_for_subscription(settings: Settings, customer_id: str, subscription_id: str) -> str:
    """Strictly verifies customer+subscription ownership in Stripe before creating a Customer Portal session."""
    if not settings.stripe_secret_key:
        raise RuntimeError("Billing service unavailable.")
    stripe.api_key = settings.stripe_secret_key
    sub = stripe.Subscription.retrieve(subscription_id)
    meta = sub.get("metadata") or {}
    if meta.get("app") not in ALLOWED_APP_METADATA:
        raise PermissionError("Subscription does not belong to DamageGate.")
    if str(sub.get("customer")) != str(customer_id):
        raise PermissionError("Customer mismatch.")
    portal = stripe.billing_portal.Session.create(
        customer=customer_id,
        return_url=f"{settings.app_base_url}/manage",
    )
    return str(portal["url"])
