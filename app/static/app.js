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

  function csvSafeCell(val) {
    let s = String(val == null ? "" : val);
    // Minor 5: Neutralize spreadsheet formula injection (=, +, -, @, tab, CR)
    if (/^[=+\-@\t\r]/.test(s)) {
      s = "'" + s;
    }
    return '"' + s.replace(/"/g, '""') + '"';
  }

  function pct(val) {
    return Math.round(Math.max(0, Math.min(1, Number(val || 0))) * 100);
  }

  function activateTab(target) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.getAttribute("data-tab") === target;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === "panel-" + target);
    });
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-tab");
      activateTab(target);
      trackEvent("tab_switched", target);
    });
  });

  function syncTabFromHash() {
    if (window.location.hash === "#csv-demo") {
      activateTab("csv");
      const wb = document.getElementById("demo");
      if (wb) wb.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }
  syncTabFromHash();
  window.addEventListener("hashchange", syncTabFromHash);
  // Minor 6: Footer/nav links to /#csv-demo while already on /
  document.querySelectorAll('a[href$="#csv-demo"]').forEach((link) => {
    link.addEventListener("click", (ev) => {
      if (window.location.pathname === "/") {
        ev.preventDefault();
        window.history.replaceState(null, "", "#csv-demo");
        syncTabFromHash();
      }
    });
  });

  // Photo Demo
  const photoForm = document.getElementById("photo-demo-form");
  const photoResult = document.getElementById("photo-result-pane");
  const sampleInput = document.getElementById("photo-sample-id");
  const photoFileInput = document.getElementById("photo-file");
  const photoSubmitBtn = document.getElementById("photo-submit-btn");
  const photoQuotaBadge = document.getElementById("photo-quota-badge");

  function setVal(id, val) {
    const el = document.getElementById(id);
    if (el) el.value = val;
  }

  function selectSample(sampleId) {
    const s = SAMPLES[sampleId];
    if (!s || !photoForm) return;
    sampleInput.value = sampleId;
    if (photoFileInput) photoFileInput.value = "";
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
      card.classList.add("loading");
      if (photoForm) {
        photoForm.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });
  });

  // Minor 14: Uploading own photo clears mug sample fields so metadata never leaks onto user photo
  if (photoFileInput) {
    photoFileInput.addEventListener("change", () => {
      if (photoFileInput.files && photoFileInput.files.length > 0) {
        sampleInput.value = "";
        document.querySelectorAll(".sample-card").forEach((c) => c.classList.remove("selected"));
        setVal("photo-sku-code", "");
        setVal("photo-sku-title", "");
        setVal("photo-claimed-reason", "");
        setVal("photo-customer-note", "");
        setVal("photo-item-value", "");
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

    const policyText = rules.value_unknown_guard_triggered
      ? "Item value missing → human review required"
      : rules.high_value_guard_triggered
      ? `High-value gate (> €${escHtml(rules.high_value_threshold_eur)}) active`
      : "Advisory only · zero auto-denials";

    photoResult.innerHTML = `
      <div class="result-banner ${escHtml(tone)}" data-action="${escHtml(dec.final_action)}">
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <span class="pill pill-${escHtml(tone)}">${escHtml(dec.final_action)}</span>
          <span class="pill pill-slate">Tag: <code>${escHtml(dec.recommended_tag || "")}</code></span>
        </div>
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
        <div class="rule-chip"><strong>Perceptual Hash (dHash)</strong><span><code>${escHtml(rules.perceptual_dhash)}</code></span></div>
        <div class="rule-chip"><strong>Human-in-the-Loop Policy</strong><span>${policyText}</span></div>
      </div>

      <div class="tee-receipt">
        <strong>EU-TEE ZERO-RETENTION RECEIPT</strong><br>
        Model: ${escHtml(tel.model)} (${escHtml(tel.tier)} / ${escHtml(tel.execution_region)}) · Latency: ${escHtml(tel.latency_ms)} ms<br>
        Tokens: ${escHtml(tel.input_tokens)} in / 0 out · Est. API cost: $${Number(tel.est_api_cost_usd || 0).toFixed(5)} · Request: ${escHtml(tel.request_id || "n/a")}<br>
        Photo buffer cleared from RAM immediately (zero image storage).
      </div>

      <div class="upgrade-inline">
        <div>
          <strong>Automate via JSON Webhook in Shopify Flow or Gorgias</strong>
          <p>€49/mo net (billed in EUR) for 1,000 monthly checks + SKU CSV audits.</p>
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

      if (photoResult) {
        photoResult.innerHTML = `
          <div class="result-empty">
            <div style="margin-bottom:10px"><span class="spinner-dark"></span></div>
            <h3>Screening photo on European TEE…</h3>
            <p style="margin:0;font-size:0.88rem">Stripping EXIF in RAM and running 3 calibrated checks via <code>reax-1.5</code>.</p>
          </div>
        `;
        // M15: Immediately bring result pane into view on mobile so tap feedback is instant
        if (window.innerWidth <= 960) {
          photoResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }

      const fd = new FormData(photoForm);
      try {
        const resp = await fetch("/api/demo/photo", { method: "POST", body: fd });
        let data = {};
        try { data = await resp.json(); } catch (_) {}
        if (!resp.ok) {
          const msg = (data.error && data.error.message) || "Could not analyze photo.";
          const upgrade = resp.status === 429
            ? `<div style="margin-top:10px"><form method="post" action="/api/checkout"><input type="hidden" name="plan" value="starter_49"><button type="submit" class="btn btn-primary btn-sm">Upgrade to Starter (€49/mo net) →</button></form></div>`
            : "";
          photoResult.innerHTML = `<div class="alert-error"><strong>Check could not complete (HTTP ${resp.status}):</strong> ${escHtml(msg)}${upgrade}</div>`;
          return;
        }
        renderPhotoResult(data);
        if (window.innerWidth <= 960) {
          photoResult.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        if (photoQuotaBadge && data.rate_limit) {
          photoQuotaBadge.textContent = `${data.rate_limit.remaining} of ${data.rate_limit.limit} free today`;
        }
      } catch (_) {
        photoResult.innerHTML = `<div class="alert-error">Network error while contacting DamageGate API. Please retry.</div>`;
      } finally {
        photoSubmitBtn.disabled = false;
        photoSubmitBtn.innerHTML = origText;
        document.querySelectorAll(".sample-card.loading").forEach((c) => c.classList.remove("loading"));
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
    const warnings = data.warnings || [];
    const heatmap = data.sku_heatmap || [];
    const rows = data.rows || [];
    const tel = data.telemetry || {};
    lastCsvRows = rows;

    const warnHtml = warnings.length
      ? `<div class="alert-warn"><strong>Audit notices:</strong><ul style="margin:6px 0 0 18px;padding:0">${warnings.map((w) => `<li>${escHtml(w)}</li>`).join("")}</ul></div>`
      : "";

    const heatRowsHtml = heatmap.map((h) => {
      const pillCls = h.severity === "critical" ? "pill-rose" : h.severity === "warning" ? "pill-amber" : h.severity === "not_audited" ? "pill-slate" : "pill-emerald";
      const scoreCell = h.severity === "not_audited"
        ? '<span style="color:#64748b">Not audited<br>(no comments)</span>'
        : `${Math.round((h.avg_defect_prob || 0) * 100)}% defect<br><span style="color:#64748b;font-size:0.78rem">${Math.round((h.avg_mismatch_prob || 0) * 100)}% mismatch</span>`;
      return `
        <tr>
          <td><strong>${escHtml(h.sku)}</strong><div style="font-size:0.78rem;color:#64748b">${escHtml(h.product_title)}</div></td>
          <td>${escHtml(h.audited_rows)} / ${escHtml(h.return_count)}</td>
          <td><span class="pill ${pillCls}">${escHtml(h.top_signal)}</span></td>
          <td>${scoreCell}</td>
          <td style="font-size:0.82rem;color:#334155">${escHtml(h.recommendation)}</td>
        </tr>
      `;
    }).join("");

    const detailRowsHtml = rows.map((r) => {
      const cat = r.audit_category;
      let badge = '<span class="pill pill-emerald">Consistent</span>';
      if (cat === "not_audited") {
        badge = '<span class="pill pill-slate">Not Audited (No Comment)</span>';
      } else if (cat === "sku_quality_or_listing_defect") {
        badge = r.defect_kind === "reported_damage_cluster"
          ? '<span class="pill pill-rose">Transit / Quality Damage</span>'
          : '<span class="pill pill-rose">Hidden SKU Defect</span>';
      } else if (cat === "reason_mismatch_fee_avoidance") {
        badge = '<span class="pill pill-amber">Reason Mismatch / Fee Avoidance</span>';
      }
      const probCell = r.evaluated_by_ai
        ? `Match ${pct(r.reason_matches_comment)}%<br>Defect ${pct(r.hidden_sku_defect)}%`
        : `<span style="color:#64748b">Not audited</span>`;
      return `
        <tr data-cat="${escHtml(cat)}">
          <td><code>${escHtml(r.order_id)}</code><div style="font-size:0.75rem;color:#64748b">${escHtml(r.sku)} · €${Number(r.item_value_eur || 0).toFixed(0)}</div></td>
          <td><strong>${escHtml(r.return_reason)}</strong></td>
          <td style="max-width:310px">${escHtml(r.customer_comment || "—")}</td>
          <td>${badge}</td>
          <td style="white-space:nowrap;font-size:0.78rem">${probCell}</td>
        </tr>
      `;
    }).join("");

    const mismatchDisplay = s.mismatch_rate_pct == null ? "N/A" : `${escHtml(s.mismatch_rate_pct)}% (${escHtml(s.mismatch_count)})`;

    csvResult.innerHTML = `
      ${warnHtml}
      <div class="kpi-strip">
        <div class="kpi-card"><div class="kpi-label">Rows Audited (AI)</div><div class="kpi-val">${escHtml(s.rows_evaluated_by_ai)} / ${escHtml(s.total_rows_in_file)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Reason Mismatches</div><div class="kpi-val amber">${mismatchDisplay}</div></div>
        <div class="kpi-card"><div class="kpi-label">SKU Defects Flagged</div><div class="kpi-val rose">${escHtml(s.sku_defect_count)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Flagged Order Value</div><div class="kpi-val emerald">€${Number(s.flagged_merchandise_value_eur || 0).toFixed(0)}</div></div>
      </div>

      <h4 style="margin:14px 0 6px;font-size:0.95rem">SKU Defect &amp; Mislabeling Heatmap</h4>
      <div class="table-wrap">
        <table>
          <thead><tr><th>SKU / Product</th><th>Audited</th><th>Detected Signal</th><th>Calibrated Score</th><th>Recommended Action</th></tr></thead>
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
          <strong>Audit 1,000–5,000 monthly returns automatically via API</strong>
          <p>Starter €49/mo net (1,000 checks) or 3PL/Scale €129/mo net (5,000 checks).</p>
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
        const header = ["order_id", "sku", "return_reason", "audit_category", "defect_kind", "reason_matches_prob", "hidden_sku_defect_prob", "item_value_eur", "customer_comment"];
        const csvLines = [header.join(",")].concat(
          lastCsvRows.map((r) =>
            [
              r.order_id, r.sku, r.return_reason, r.audit_category, r.defect_kind || "",
              r.reason_matches_comment == null ? "" : r.reason_matches_comment,
              r.hidden_sku_defect == null ? "" : r.hidden_sku_defect,
              r.item_value_eur, r.customer_comment
            ].map(csvSafeCell).join(",")
          )
        );
        const blob = new Blob([csvLines.join("\n")], { type: "text/csv;charset=utf-8;" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "damagegate-audited-returns.csv";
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
        let data = {};
        try { data = await resp.json(); } catch (_) {}
        if (!resp.ok) {
          const msg = (data.error && data.error.message) || "CSV audit failed.";
          // Minor 7: Include 1-click upgrade CTA on CSV 429 too
          const upgrade = resp.status === 429
            ? `<div style="margin-top:10px"><form method="post" action="/api/checkout"><input type="hidden" name="plan" value="starter_49"><button type="submit" class="btn btn-primary btn-sm">Upgrade to Starter (€49/mo net) →</button></form></div>`
            : "";
          csvResult.innerHTML = `<div class="alert-error"><strong>Audit error (HTTP ${resp.status}):</strong> ${escHtml(msg)}${upgrade}</div>`;
          return;
        }
        renderCsvResult(data);
        csvResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (_) {
        csvResult.innerHTML = `<div class="alert-error">Network error while auditing CSV. Please retry.</div>`;
      } finally {
        csvSubmitBtn.disabled = false;
        csvSubmitBtn.innerHTML = origText;
      }
    });
  }

  // ROI Calculator (Minor 19: conservative leakage math synced with static SSR HTML)
  const calcForm = document.getElementById("roi-calculator-form");
  if (calcForm) {
    const updateCalc = () => {
      const orders = Math.max(100, Number(document.getElementById("calc-orders").value || 2500));
      const retRate = Math.max(1, Math.min(80, Number(document.getElementById("calc-ret-rate").value || 19.3))) / 100;
      const aov = Math.max(10, Number(document.getElementById("calc-aov").value || 85));
      const photoShare = Math.max(5, Math.min(100, Number(document.getElementById("calc-photo-share").value || 25))) / 100;
      const minsPerReview = Math.max(0.5, Number(document.getElementById("calc-mins").value || 4));
      const agentCostHr = Math.max(10, Number(document.getElementById("calc-wage").value || 28));
      const mismatchShare = Math.max(1, Math.min(50, Number(document.getElementById("calc-mismatch").value || 8))) / 100;

      const monthlyReturns = Math.round(orders * retRate);
      const monthlyPhotos = Math.round(monthlyReturns * photoShare);
      // Conservative 60% triage time reduction on pre-screened photo claims
      const hoursSavedMo = (monthlyPhotos * minsPerReview * 0.60) / 60;
      const laborSavedMo = hoursSavedMo * agentCostHr;
      // Conservative fee-avoidance shipping savings (~€6.90 on 50% of flagged mismatches)
      const shippingSavedMo = monthlyReturns * mismatchShare * 0.50 * 6.90;
      // Conservative 1% preventable SKU defect reduction from CSV audit
      const defectPreventedMo = monthlyReturns * 0.015 * aov * 0.25;
      const leakageSavedMo = shippingSavedMo + defectPreventedMo;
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
    calcForm.querySelectorAll("input").forEach((inp) => inp.addEventListener("input", updateCalc));
    calcForm.addEventListener("change", () => trackEvent("calculator_used", "/return-fraud-check-calculator"));
    updateCalc();
  }

  // Manage Subscription Usage Check
  const usageForm = document.getElementById("manage-usage-form");
  const usageOut = document.getElementById("manage-usage-result");
  if (usageForm && usageOut) {
    usageForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const tok = (document.getElementById("manage-api-token").value || "").trim();
      if (!tok) return;
      usageOut.innerHTML = '<div style="font-size:0.86rem;color:#475569">Checking subscription quota…</div>';
      try {
        const r = await fetch("/api/v1/usage", { headers: { Authorization: "Bearer " + tok } });
        const d = await r.json();
        if (!r.ok) {
          usageOut.innerHTML = `<div class="alert-error">${escHtml((d.error && d.error.message) || "Invalid token.")}</div>`;
          return;
        }
        const q = d.quota || {};
        usageOut.innerHTML = `
          <div class="result-banner emerald">
            <span class="pill pill-emerald">${escHtml(d.plan_name)} · ${escHtml(d.status)}</span>
            <h3 style="margin-top:8px">${escHtml(q.used)} / ${escHtml(q.limit)} checks used (${escHtml(q.month)})</h3>
            <p>${escHtml(q.remaining)} checks remaining this billing month.</p>
          </div>
        `;
      } catch (_) {
        usageOut.innerHTML = '<div class="alert-error">Could not check quota right now. Please retry.</div>';
      }
    });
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
