# DamageGate — AI Damage Photo Gate & Return-Reason SKU Audit

Lightweight SSR web application & webhook API for Shopify brands and 3PL warehouses combining:
1. **Damage Photo Gate**: Deterministic RAM checks (resolution, sharpness, brightness, EXIF strip, perceptual dHash, configurable `auto_approve_max_eur` ceiling) + single attested EU-TEE `reax-1.5` multimodal call (`POST /v1/multimodal`, 3 typed questions in 1 call). Supports JSON (`photo_url` with SSRF guard or `photo_base64`) and multipart uploads. Zero image storage; human-in-the-loop required for denials and unknown/high item values.
2. **Return-Reason & SKU Audit**: Shopify / ReturnGO / Loop / AfterShip CSV analyzer (`POST /v1/systemone`, 3 typed questions per comment row on EU-TEE `reax-1.5`) producing a SKU Defect & Fee-Avoidance Heatmap + formula-safe audited CSV export.

## Live Production URL
- Primary: https://damagegate.decisionmodels.io
- Older addresses `damagegate.app.mintapis.com` and `returnguard.app.mintapis.com`: pages redirect (301), API and webhook calls keep working there

## Webhook Integration Guide
See [docs/WEBHOOK-RECIPES.md](docs/WEBHOOK-RECIPES.md) for JSON `photo_url` recipes (Shopify Flow, Gorgias HTTP Integrations) and CSV batch automation.
