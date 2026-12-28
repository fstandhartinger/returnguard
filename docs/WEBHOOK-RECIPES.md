# DamageGate Webhook & API Recipes (Shopify Flow, Gorgias, ReturnGO, Loop & AfterShip)

DamageGate accepts **JSON with HTTPS `photo_url`** (SSRF-protected, public IPs only), **JSON with `photo_base64`**, or **multipart file upload** on `POST https://damagegate.decisionmodels.io/api/v1/webhook/return-photo`.

## 1. JSON Photo Webhook (Shopify Flow *Send HTTP request* & Gorgias HTTP Integrations)
```bash
curl -X POST https://damagegate.decisionmodels.io/api/v1/webhook/return-photo \
  -H "Authorization: Bearer dg_live_YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "photo_url": "https://cdn.yourstore.com/rma/10486.jpg",
    "sku_code": "SKU-MUG-CER-02",
    "sku_title": "Nordic Matte Ceramic Mug 350ml",
    "claimed_reason": "Arrived damaged",
    "customer_note": "Cracked down the side on arrival",
    "item_value_eur": 24.00,
    "auto_approve_max_eur": 80.00
  }'
```

Response excerpt:
```json
{
  "decision": {
    "final_action": "auto_approve_low_value",
    "recommended_tag": "dg:auto-approve",
    "human_in_the_loop_for_denials": true
  },
  "probabilities": {
    "damage_consistent": 0.98,
    "photo_usable": 0.98,
    "routing_confidence": 0.97
  },
  "deterministic_rules": {
    "exif_stripped": true,
    "perceptual_dhash": "69a44c32321c1abf",
    "high_value_guard_triggered": false
  },
  "quota": {
    "month": "2026-12",
    "used": 1,
    "limit": 1000,
    "remaining": 999
  }
}
```

Use `decision.recommended_tag` (`dg:auto-approve`, `dg:reshoot`, or `dg:human-review`) directly in your Shopify Flow order/return tagging action or Gorgias ticket tagging rule. `auto_approve_max_eur` accepts `0`–`500` (default `80`; pass `0` to disable auto-approval completely; out-of-range values return HTTP `400`).

## 2. Returns CSV Batch Audit (ReturnGO Premium/Pro, Loop, AfterShip, Shopify Admin)
```bash
curl -X POST https://damagegate.decisionmodels.io/api/v1/webhook/return-csv \
  -H "Authorization: Bearer dg_live_YOUR_TOKEN" \
  -F "csv_file=@shopify-returns-export.csv"
```
- Starter (€49/mo net): 1,000 metered checks/month, up to 250 rows per CSV request.
- 3PL / Scale (€129/mo net): 5,000 metered checks/month, up to 500 rows per CSV request.
- Rows without `customer_comment` are marked `not_audited` and consume 0 quota. Batches exceeding the request or monthly limit return a clear HTTP 400/429 error — zero rows are silently dropped.

## 3. Check Quota & Manage Billing
```bash
curl -H "Authorization: Bearer dg_live_YOUR_TOKEN" https://damagegate.decisionmodels.io/api/v1/usage
```
Or visit `https://damagegate.decisionmodels.io/manage` to check remaining checks and open the Stripe Customer Portal.
