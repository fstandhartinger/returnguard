from __future__ import annotations

import asyncio
import base64
import csv
import io
import ipaddress
import math
import re
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError

from app.config import Settings

Image.MAX_IMAGE_PIXELS = 40_000_000  # Guard against decompression bombs


class LiveAPIError(Exception):
    def __init__(self, message: str, status_code: int = 503, code: str = "upstream_unavailable", retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.retryable = retryable


def _validate_public_https_url(url: str) -> str:
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise LiveAPIError("photo_url must be a valid public HTTPS URL.", status_code=400, code="invalid_photo_url", retryable=False)
    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise LiveAPIError("photo_url host is not allowed.", status_code=400, code="blocked_photo_url", retryable=False)
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise LiveAPIError("Could not resolve photo_url hostname.", status_code=400, code="invalid_photo_url", retryable=False) from exc
    if not infos:
        raise LiveAPIError("Could not resolve photo_url hostname.", status_code=400, code="invalid_photo_url", retryable=False)
    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global or ip_obj.is_multicast or ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
            raise LiveAPIError("photo_url resolves to a non-public IP address.", status_code=400, code="blocked_photo_url", retryable=False)
    return parsed.geturl()


async def fetch_photo_from_url(photo_url: str, max_bytes: int = 6 * 1024 * 1024) -> bytes:
    """SSRF-protected bounded HTTPS image fetch (max 2 verified redirects, public IPs only)."""
    current_url = _validate_public_https_url(photo_url)
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        for _ in range(3):
            try:
                async with client.stream("GET", current_url, headers={"User-Agent": "DamageGatePhotoFetcher/1.0"}) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        next_url = urljoin(current_url, resp.headers["location"])
                        current_url = _validate_public_https_url(next_url)
                        continue
                    if resp.status_code != 200:
                        raise LiveAPIError(f"Could not download photo_url (HTTP {resp.status_code}).", status_code=400, code="photo_fetch_failed", retryable=False)
                    chunks = bytearray()
                    async for chunk in resp.aiter_bytes(65536):
                        chunks.extend(chunk)
                        if len(chunks) > max_bytes:
                            raise LiveAPIError("Image at photo_url exceeds 6 MiB limit.", status_code=413, code="payload_too_large", retryable=False)
                    return bytes(chunks)
            except LiveAPIError:
                raise
            except httpx.HTTPError as exc:
                raise LiveAPIError("Network error while downloading photo_url.", status_code=400, code="photo_fetch_failed", retryable=False) from exc
    raise LiveAPIError("Too many redirects fetching photo_url.", status_code=400, code="photo_fetch_failed", retryable=False)


def parse_optional_eur_value(raw: Any) -> float | None:
    """Returns a finite positive EUR float, or None if missing/empty/NaN/inf/invalid."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        if isinstance(raw, bool):
            return None
        val = float(raw)
        if not math.isfinite(val) or val <= 0:
            return None
        return round(val, 2)
    s = str(raw).strip()
    if not s:
        return None
    s = re.sub(r"[€$£\s]|EUR|USD", "", s, flags=re.I)
    if not s:
        return None
    # Handle 1,299.00 vs 1.299,00 vs 79,50 vs 79.50 cleanly
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        val = float(s)
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    return round(val, 2)


def parse_auto_approve_max_eur(raw: Any) -> float | None:
    """R2-2: Strictly parses optional auto_approve_max_eur in [0, 500]. 0 disables auto-approval; invalid/out-of-range raises 400."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise LiveAPIError("auto_approve_max_eur must be a number between 0 and 500 (use 0 to disable auto-approval).", status_code=400, code="invalid_auto_approve_max_eur", retryable=False)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            val = float(s)
        except ValueError as exc:
            raise LiveAPIError("auto_approve_max_eur must be a number between 0 and 500 (use 0 to disable auto-approval).", status_code=400, code="invalid_auto_approve_max_eur", retryable=False) from exc
    elif isinstance(raw, (int, float)):
        val = float(raw)
    else:
        raise LiveAPIError("auto_approve_max_eur must be a number between 0 and 500 (use 0 to disable auto-approval).", status_code=400, code="invalid_auto_approve_max_eur", retryable=False)

    if not math.isfinite(val) or val < 0.0 or val > 500.0:
        raise LiveAPIError("auto_approve_max_eur must be between 0 and 500 EUR (use 0 to disable auto-approval).", status_code=400, code="invalid_auto_approve_max_eur", retryable=False)
    return round(val, 2)


def _compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = []
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            bits.append(1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    value = 0
    for b in bits:
        value = (value << 1) | b
    return f"{value:016x}"


def _prepare_image_and_rules(image_bytes: bytes, item_value_eur: float | None, high_value_threshold: float) -> tuple[str, dict[str, Any]]:
    if not image_bytes:
        raise LiveAPIError("No image file provided.", status_code=400, code="invalid_image", retryable=False)
    if len(image_bytes) > 6 * 1024 * 1024:
        raise LiveAPIError("Image exceeds 6 MiB upload limit.", status_code=413, code="payload_too_large", retryable=False)

    try:
        with Image.open(io.BytesIO(image_bytes)) as raw_img:
            fmt = (raw_img.format or "").upper()
            if fmt not in {"JPEG", "JPG", "PNG", "WEBP"}:
                raise LiveAPIError("Only JPEG, PNG, or WebP images are supported.", status_code=400, code="unsupported_format", retryable=False)
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img).convert("RGB")
            orig_w, orig_h = img.size
            exif_present = bool(raw_img.getexif())
    except LiveAPIError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise LiveAPIError(
            "Could not decode image file (corrupt, truncated, or unsupported). Upload a valid JPEG, PNG, or WebP photo.",
            status_code=400,
            code="invalid_image",
            retryable=False,
        ) from exc

    dhash = _compute_dhash(img)
    analysis_thumb = img.copy()
    analysis_thumb.thumbnail((360, 360), Image.Resampling.LANCZOS)
    gray_thumb = analysis_thumb.convert("L")
    brightness_mean = round(ImageStat.Stat(gray_thumb).mean[0], 1)
    edges = gray_thumb.filter(ImageFilter.FIND_EDGES)
    edge_stat = ImageStat.Stat(edges)
    sharpness_score = round(edge_stat.mean[0] + edge_stat.stddev[0] * 0.5, 1)

    max_side = 1024
    send_img = img.copy()
    if max(send_img.size) > max_side:
        send_img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    send_img.save(buf, format="JPEG", quality=85, optimize=True)
    clean_jpeg = buf.getvalue()
    data_url = "data:image/jpeg;base64," + base64.b64encode(clean_jpeg).decode("ascii")

    img.close()
    analysis_thumb.close()
    send_img.close()

    resolution_ok = min(orig_w, orig_h) >= 320
    exposure_ok = 38.0 <= brightness_mean <= 238.0
    sharpness_ok = sharpness_score >= 14.0
    value_unknown_guard = item_value_eur is None
    high_value_guard = (high_value_threshold <= 0.0) or ((item_value_eur is not None) and (item_value_eur > high_value_threshold))

    rules = {
        "original_width": orig_w,
        "original_height": orig_h,
        "resolution_ok": resolution_ok,
        "brightness_mean": brightness_mean,
        "exposure_ok": exposure_ok,
        "sharpness_score": sharpness_score,
        "sharpness_ok": sharpness_ok,
        "exif_stripped": True,
        "exif_was_present": exif_present,
        "perceptual_dhash": dhash,
        "item_value_eur": item_value_eur,
        "value_unknown_guard_triggered": value_unknown_guard,
        "high_value_guard_triggered": high_value_guard,
        "high_value_threshold_eur": high_value_threshold,
        "encoded_bytes": len(clean_jpeg),
    }
    return data_url, rules


def _extract_noul_prob(ans: Any) -> float:
    if isinstance(ans, (int, float)):
        return max(0.0, min(1.0, float(ans)))
    if not isinstance(ans, dict):
        return 0.5
    for key in ("probability", "p_true", "noul", "prob", "value"):
        val = ans.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return max(0.0, min(1.0, float(val)))
    probs = ans.get("probabilities")
    if isinstance(probs, dict):
        for tk in ("true", "True", True, "yes", "1"):
            if tk in probs and isinstance(probs[tk], (int, float)):
                return max(0.0, min(1.0, float(probs[tk])))
    conf = ans.get("confidence")
    chosen = ans.get("answer", ans.get("choice"))
    if isinstance(conf, (int, float)):
        if chosen in (True, "true", "True", "yes", 1):
            return max(0.0, min(1.0, float(conf)))
        if chosen in (False, "false", "False", "no", 0):
            return max(0.0, min(1.0, 1.0 - float(conf)))
    return 0.5


def _extract_choice(ans: Any, fallback: str) -> tuple[str, float, dict[str, float]]:
    if not isinstance(ans, dict):
        return fallback, 0.5, {}
    choice = str(ans.get("choice") or ans.get("answer") or fallback)
    raw_probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
    probs: dict[str, float] = {}
    for k, v in raw_probs.items():
        if isinstance(v, (int, float)):
            probs[str(k)] = round(max(0.0, min(1.0, float(v))), 4)
    conf = ans.get("confidence")
    if not isinstance(conf, (int, float)):
        conf = probs.get(choice, 0.5)
    return choice, round(max(0.0, min(1.0, float(conf))), 4), probs


async def _post_dm(settings: Settings, path: str, payload: dict[str, Any], timeout: float = 35.0) -> tuple[dict[str, Any], dict[str, str], int]:
    if not settings.dm_api_key:
        raise LiveAPIError(
            "Live EU-TEE reax-1.5 API key is not configured on this instance yet.",
            status_code=503,
            code="api_key_missing",
            retryable=True,
        )

    url = f"{settings.dm_api_base_url}{path}"
    headers = {
        "Authorization": f"Bearer {settings.dm_api_key}",
        "Content-Type": "application/json",
        "S1-Region": settings.dm_region,
    }
    started = time.perf_counter()
    last_exc: Exception | None = None

    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(2):
            try:
                resp = await client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                raise LiveAPIError("EU-TEE inference timed out. Please retry.", status_code=504, code="inference_timeout", retryable=True) from exc
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                raise LiveAPIError("Could not reach Decision Models EU-TEE API.", status_code=503, code="upstream_network_error", retryable=True) from exc

            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code == 200:
                data = resp.json()
                meta_headers = {
                    "request_id": resp.headers.get("S1-Request-Id", data.get("id", "")),
                    "region": resp.headers.get("S1-Region", data.get("tier", "eu")),
                    "execution_region": resp.headers.get("S1-Execution-Region", "eu-tee"),
                    "model": resp.headers.get("S1-Model", data.get("model", settings.dm_model)),
                    "gateway_latency_ms": resp.headers.get("S1-Latency-Ms", ""),
                }
                return data, meta_headers, elapsed_ms

            err_code = "upstream_error"
            err_msg = f"EU-TEE API returned HTTP {resp.status_code}."
            retryable = resp.status_code in (429, 502, 503, 504)
            try:
                err_body = resp.json()
                err_obj = err_body.get("error") if isinstance(err_body, dict) else None
                if isinstance(err_obj, dict):
                    err_code = str(err_obj.get("code") or err_code)
                    err_msg = str(err_obj.get("message") or err_msg)
                    retryable = bool(err_obj.get("retryable", retryable))
            except Exception:
                pass

            if resp.status_code in (429, 503, 504) and attempt == 0:
                await asyncio.sleep(0.9)
                continue
            raise LiveAPIError(err_msg, status_code=503 if retryable else 400, code=err_code, retryable=retryable)

    raise LiveAPIError(f"EU-TEE call failed: {last_exc}", status_code=503, code="upstream_error", retryable=True)


async def analyze_damage_photo(
    settings: Settings,
    image_bytes: bytes,
    sku_code: str,
    sku_title: str,
    claimed_reason: str,
    customer_note: str,
    item_value_eur: float | None,
    auto_approve_max_eur: float | None = None,
) -> dict[str, Any]:
    threshold = settings.high_value_human_review_eur
    if auto_approve_max_eur is not None:
        if not math.isfinite(auto_approve_max_eur) or auto_approve_max_eur < 0.0 or auto_approve_max_eur > 500.0:
            raise LiveAPIError("auto_approve_max_eur must be between 0 and 500 EUR (use 0 to disable auto-approval).", status_code=400, code="invalid_auto_approve_max_eur", retryable=False)
        threshold = round(float(auto_approve_max_eur), 2)

    data_url, rules = _prepare_image_and_rules(image_bytes, item_value_eur, threshold)

    payload = {
        "model": settings.dm_model,
        "images": [data_url],
        "state": {
            "sku_code": sku_code.strip()[:120] or "UNSPECIFIED-SKU",
            "sku_description": sku_title.strip()[:300] or "E-commerce product",
            "claimed_return_reason": claimed_reason.strip()[:200] or "Arrived damaged",
            "customer_comment": customer_note.strip()[:800],
            "item_value_eur": item_value_eur if item_value_eur is not None else "unknown",
            "deterministic_precheck": {
                "resolution_px": f"{rules['original_width']}x{rules['original_height']}",
                "sharpness_score": rules["sharpness_score"],
                "sharpness_ok": rules["sharpness_ok"],
                "brightness_mean": rules["brightness_mean"],
                "exposure_ok": rules["exposure_ok"],
            },
        },
        "questions": {
            "damage_consistent": {
                "type": "noul",
                "instructions": "Does the photo show visible product damage or defect that is consistent with the SKU description and the customer's claimed return reason?",
                "criteria": {
                    "true": "Visible damage or defect matches the claimed SKU and return reason",
                    "false": "Product appears intact/undamaged, does not match the claimed damage, or no product damage is visible",
                },
            },
            "photo_usable": {
                "type": "noul",
                "instructions": "Is the photo sharp, well-lit, and unobstructed enough to actually inspect the product's condition?",
                "criteria": {
                    "true": "Product is clearly visible, in focus, and inspectable",
                    "false": "Photo is severely blurry, too dark, obstructed, or only shows a closed shipping box",
                },
            },
            "routing_action": {
                "type": "choice",
                "instructions": "Select the safest intake routing action for returns ops. Never auto-reject consumers; route mismatches, high-value items, or uncertain cases to human_review.",
                "criteria": {
                    "auto_approve_low_value": "Clear visible damage matching the claim on a low-value item; safe to fast-track approval",
                    "request_clearer_photo": "Photo is blurry, dark, or only shows closed packaging; ask customer for a clearer photo",
                    "human_review": "Item looks undamaged, contradicts claim, high item value, or ambiguous; escalate to a human CX agent",
                },
            },
        },
    }

    data, meta_headers, elapsed_ms = await _post_dm(settings, "/v1/multimodal", payload)
    del payload
    del data_url

    answers = data.get("answers") or {}
    p_damage = round(_extract_noul_prob(answers.get("damage_consistent")), 4)
    p_usable = round(_extract_noul_prob(answers.get("photo_usable")), 4)
    raw_action, action_conf, action_probs = _extract_choice(answers.get("routing_action"), "human_review")

    final_action = raw_action
    guardrail_notes: list[str] = []

    if p_usable < 0.45 or (not rules["sharpness_ok"] and not rules["exposure_ok"]):
        final_action = "request_clearer_photo"
        guardrail_notes.append("Photo clarity/exposure below threshold — request a sharper, well-lit photo of the unwrapped item.")
    elif p_damage < 0.50:
        final_action = "human_review"
        guardrail_notes.append("Claimed damage is not confirmed visually — routed to human CX review (never auto-rejected).")
    elif rules["value_unknown_guard_triggered"] and final_action == "auto_approve_low_value":
        final_action = "human_review"
        guardrail_notes.append("Item value missing or non-finite — unknown-value claims always route to human sign-off.")
    elif rules["high_value_guard_triggered"] and final_action == "auto_approve_low_value":
        final_action = "human_review"
        if threshold <= 0.0:
            guardrail_notes.append("Auto-approval disabled (auto_approve_max_eur = 0) — all claims route to human sign-off.")
        else:
            guardrail_notes.append(f"Value gate triggered (€{item_value_eur:.2f} > €{threshold:.0f}) — high-value approvals require human sign-off.")
    elif final_action == "auto_approve_low_value" and (p_damage < 0.72 or p_usable < 0.65):
        final_action = "human_review"
        guardrail_notes.append("Confidence below auto-approve threshold — safely routed to human review.")

    if not guardrail_notes:
        if final_action == "auto_approve_low_value":
            guardrail_notes.append(f"Visible damage matches claim and item value (€{item_value_eur:.2f}) is within the €{threshold:.0f} auto-approve ceiling.")
        elif final_action == "request_clearer_photo":
            guardrail_notes.append("Image does not clearly show the product condition — ask customer for a clearer photo.")
        else:
            guardrail_notes.append("Routed to human CX agent for final decision.")

    action_meta = {
        "auto_approve_low_value": {
            "label": "Fast-Track Auto-Approve",
            "tone": "emerald",
            "tag": "dg:auto-approve",
            "summary": "Visible damage matches the SKU claim within the configured euro ceiling. Safe to issue instant replacement or refund.",
        },
        "request_clearer_photo": {
            "label": "Request Clearer Photo",
            "tone": "amber",
            "tag": "dg:reshoot",
            "summary": "Photo is blurry, too dark, or only shows closed packaging. Use the returned dg:reshoot tag to ask for a clearer photo.",
        },
        "human_review": {
            "label": "Route to Human Review",
            "tone": "rose",
            "tag": "dg:human-review",
            "summary": "Photo does not confirm claimed damage, item value is high/unknown, or confidence is below threshold. Flagged for human CX review (no automatic denial).",
        },
    }[final_action]

    usage = data.get("usage") or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    est_cost_usd = round((input_tokens / 1_000_000) * 0.285, 6)

    return {
        "decision": {
            "final_action": final_action,
            "model_action": raw_action,
            "recommended_tag": action_meta["tag"],
            "action_label": action_meta["label"],
            "action_tone": action_meta["tone"],
            "summary": action_meta["summary"],
            "guardrail_notes": guardrail_notes,
            "human_in_the_loop_for_denials": True,
        },
        "probabilities": {
            "damage_consistent": p_damage,
            "photo_usable": p_usable,
            "routing_confidence": action_conf,
            "routing_distribution": action_probs,
        },
        "deterministic_rules": rules,
        "telemetry": {
            "model": meta_headers["model"],
            "tier": meta_headers["region"],
            "execution_region": meta_headers["execution_region"],
            "request_id": meta_headers["request_id"],
            "latency_ms": elapsed_ms,
            "gateway_latency_ms": meta_headers["gateway_latency_ms"],
            "input_tokens": input_tokens,
            "decisions": int(usage.get("decisions") or 3),
            "est_api_cost_usd": est_cost_usd,
            "zero_retention_policy": True,
            "tee_tier_model": True,
        },
    }


def parse_returns_csv(csv_text: str, max_rows: int = 100, reject_over_limit: bool = False) -> tuple[list[dict[str, Any]], int, list[str]]:
    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        raise LiveAPIError("CSV input is empty. Paste return rows or upload a CSV file.", status_code=400, code="empty_csv", retryable=False)

    sample_chunk = cleaned[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample_chunk, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        if sample_chunk.count(";") > sample_chunk.count(","):
            delimiter = ";"

    reader = csv.DictReader(io.StringIO(cleaned), delimiter=delimiter)
    if not reader.fieldnames:
        raise LiveAPIError("CSV header row could not be parsed.", status_code=400, code="invalid_csv", retryable=False)

    def find_col(fieldnames: list[str], candidates: tuple[str, ...]) -> str | None:
        norm = {f.strip().lower().replace(" ", "_").replace("-", "_"): f for f in fieldnames if f}
        for c in candidates:
            if c in norm:
                return norm[c]
        for k, orig in norm.items():
            for c in candidates:
                if c in k:
                    return orig
        return None

    fnames = list(reader.fieldnames)
    c_order = find_col(fnames, ("order_id", "order", "order_number", "rma_id", "rma", "name", "id"))
    c_sku = find_col(fnames, ("sku", "variant_sku", "product_sku", "item_sku", "sku_code"))
    c_title = find_col(fnames, ("product_title", "product_name", "product", "item_name", "title", "lineitem_name"))
    c_reason = find_col(fnames, ("return_reason", "reason", "selected_reason", "reason_code", "return_reason_category"))
    c_comment = find_col(fnames, ("customer_comment", "comment", "customer_note", "notes", "note", "feedback", "description", "reason_note"))
    c_value = find_col(fnames, ("item_value_eur", "item_value", "value", "price", "amount", "refund_amount", "subtotal"))

    if not c_reason and not c_comment:
        raise LiveAPIError(
            "CSV must include at least a return_reason and customer_comment column (Shopify, ReturnGO, Loop, or AfterShip export format).",
            status_code=400,
            code="missing_columns",
            retryable=False,
        )

    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    extra_col_rows = 0
    total_non_empty = 0

    for idx, raw in enumerate(reader, start=1):
        if raw.get(None):
            extra_col_rows += 1
        sku = (raw.get(c_sku) or "").strip() if c_sku else ""
        title = (raw.get(c_title) or "").strip() if c_title else ""
        reason = (raw.get(c_reason) or "").strip() if c_reason else ""
        comment = (raw.get(c_comment) or "").strip() if c_comment else ""
        order_id = (raw.get(c_order) or f"ROW-{idx}").strip() if c_order else f"ROW-{idx}"
        item_val = parse_optional_eur_value(raw.get(c_value) if c_value else None) or 0.0

        if not (sku or title or reason or comment):
            continue
        total_non_empty += 1
        if len(rows) < max_rows:
            rows.append({
                "row_index": idx,
                "order_id": order_id[:64],
                "sku": (sku or f"SKU-ROW-{idx}")[:80],
                "product_title": (title or sku or "Unnamed Product")[:180],
                "return_reason": (reason or "Unspecified")[:160],
                "customer_comment": comment[:800],
                "item_value_eur": item_val,
            })

    if not rows:
        raise LiveAPIError("No valid return rows found in CSV.", status_code=400, code="empty_csv", retryable=False)

    if reject_over_limit and total_non_empty > max_rows:
        raise LiveAPIError(
            f"CSV contains {total_non_empty} rows, exceeding the per-request batch limit of {max_rows} rows. Split into smaller batches so zero rows are dropped.",
            status_code=400,
            code="batch_limit_exceeded",
            retryable=False,
        )

    if extra_col_rows > 0:
        warnings.append(f"{extra_col_rows} CSV row(s) contained unquoted extra columns — check quoting on comments containing commas.")
    if total_non_empty > len(rows):
        warnings.append(f"Free preview audited the first {len(rows)} of {total_non_empty} rows. Upgrade to Starter (€49/mo) or 3PL/Scale (€129/mo) for larger automated batches.")

    return rows, total_non_empty, warnings


def _reason_already_reports_defect(reason: str) -> bool:
    r = (reason or "").lower()
    return any(k in r for k in ("damag", "defect", "broken", "fault", "shatter", "cracked", "torn", "quality", "beschäd", "defekt"))


async def audit_returns_csv(
    settings: Settings,
    csv_text: str,
    max_rows: int = 100,
    reject_over_limit: bool = False,
) -> dict[str, Any]:
    rows, total_rows_in_file, warnings = parse_returns_csv(csv_text, max_rows=max_rows, reject_over_limit=reject_over_limit)
    started = time.perf_counter()

    sem = asyncio.Semaphore(8)

    async def eval_one(row: dict[str, Any]) -> dict[str, Any]:
        # M9: Rows without a customer free-text comment are NEVER falsely marked consistent/healthy
        if not row["customer_comment"]:
            return {
                **row,
                "evaluated_by_ai": False,
                "reason_matches_comment": None,
                "hidden_sku_defect": None,
                "audit_category": "not_audited",
                "defect_kind": None,
                "audit_confidence": None,
                "input_tokens": 0,
                "request_id": "",
            }

        payload = {
            "model": settings.dm_model,
            "state": {
                "sku": row["sku"],
                "product_title": row["product_title"],
                "selected_return_reason": row["return_reason"],
                "customer_free_text_comment": row["customer_comment"],
                "item_value_eur": row["item_value_eur"],
            },
            "questions": {
                "reason_matches_comment": {
                    "type": "noul",
                    "instructions": "Does the customer's free-text comment genuinely match the selected dropdown return reason?",
                    "criteria": {
                        "true": "Comment supports and aligns with the selected return reason",
                        "false": "Comment contradicts the selected dropdown reason (e.g. selected Defective while saying changed mind, or selected Changed mind while describing a torn seam)",
                    },
                },
                "hidden_sku_defect": {
                    "type": "noul",
                    "instructions": "Does the customer comment indicate a product quality defect, poor packaging causing transit breakage, or an inaccurate product/sizing listing?",
                    "criteria": {
                        "true": "Comment reveals a real manufacturing flaw, broken transit packaging, or misleading size chart / product description",
                        "false": "No product quality, packaging, or listing defect described (pure preference or standard sizing preference)",
                    },
                },
                "audit_category": {
                    "type": "choice",
                    "instructions": "Classify this return row for e-commerce operations and merchandising review.",
                    "criteria": {
                        "consistent_return": "Normal return where comment matches reason and no systemic SKU defect is indicated",
                        "sku_quality_or_listing_defect": "Customer describes a quality flaw, breakage, or inaccurate listing/size chart (even if they picked Changed mind or Size too small)",
                        "reason_mismatch_fee_avoidance": "Customer selected Defective/Wrong item/Damaged but comment reveals preference, bracketing, wardrobing, or fee avoidance",
                    },
                },
            },
        }
        async with sem:
            data, meta, _ = await _post_dm(settings, "/v1/systemone", payload, timeout=25.0)

        ans = data.get("answers") or {}
        p_match = round(_extract_noul_prob(ans.get("reason_matches_comment")), 4)
        p_defect = round(_extract_noul_prob(ans.get("hidden_sku_defect")), 4)
        cat, cat_conf, _ = _extract_choice(ans.get("audit_category"), "consistent_return")
        usage = data.get("usage") or {}

        # Minor 15: Distinguish already-reported transit/quality damage vs hidden defects disguised under other reasons
        defect_kind = None
        if cat == "sku_quality_or_listing_defect" or p_defect >= 0.55:
            defect_kind = "reported_damage_cluster" if _reason_already_reports_defect(row["return_reason"]) else "hidden_sku_defect"

        return {
            **row,
            "evaluated_by_ai": True,
            "reason_matches_comment": p_match,
            "hidden_sku_defect": p_defect,
            "audit_category": cat,
            "defect_kind": defect_kind,
            "audit_confidence": cat_conf,
            "input_tokens": int(usage.get("input_tokens") or 0),
            "request_id": meta.get("request_id", ""),
            "execution_region": meta.get("execution_region", "eu-tee"),
        }

    evaluated = await asyncio.gather(*(eval_one(r) for r in rows))
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    sku_buckets: dict[str, dict[str, Any]] = {}
    total_tokens = 0
    ai_audited_count = 0
    not_audited_count = 0
    mismatch_count = 0
    sku_defect_count = 0
    hidden_defect_count = 0
    reported_damage_count = 0
    fee_avoidance_count = 0
    flagged_value = 0.0
    exec_region = "eu-tee"

    for r in evaluated:
        total_tokens += r["input_tokens"]
        if r.get("execution_region"):
            exec_region = r["execution_region"]

        b = sku_buckets.setdefault(r["sku"], {
            "sku": r["sku"],
            "product_title": r["product_title"],
            "rows": 0,
            "audited_rows": 0,
            "not_audited_rows": 0,
            "mismatch_rows": 0,
            "defect_rows": 0,
            "hidden_defect_rows": 0,
            "reported_damage_rows": 0,
            "fee_avoidance_rows": 0,
            "defect_prob_sum": 0.0,
            "mismatch_prob_sum": 0.0,
            "total_value_eur": 0.0,
        })
        b["rows"] += 1
        b["total_value_eur"] += r["item_value_eur"]

        if not r["evaluated_by_ai"]:
            not_audited_count += 1
            b["not_audited_rows"] += 1
            continue

        ai_audited_count += 1
        b["audited_rows"] += 1
        is_mismatch = r["reason_matches_comment"] < 0.50 or r["audit_category"] == "reason_mismatch_fee_avoidance"
        is_defect = r["hidden_sku_defect"] >= 0.55 or r["audit_category"] == "sku_quality_or_listing_defect"
        is_fee = r["audit_category"] == "reason_mismatch_fee_avoidance"

        b["defect_prob_sum"] += r["hidden_sku_defect"]
        b["mismatch_prob_sum"] += (1.0 - r["reason_matches_comment"])
        if is_mismatch:
            mismatch_count += 1
            b["mismatch_rows"] += 1
        if is_defect:
            sku_defect_count += 1
            b["defect_rows"] += 1
            if r["defect_kind"] == "reported_damage_cluster":
                reported_damage_count += 1
                b["reported_damage_rows"] += 1
            else:
                hidden_defect_count += 1
                b["hidden_defect_rows"] += 1
        if is_fee:
            fee_avoidance_count += 1
            b["fee_avoidance_rows"] += 1
        if is_defect or is_fee:
            flagged_value += r["item_value_eur"]

    if not_audited_count > 0:
        warnings.append(f"{not_audited_count} row(s) had no customer_comment and were marked 'not_audited' (excluded from defect/mismatch percentages).")

    sku_heatmap = []
    for b in sku_buckets.values():
        if b["audited_rows"] == 0:
            sku_heatmap.append({
                "sku": b["sku"],
                "product_title": b["product_title"],
                "return_count": b["rows"],
                "audited_rows": 0,
                "not_audited_rows": b["not_audited_rows"],
                "defect_rows": 0,
                "mismatch_rows": 0,
                "fee_avoidance_rows": 0,
                "avg_defect_prob": None,
                "avg_mismatch_prob": None,
                "at_risk_value_eur": round(b["total_value_eur"], 2),
                "severity": "not_audited",
                "top_signal": "Not Audited (No Comments)",
                "recommendation": "Export customer free-text comments from your return portal to audit this SKU.",
            })
            continue

        n = b["audited_rows"]
        avg_defect = round(b["defect_prob_sum"] / n, 3)
        avg_mismatch = round(b["mismatch_prob_sum"] / n, 3)
        if b["defect_rows"] >= max(1, math.ceil(n * 0.4)):
            severity = "critical"
            if b["reported_damage_rows"] >= b["hidden_defect_rows"]:
                top_signal = "Transit / Packaging Damage Cluster"
                recommendation = "Upgrade inner packaging padding and review carrier damage rates for this SKU."
            else:
                top_signal = "Hidden SKU Quality / Listing Defect"
                recommendation = "Audit batch QC and PDP size measurements — defects are being hidden under non-defect return reasons."
        elif b["fee_avoidance_rows"] >= max(1, math.ceil(n * 0.35)):
            severity = "warning"
            top_signal = "Reason Mismatch / Fee Avoidance"
            recommendation = "Require Damage Photo Gate before granting free 'Defective' return labels on this SKU."
        else:
            severity = "healthy"
            top_signal = "Consistent Returns"
            recommendation = "No systemic SKU defect or fee-avoidance cluster detected."

        sku_heatmap.append({
            "sku": b["sku"],
            "product_title": b["product_title"],
            "return_count": b["rows"],
            "audited_rows": n,
            "not_audited_rows": b["not_audited_rows"],
            "defect_rows": b["defect_rows"],
            "mismatch_rows": b["mismatch_rows"],
            "fee_avoidance_rows": b["fee_avoidance_rows"],
            "avg_defect_prob": avg_defect,
            "avg_mismatch_prob": avg_mismatch,
            "at_risk_value_eur": round(b["total_value_eur"], 2),
            "severity": severity,
            "top_signal": top_signal,
            "recommendation": recommendation,
        })

    severity_rank = {"critical": 0, "warning": 1, "healthy": 2, "not_audited": 3}
    sku_heatmap.sort(key=lambda x: (severity_rank[x["severity"]], -(x["avg_defect_prob"] or 0), -(x["avg_mismatch_prob"] or 0)))

    mismatch_rate_pct = round((mismatch_count / ai_audited_count) * 100, 1) if ai_audited_count > 0 else None
    est_cost_usd = round((total_tokens / 1_000_000) * 0.041, 6)

    return {
        "summary": {
            "total_rows_in_file": total_rows_in_file,
            "total_csv_rows_parsed": len(rows),
            "rows_evaluated_by_ai": ai_audited_count,
            "rows_not_audited": not_audited_count,
            "truncated_for_free_preview": total_rows_in_file > len(rows),
            "mismatch_count": mismatch_count,
            "mismatch_rate_pct": mismatch_rate_pct,
            "sku_defect_count": sku_defect_count,
            "hidden_defect_count": hidden_defect_count,
            "reported_damage_count": reported_damage_count,
            "fee_avoidance_count": fee_avoidance_count,
            "flagged_merchandise_value_eur": round(flagged_value, 2),
        },
        "warnings": warnings,
        "sku_heatmap": sku_heatmap,
        "rows": evaluated,
        "telemetry": {
            "model": settings.dm_model,
            "tier": settings.dm_region,
            "execution_region": exec_region,
            "latency_ms": elapsed_ms,
            "total_input_tokens": total_tokens,
            "est_api_cost_usd": est_cost_usd,
            "zero_retention_policy": True,
            "tee_tier_model": True,
        },
    }
