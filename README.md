# ReturnGuard — AI Damage Photo Gate & Return-Reason SKU Audit

Lightweight SSR web application & webhook API for Shopify merchants and 3PLs combining:
1. **Damage Photo Gate**: Deterministic RAM image checks (resolution, sharpness, brightness, EXIF strip, perceptual dHash, value ceiling) + single attested EU-TEE `reax-1.5` multimodal call (`POST /v1/multimodal`, 3 typed questions in 1 call). Zero image retention; human-in-the-loop required for all consumer denials.
2. **Return-Reason & SKU Audit**: Shopify / ReturnGO / Loop / AfterShip CSV analyzer (`POST /v1/systemone`, 3 typed questions per row on EU-TEE `reax-1.5`) producing a SKU Defect & Fee-Avoidance Heatmap + downloadable audited CSV.

## Live Production URL
- `https://returnguard.app.mintapis.com`

## Local Development
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Environment Variables
- `DM_API_KEY` — Scoped Decision Models EU-TEE API key (`reax-1.5`, `S1-Region: eu`)
- `STRIPE_SECRET_KEY` — Stripe secret key for Checkout & Billing Portal
- `STRIPE_PRICE_STARTER` — Stripe recurring monthly price ID (€49/mo net)
- `STRIPE_PRICE_SCALE` — Stripe recurring monthly price ID (€129/mo net)
- `APP_SECRET` — HMAC secret for deterministic subscriber Bearer webhook tokens
- `STATS_TOKEN` — Bearer token for zero-PII `/api/internal/stats`
- `APP_BASE_URL` — Public HTTPS origin (`https://returnguard.app.mintapis.com`)
