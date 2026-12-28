from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

import stripe

from app.config import Settings

PLANS = {
    "starter_49": {
        "slug": "starter_49",
        "name": "ReturnGuard Starter",
        "price_eur": 49,
        "checks_per_month": 1000,
        "summary": "1,000 Damage Photo + CSV Reason checks/month, ReturnGO/Loop/AfterShip/Gorgias webhooks, SKU defect audit.",
    },
    "scale_129": {
        "slug": "scale_129",
        "name": "ReturnGuard 3PL / Scale",
        "price_eur": 129,
        "checks_per_month": 5000,
        "summary": "5,000 checks/month, multi-store & 3PL routing, priority webhook throughput, full SKU defect reports.",
    },
}

# Short-lived in-memory cache of verified active Stripe subscriptions (avoids restart state loss)
_SUB_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def derive_api_token(settings: Settings, subscription_id: str) -> str:
    sig = hmac.new(
        settings.app_secret.encode("utf-8"),
        f"rg-v1:{subscription_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    return f"rg_live_{subscription_id}_{sig}"


def verify_api_token(settings: Settings, token: str) -> dict[str, Any] | None:
    if not token or not token.startswith("rg_live_"):
        return None
    rest = token[len("rg_live_"):]
    parts = rest.rsplit("_", 1)
    if len(parts) != 2:
        return None
    sub_id, provided_sig = parts
    expected_token = derive_api_token(settings, sub_id)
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
    if sub.get("status") not in ("active", "trialing"):
        return None
    plan_slug = (sub.get("metadata") or {}).get("app_plan", "starter_49")
    info = {
        "subscription_id": sub_id,
        "customer_id": sub.get("customer"),
        "status": sub.get("status"),
        "plan": plan_slug,
        "checks_per_month": PLANS.get(plan_slug, PLANS["starter_49"])["checks_per_month"],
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
                "message": f"I accept the ReturnGuard [Terms & DPA]({settings.app_base_url}/terms) (advisory routing only; final consumer denials remain human-reviewed)."
            }
        },
        subscription_data={
            "metadata": {
                "app": "returnguard",
                "app_plan": plan_slug,
            }
        },
        metadata={
            "app": "returnguard",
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
    if sess.get("payment_status") not in ("paid", "no_payment_required"):
        return None
    sub = sess.get("subscription")
    sub_id = sub.get("id") if isinstance(sub, dict) else str(sub or "")
    if not sub_id:
        return None
    plan_slug = (sess.get("metadata") or {}).get("app_plan", "starter_49")
    plan_info = PLANS.get(plan_slug, PLANS["starter_49"])
    return {
        "session_id": session_id,
        "subscription_id": sub_id,
        "customer_id": sess.get("customer"),
        "plan": plan_info,
        "api_token": derive_api_token(settings, sub_id),
    }


def create_billing_portal_url(settings: Settings, customer_id: str) -> str:
    if not settings.stripe_secret_key:
        raise RuntimeError("Stripe billing is not configured.")
    stripe.api_key = settings.stripe_secret_key
    portal = stripe.billing_portal.Session.create(
        customer=customer_id,
        return_url=f"{settings.app_base_url}/",
    )
    return str(portal["url"])
