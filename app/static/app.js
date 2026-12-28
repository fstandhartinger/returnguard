(function () {
  "use strict";

  const SAMPLES = window.RG_SAMPLES || {};
  let lastCsvRows = [];

  function trackEvent(event, route) {
    try {
      fetch("/api/events", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ event, route: route || window.location.pathname }),
        keepalive: true,
      }).catch(() => {});
    } catch (_) {}
  }

  function escHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pct(val) {
    return Math.round(Math.max(0, Math.min(1, Number(val || 0))) * 100);
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-tab");
      document.querySelectorAll(".tab-btn").forEach((b) => {
        const active = b.getAttribute("data-tab") === target;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("active", p.id === "panel-" + target);
      });
      trackEvent("tab_switched", target);
    });
  });

  // Allow anchor links to open CSV tab directly (e.g. #csv-demo)
  if (window.location.hash === "#csv-demo") {
    const csvTab = document.querySelector('.tab-btn[data-tab="csv"]');
    if (csvTab) csvTab.click();
  }

  // Photo Demo
  const photoForm = document.getElementById("photo-demo-form");
  const photoResult = document.getElementById("photo-result-pane");
  const sampleInput = document.getElementById("photo-sample-id");
  const photoFileInput = document.getElementById("photo-file");
  const photoSubmitBtn = document.getElementById("photo-submit-btn");
  const photoQuotaBadge = document.getElementById("photo-quota-badge");

  function selectSample(sampleId) {
    const s = SAMPLES[sampleId];
    if (!s || !photoForm) return;
    sampleInput.value = sampleId;
    if (photoFileInput) photoFileInput.value = "";
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.value = val;
    };
    setVal("photo-sku-code", s.sku_code);
    setVal("photo-sku-title", s.sku_title);
    setVal("photo-claimed-reason", s.claimed_reason);
    setVal("photo-customer-note", s.customer_note);
    setVal("photo-item-value", s.item_value_eur);

    document.querySelectorAll(".sample-card").forEach((card) => {
      card.classList.toggle("selected", card.getAttribute("data-sample-id") === sampleId);
    });
  }

  document.querySelectorAll(".sample-card").forEach((card) => {
    card.addEventListener("click", () => {
      const sid = card.getAttribute("data-sample-id");
      selectSample(sid);
      if (photoForm) {
        photoForm.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });
  });

  if (photoFileInput) {
    photoFileInput.addEventListener("change", () => {
      if (photoFileInput.files && photoFileInput.files.length > 0) {
        sampleInput.value = "";
        document.querySelectorAll(".sample-card").forEach((c) => c.classList.remove("selected"));
      }
    });
  }

  function renderPhotoResult(data) {
    if (!photoResult) return;
    const dec = data.decision || {};
    const prob = data.probabilities || {};
    const rules = data.deterministic_rules || {};
    const tel = data.telemetry || {};

    const pDamage = pct(prob.damage_consistent);
    const pUsable = pct(prob.photo_usable);
    const pConf = pct(prob.routing_confidence);
    const tone = dec.action_tone || "slate";
    const notes = (dec.guardrail_notes || []).map((n) => `<li>${escHtml(n)}</li>`).join("");

    const dist = prob.routing_distribution || {};
    const distRows = Object.entries(dist)
      .sort((a, b) => b[1] - a[1])
      .map(([k, v]) => `<span><code>${escHtml(k)}</code>: ${pct(v)}%</span>`)
      .join(" &nbsp;·&nbsp; ");

    photoResult.innerHTML = `
      <div class="result-banner ${escHtml(tone)}" data-action="${escHtml(dec.final_action)}">
        <span class="pill pill-${escHtml(tone)}">${escHtml(dec.final_action)}</span>
        <h3>${escHtml(dec.action_label)}</h3>
        <p>${escHtml(dec.summary)}</p>
        ${notes ? `<ul style="margin:8px 0 0 18px;padding:0;font-size:0.83rem;color:#334155">${notes}</ul>` : ""}
      </div>

      <div class="prob-list">
        <div>
          <div class="prob-item-head"><span>1. Damage visible &amp; consistent with claim</span><span>${pDamage}%</span></div>
          <div class="prob-bar"><div class="prob-fill ${pDamage >= 65 ? "" : pDamage >= 40 ? "amber" : "rose"}" style="width:${pDamage}%"></div></div>
        </div>
        <div>
          <div class="prob-item-head"><span>2. Photo sharp, well-lit &amp; inspectable</span><span>${pUsable}%</span></div>
          <div class="prob-bar"><div class="prob-fill ${pUsable >= 65 ? "" : pUsable >= 40 ? "amber" : "rose"}" style="width:${pUsable}%"></div></div>
        </div>
        <div>
          <div class="prob-item-head"><span>3. Routing confidence (${escHtml(dec.model_action)})</span><span>${pConf}%</span></div>
          <div class="prob-bar"><div class="prob-fill" style="width:${pConf}%"></div></div>
          ${distRows ? `<div style="font-size:0.74rem;color:#64748b;margin-top:5px">${distRows}</div>` : ""}
        </div>
      </div>

      <div class="rule-grid">
        <div class="rule-chip"><strong>Resolution &amp; EXIF</strong><span>${escHtml(rules.original_width)}×${escHtml(rules.original_height)}px · EXIF stripped</span></div>
        <div class="rule-chip"><strong>Sharpness &amp; Exposure</strong><span>Score ${escHtml(rules.sharpness_score)} · Lum ${escHtml(rules.brightness_mean)}</span></div>
        <div class="rule-chip"><strong>Duplicate Fingerprint (dHash)</strong><span><code>${escHtml(rules.perceptual_dhash)}</code></span></div>
        <div class="rule-chip"><strong>Human-in-the-Loop Policy</strong><span>${rules.high_value_guard_triggered ? "High-value gate (&gt; €80) active" : "Advisory only · zero auto-denials"}</span></div>
      </div>

      <div class="tee-receipt">
        <strong>EU-TEE ZERO-RETENTION RECEIPT</strong><br>
        Model: ${escHtml(tel.model)} (${escHtml(tel.tier)} / ${escHtml(tel.execution_region)}) · Latency: ${escHtml(tel.latency_ms)} ms<br>
        Tokens: ${escHtml(tel.input_tokens)} in / 0 out · Est. API cost: $${Number(tel.est_api_cost_usd || 0).toFixed(5)} · Request: ${escHtml(tel.request_id || "n/a")}<br>
        Photo buffer cleared from RAM immediately (0 bytes written to disk).
      </div>

      <div class="upgrade-inline">
        <div>
          <strong>Automate this in ReturnGO, Loop, AfterShip or Gorgias</strong>
          <p>€49/mo net for 1,000 live webhook checks + SKU CSV audits.</p>
        </div>
        <form method="post" action="/api/checkout" style="margin:0">
          <input type="hidden" name="plan" value="starter_49">
          <button type="submit" class="btn btn-primary btn-sm">Start Starter — €49/mo →</button>
        </form>
      </div>
    `;
  }

  if (photoForm) {
    photoForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const origText = photoSubmitBtn.innerHTML;
      photoSubmitBtn.disabled = true;
      photoSubmitBtn.innerHTML = '<span class="spinner"></span> Running EU-TEE reax-1.5…';

      const fd = new FormData(photoForm);
      try {
        const resp = await fetch("/api/demo/photo", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) {
          const msg = (data.error && data.error.message) || "Could not analyze photo.";
          const upgrade = resp.status === 429
            ? `<div style="margin-top:10px"><form method="post" action="/api/checkout"><input type="hidden" name="plan" value="starter_49"><button type="submit" class="btn btn-primary btn-sm">Upgrade to Starter (€49/mo) →</button></form></div>`
            : "";
          photoResult.innerHTML = `<div class="alert-error"><strong>Check could not complete (HTTP ${resp.status}):</strong> ${escHtml(msg)}${upgrade}</div>`;
          return;
        }
        renderPhotoResult(data);
        if (photoQuotaBadge && data.rate_limit) {
          photoQuotaBadge.textContent = `${data.rate_limit.remaining} of ${data.rate_limit.limit} free photo checks left today`;
        }
      } catch (err) {
        photoResult.innerHTML = `<div class="alert-error">Network error while contacting ReturnGuard API. Please retry.</div>`;
      } finally {
        photoSubmitBtn.disabled = false;
        photoSubmitBtn.innerHTML = origText;
      }
    });
  }

  // CSV Audit Demo
  const csvForm = document.getElementById("csv-demo-form");
  const csvResult = document.getElementById("csv-result-pane");
  const csvSubmitBtn = document.getElementById("csv-submit-btn");
  const csvSampleBtn = document.getElementById("csv-load-sample-btn");
  const csvTextarea = document.getElementById("csv-text-input");
  const csvFileInput = document.getElementById("csv-file-input");

  if (csvSampleBtn) {
    csvSampleBtn.addEventListener("click", async () => {
      csvSampleBtn.disabled = true;
      try {
        const resp = await fetch("/api/demo/sample-csv");
        const text = await resp.text();
        if (csvTextarea) csvTextarea.value = text;
        if (csvFileInput) csvFileInput.value = "";
        if (csvForm) csvForm.dispatchEvent(new Event("submit", { cancelable: true }));
      } finally {
        csvSampleBtn.disabled = false;
      }
    });
  }

  function renderCsvResult(data) {
    if (!csvResult) return;
    const s = data.summary || {};
    const heatmap = data.sku_heatmap || [];
    const rows = data.rows || [];
    const tel = data.telemetry || {};
    lastCsvRows = rows;

    const heatRowsHtml = heatmap.map((h) => {
      const pillCls = h.severity === "critical" ? "pill-rose" : h.severity === "warning" ? "pill-amber" : "pill-emerald";
      return `
        <tr>
          <td><strong>${escHtml(h.sku)}</strong><div style="font-size:0.78rem;color:#64748b">${escHtml(h.product_title)}</div></td>
          <td>${escHtml(h.return_count)}</td>
          <td><span class="pill ${pillCls}">${escHtml(h.top_signal)}</span></td>
          <td>${Math.round(h.avg_defect_prob * 100)}% defect<br><span style="color:#64748b;font-size:0.78rem">${Math.round(h.avg_mismatch_prob * 100)}% mismatch</span></td>
          <td style="font-size:0.82rem;color:#334155">${escHtml(h.recommendation)}</td>
        </tr>
      `;
    }).join("");

    const detailRowsHtml = rows.map((r) => {
      const cat = r.audit_category;
      const badge = cat === "sku_quality_or_listing_defect"
        ? '<span class="pill pill-rose">Hidden SKU Defect</span>'
        : cat === "reason_mismatch_fee_avoidance"
        ? '<span class="pill pill-amber">Reason Mismatch / Fee Avoidance</span>'
        : '<span class="pill pill-emerald">Consistent</span>';
      return `
        <tr data-cat="${escHtml(cat)}">
          <td><code>${escHtml(r.order_id)}</code><div style="font-size:0.75rem;color:#64748b">${escHtml(r.sku)}</div></td>
          <td><strong>${escHtml(r.return_reason)}</strong></td>
          <td style="max-width:310px">${escHtml(r.customer_comment)}</td>
          <td>${badge}</td>
          <td style="white-space:nowrap;font-size:0.78rem">Match ${pct(r.reason_matches_comment)}%<br>Defect ${pct(r.hidden_sku_defect)}%</td>
        </tr>
      `;
    }).join("");

    csvResult.innerHTML = `
      <div class="kpi-strip">
        <div class="kpi-card"><div class="kpi-label">Rows Audited</div><div class="kpi-val">${escHtml(s.rows_evaluated_by_ai)} / ${escHtml(s.total_csv_rows_parsed)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Reason Mismatches</div><div class="kpi-val amber">${escHtml(s.mismatch_rate_pct)}% (${escHtml(s.mismatch_count)})</div></div>
        <div class="kpi-card"><div class="kpi-label">Hidden SKU Defects</div><div class="kpi-val rose">${escHtml(s.sku_defect_count)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Flagged Order Value</div><div class="kpi-val emerald">€${Number(s.flagged_merchandise_value_eur || 0).toFixed(0)}</div></div>
      </div>

      <h4 style="margin:14px 0 6px;font-size:0.95rem">SKU Defect &amp; Mislabeling Heatmap</h4>
      <div class="table-wrap">
        <table>
          <thead><tr><th>SKU / Product</th><th>Returns</th><th>Detected Signal</th><th>Calibrated Score</th><th>Recommended Action</th></tr></thead>
          <tbody>${heatRowsHtml}</tbody>
        </table>
      </div>

      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:18px;flex-wrap:wrap">
        <h4 style="margin:0;font-size:0.95rem">Row-Level Audit Breakdown</h4>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-outline btn-sm csv-filter" data-filter="all">All (${rows.length})</button>
          <button type="button" class="btn btn-outline btn-sm csv-filter" data-filter="sku_quality_or_listing_defect">SKU Defects</button>
          <button type="button" class="btn btn-outline btn-sm csv-filter" data-filter="reason_mismatch_fee_avoidance">Mismatches</button>
          <button type="button" class="btn btn-dark btn-sm" id="download-audited-csv">Download Audited CSV</button>
        </div>
      </div>

      <div class="table-wrap">
        <table id="csv-detail-table">
          <thead><tr><th>Order / SKU</th><th>Selected Reason</th><th>Customer Comment</th><th>Audit Flag</th><th>Probabilities</th></tr></thead>
          <tbody>${detailRowsHtml}</tbody>
        </table>
      </div>

      <div class="tee-receipt">
        <strong>EU-TEE ZERO-RETENTION BATCH RECEIPT</strong><br>
        Model: ${escHtml(tel.model)} (${escHtml(tel.tier)} / ${escHtml(tel.execution_region)}) · Total batch latency: ${escHtml(tel.latency_ms)} ms · Input tokens: ${escHtml(tel.total_input_tokens)} · Est. API cost: $${Number(tel.est_api_cost_usd || 0).toFixed(5)}<br>
        CSV rows processed in memory only — discarded immediately after response.
      </div>

      <div class="upgrade-inline">
        <div>
          <strong>Audit 1,000–5,000 monthly returns automatically via webhook</strong>
          <p>Connect Shopify, ReturnGO, Loop or AfterShip for €49/mo net.</p>
        </div>
        <form method="post" action="/api/checkout" style="margin:0">
          <input type="hidden" name="plan" value="starter_49">
          <button type="submit" class="btn btn-primary btn-sm">Start Starter — €49/mo →</button>
        </form>
      </div>
    `;

    csvResult.querySelectorAll(".csv-filter").forEach((fb) => {
      fb.addEventListener("click", () => {
        const f = fb.getAttribute("data-filter");
        csvResult.querySelectorAll("#csv-detail-table tbody tr").forEach((tr) => {
          tr.style.display = f === "all" || tr.getAttribute("data-cat") === f ? "" : "none";
        });
      });
    });

    const dlBtn = document.getElementById("download-audited-csv");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        const header = ["order_id", "sku", "return_reason", "audit_category", "reason_matches_prob", "hidden_sku_defect_prob", "item_value_eur", "customer_comment"];
        const csvLines = [header.join(",")].concat(
          lastCsvRows.map((r) =>
            [
              r.order_id, r.sku, r.return_reason, r.audit_category,
              r.reason_matches_comment, r.hidden_sku_defect, r.item_value_eur, r.customer_comment
            ].map((v) => '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"').join(",")
          )
        );
        const blob = new Blob([csvLines.join("\n")], { type: "text/csv;charset=utf-8;" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "returnguard-audited-returns.csv";
        a.click();
        URL.revokeObjectURL(url);
      });
    }
  }

  if (csvForm) {
    csvForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const origText = csvSubmitBtn.innerHTML;
      csvSubmitBtn.disabled = true;
      csvSubmitBtn.innerHTML = '<span class="spinner"></span> Auditing rows on EU-TEE…';

      const fd = new FormData(csvForm);
      if (!csvTextarea.value.trim() && !(csvFileInput && csvFileInput.files && csvFileInput.files.length > 0)) {
        fd.set("use_sample", "1");
      }
      try {
        const resp = await fetch("/api/demo/csv", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) {
          const msg = (data.error && data.error.message) || "CSV audit failed.";
          csvResult.innerHTML = `<div class="alert-error"><strong>Audit error (HTTP ${resp.status}):</strong> ${escHtml(msg)}</div>`;
          return;
        }
        renderCsvResult(data);
      } catch (_) {
        csvResult.innerHTML = `<div class="alert-error">Network error while auditing CSV. Please retry.</div>`;
      } finally {
        csvSubmitBtn.disabled = false;
        csvSubmitBtn.innerHTML = origText;
      }
    });
  }

  // ROI Calculator on /return-fraud-check-calculator
  const calcForm = document.getElementById("roi-calculator-form");
  if (calcForm) {
    const updateCalc = () => {
      const orders = Math.max(100, Number(document.getElementById("calc-orders").value || 2500));
      const retRate = Math.max(1, Math.min(80, Number(document.getElementById("calc-ret-rate").value || 19.3))) / 100;
      const aov = Math.max(10, Number(document.getElementById("calc-aov").value || 85));
      const photoShare = Math.max(5, Math.min(100, Number(document.getElementById("calc-photo-share").value || 25))) / 100;
      const minsPerReview = Math.max(0.5, Number(document.getElementById("calc-mins").value || 4));
      const agentCostHr = Math.max(10, Number(document.getElementById("calc-wage").value || 28));
      const mismatchShare = Math.max(1, Math.min(50, Number(document.getElementById("calc-mismatch").value || 10))) / 100;

      const monthlyReturns = Math.round(orders * retRate);
      const monthlyPhotos = Math.round(monthlyReturns * photoShare);
      // Assume pre-screening saves ~65% of manual photo triage minutes
      const hoursSavedMo = (monthlyPhotos * minsPerReview * 0.65) / 60;
      const laborSavedMo = hoursSavedMo * agentCostHr;
      // Conservative recovery on fee avoidance (6.90 EUR shipping) + partial preventable defect/claim leakage (15% of mismatch value)
      const leakageSavedMo = monthlyReturns * mismatchShare * (6.9 + aov * 0.08);
      const planCost = monthlyReturns > 1000 ? 129 : 49;
      const planName = monthlyReturns > 1000 ? "3PL / Scale (€129/mo)" : "Starter (€49/mo)";
      const planSlug = monthlyReturns > 1000 ? "scale_129" : "starter_49";
      const netBenefitMo = Math.max(0, laborSavedMo + leakageSavedMo - planCost);
      const netAnnual = netBenefitMo * 12;
      const portalSavingsAnnual = Math.max(0, (297 * 0.92 - planCost) * 12);

      const setTxt = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = v;
      };
      setTxt("out-monthly-returns", monthlyReturns.toLocaleString("en-US"));
      setTxt("out-monthly-photos", monthlyPhotos.toLocaleString("en-US"));
      setTxt("out-hours-saved", hoursSavedMo.toFixed(1) + " h / mo");
      setTxt("out-labor-saved", "€" + Math.round(laborSavedMo).toLocaleString("en-US") + " / mo");
      setTxt("out-leakage-saved", "€" + Math.round(leakageSavedMo).toLocaleString("en-US") + " / mo");
      setTxt("out-net-annual", "€" + Math.round(netAnnual).toLocaleString("en-US") + " / yr");
      setTxt("out-portal-savings", "€" + Math.round(portalSavingsAnnual).toLocaleString("en-US") + " / yr");
      setTxt("out-recommended-plan", planName);
      const hiddenPlan = document.getElementById("calc-checkout-plan");
      if (hiddenPlan) hiddenPlan.value = planSlug;
    };
    calcForm.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", () => {
        updateCalc();
      });
    });
    calcForm.addEventListener("change", () => trackEvent("calculator_used", "/return-fraud-check-calculator"));
    updateCalc();
  }

  // Copy buttons
  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const el = document.getElementById(btn.getAttribute("data-copy-target"));
      if (!el) return;
      try {
        await navigator.clipboard.writeText(el.textContent.trim());
        const prev = btn.textContent;
        btn.textContent = "Copied!";
        trackEvent("webhook_copied", window.location.pathname);
        setTimeout(() => { btn.textContent = prev; }, 1600);
      } catch (_) {}
    });
  });
})();
