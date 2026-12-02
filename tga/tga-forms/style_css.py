"""Design tokens + CSS for the TGA form (Linear-inspired)."""

CSS = """
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
<style>
:root {
    --tga-accent: #5e6ad2;
    --tga-accent-hover: #7170ff;
    --tga-green: #10b981;
    --tga-radius: 12px;
}
html, body { font-family: 'Inter', system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; }
body { margin: 0; }
body.body--dark { background: #0d0e12 !important; }
body.body--light { background: #f4f5f7 !important; }

/* ── Header ── */
.tga-header {
    background: rgba(20, 21, 26, 0.9) !important;
    backdrop-filter: blur(10px);
    border-bottom: 1px solid rgba(255,255,255,0.07);
    color: #f2f3f5;
}
body.body--light .tga-header {
    background: rgba(255,255,255,0.92) !important;
    border-bottom: 1px solid #e5e7ec;
    color: #17181c;
}
.tga-brand { font-weight: 600; font-size: 1.02rem; letter-spacing: -0.01em; }
.tga-user { font-size: 0.9rem; color: #c6cad3; }
body.body--light .tga-user { color: #4b5563; }
.tga-darkbtn { color: #c6cad3; }
.tga-header-btn { color: #c6cad3; }
body.body--light .tga-header-btn { color: #3d4048; }
/* Die aktuelle Seite: Akzentfarbe statt Weiss, sonst unsichtbar auf
   dem hellen Kopf. */
.tga-header-btn-active {
    color: #9aa1ff !important;
    font-weight: 600;
    box-shadow: inset 0 -2px 0 currentColor;
}
body.body--light .tga-header-btn-active { color: #4f46e5 !important; }

/* ── Login gate ── */
.tga-login-wrap { min-height: 75vh; justify-content: center; }
.tga-login-card {
    background: rgba(255,255,255,0.03);
    border: 1px solid rgba(255,255,255,0.09);
    border-radius: 16px;
    padding: 3.2rem 3.5rem;
    display: flex; flex-direction: column; align-items: center; gap: 0.7rem;
    max-width: 480px; text-align: center;
    box-shadow: 0 0 0 1px rgba(0,0,0,0.25), 0 24px 60px rgba(0,0,0,0.4);
}
body.body--light .tga-login-card {
    background: #ffffff;
    border: 1px solid #e5e7ec;
    box-shadow: 0 8px 30px rgba(15, 23, 42, 0.08);
}
.tga-login-title { font-size: 1.35rem; font-weight: 600; letter-spacing: -0.02em; color: #f2f3f5; }
body.body--light .tga-login-title { color: #17181c; }
.tga-login-sub { color: #8a8f98; font-size: 0.95rem; line-height: 1.55; }
body.body--light .tga-login-sub { color: #6b7280; }

/* ── Page ── */
.tga-page { max-width: 860px; margin: 0 auto; padding: 2rem 1.25rem 4rem; gap: 1.1rem; }
.tga-hero { width: 100%; padding: 0.4rem 0 0.6rem; }
.tga-hero-title { font-size: 1.7rem; font-weight: 600; letter-spacing: -0.03em; color: #f2f3f5; }
body.body--light .tga-hero-title { color: #17181c; }
.tga-hero-sub { color: #8a8f98; font-size: 0.98rem; line-height: 1.5; }
body.body--light .tga-hero-sub { color: #6b7280; }

/* ── Panels ── */
.tga-panel {
    width: 100%;
    box-sizing: border-box;
    background: rgba(255,255,255,0.025);
    border: 1px solid rgba(255,255,255,0.08);
    border-radius: var(--tga-radius);
    padding: 1.15rem 1.3rem;
    display: flex; flex-direction: column; gap: 0.55rem;
}
body.body--light .tga-panel {
    background: #ffffff;
    border: 1px solid #e5e7ec;
    box-shadow: 0 1px 2px rgba(15,23,42,0.03);
}
.tga-section-icon { font-size: 1.45rem; margin-top: 0.1rem; }
.tga-section-title { font-weight: 600; font-size: 1.02rem; letter-spacing: -0.01em; color: #f2f3f5; }
body.body--light .tga-section-title { color: #17181c; }
.tga-section-sub { font-size: 0.83rem; color: #8a8f98; }
body.body--light .tga-section-sub { color: #6b7280; }
.tga-label { font-size: 0.8rem; font-weight: 500; color: #a5abb6; }
body.body--light .tga-label { color: #4b5563; }

/* ── Segments ── */
.tga-seg {
    width: 100%;
    box-sizing: border-box;
    border: 1px solid rgba(255,255,255,0.07);
    background: rgba(255,255,255,0.02);
    border-radius: 10px;
    padding: 0.8rem 0.95rem;
    display: flex; flex-direction: column; gap: 0.55rem;
}
body.body--light .tga-seg {
    border-color: #e8eaef;
    background: #fafbfc;
}
.tga-seg-icon { color: var(--tga-accent-hover); font-size: 1.1rem; }
.tga-seg-title { font-weight: 600; font-size: 0.9rem; color: #e8eaef; }
body.body--light .tga-seg-title { color: #1f2430; }
.tga-addseg { color: var(--tga-accent-hover); }

/* ── CTA ── */
.tga-cta { background: var(--tga-accent) !important; color: #fff !important; border-radius: 8px; }
.tga-cta:hover { background: var(--tga-accent-hover) !important; }

/* ── Success ── */
.tga-success {
    display: flex; flex-direction: column; align-items: center; gap: 0.4rem;
    border: 1px solid rgba(16, 185, 129, 0.35);
    background: rgba(16, 185, 129, 0.08);
    border-radius: 12px;
    padding: 1.6rem 2rem;
    text-align: center;
    color: #d1d5db;
}
body.body--light .tga-success { color: #374151; }
.tga-success-title { font-size: 1.15rem; font-weight: 600; color: #f2f3f5; }
/* Wohin schon exportiert wurde - bleibt auf der Karte stehen. */
.tga-export-list {
    margin-top: 0.6rem;
    padding: 0.5rem 0.75rem;
    border-left: 2px solid #16a34a;
    background: rgba(22, 163, 74, 0.07);
    border-radius: 0 6px 6px 0;
}
body.body--light .tga-success-title { color: #111827; }
.tga-mono { font-family: ui-monospace, 'JetBrains Mono', Menlo, monospace; font-size: 0.78rem; color: #b6bcc6; }
body.body--light .tga-mono { color: #475569; }

/* Short sample id in the confirmation: the code the requester has to write on
   the crucible, so it has to stand out enough to copy by hand. */
.tga-sampleid {
    display: flex; flex-direction: column; align-items: center; gap: 0.1rem;
    margin: 0.4rem 0 0.15rem; padding: 0.5rem 1.2rem;
    border: 1px dashed rgba(129, 140, 248, 0.55);
    border-radius: 0.6rem;
    background: rgba(99, 102, 241, 0.10);
}
.tga-sampleid-hint { font-size: 0.76rem; color: #8a8f98; }
body.body--light .tga-sampleid-hint { color: #6b7280; }
.tga-sampleid-code {
    font-family: ui-monospace, 'JetBrains Mono', Menlo, monospace;
    font-size: 1.55rem; font-weight: 600; letter-spacing: 0.14em;
    line-height: 1.25; color: #c7d2fe;
}
body.body--light .tga-sampleid-code { color: #4338ca; }

/* Expired session: nothing was created, so it must read as a fixable state
   (sign in again, submit once more) rather than as a failed submission. */
.tga-expired {
    display: flex; flex-direction: column; align-items: center; gap: 0.45rem;
    padding: 1rem 1.2rem; margin-top: 0.4rem;
    border: 1px solid rgba(245, 158, 11, 0.4);
    border-radius: 0.7rem;
    background: rgba(245, 158, 11, 0.09);
}
.tga-expired .tga-success-title { color: #fcd34d; }
body.body--light .tga-expired .tga-success-title { color: #92400e; }

/* ── Sample rules: the lab's requirements, shown in the form ── */
.tga-rules {
    width: 100%; margin-top: 0.5rem; padding: 0.75rem 1rem;
    border: 1px solid rgba(148, 163, 184, 0.28);
    border-radius: 0.6rem;
    background: rgba(148, 163, 184, 0.06);
}
.tga-rules-title {
    font-size: 0.82rem; font-weight: 600; letter-spacing: 0.02em;
    text-transform: uppercase; color: #cbd5e1; margin-bottom: 0.35rem;
}
body.body--light .tga-rules-title { color: #475569; }
.tga-rules-row { width: 100%; align-items: flex-start; gap: 0.5rem; }
.tga-rules-what {
    flex: 0 0 7.5rem; font-size: 0.78rem; color: #94a3b8;
}
body.body--light .tga-rules-what { color: #64748b; }
.tga-rules-text { flex: 1; font-size: 0.78rem; color: #cbd5e1; line-height: 1.35; }
body.body--light .tga-rules-text { color: #334155; }
.tga-rules-foot {
    margin-top: 0.5rem; padding-top: 0.5rem; font-size: 0.78rem;
    color: #a5b4fc;
    border-top: 1px solid rgba(148, 163, 184, 0.2);
}
body.body--light .tga-rules-foot { color: #4338ca; }
/* a rule the current input violates */
.tga-rules-warn { color: #fca5a5 !important; }
body.body--light .tga-rules-warn { color: #b91c1c !important; }
/* small live hint under a field (mass limit, estimated run time) */
.tga-hint { font-size: 0.72rem; line-height: 1.3; color: #8a8f98; }
body.body--light .tga-hint { color: #6b7280; }

/* ── Instruction photos (DIT-285) ── */
.tga-instruction-block {
    width: 100%; margin-top: 0.5rem; padding-top: 0.55rem;
    border-top: 1px solid rgba(148, 163, 184, 0.2);
}
.tga-instruction-title {
    font-size: 0.84rem; font-weight: 600; color: #cbd5e1;
}
body.body--light .tga-instruction-title { color: #334155; }
.tga-instruction-photos {
    flex-direction: row; flex-wrap: wrap; align-items: flex-start; gap: 0.75rem;
    width: 100%;
}
.tga-instruction-card {
    display: flex; flex-direction: column; gap: 0.4rem;
    width: 11.5rem; padding: 0.5rem;
    border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 9px;
    background: rgba(148, 163, 184, 0.05);
}
body.body--light .tga-instruction-card {
    border-color: #e2e8f0; background: #fafbfc;
}
.tga-instruction-thumb {
    width: 100%; height: 7rem; object-fit: cover; display: block;
    border-radius: 6px; background: rgba(148, 163, 184, 0.12);
}
.tga-instruction-card .q-img { width: 100%; height: 7rem; border-radius: 6px; }
.tga-instruction-meta { width: 100%; gap: 0.2rem; }
.tga-instruction-caption {
    font-size: 0.76rem; line-height: 1.35; color: #cbd5e1;
}
body.body--light .tga-instruction-caption { color: #334155; }
.tga-instruction-upload {
    width: 100%; margin-top: 0.5rem; padding-top: 0.5rem;
    border-top: 1px dashed rgba(148, 163, 184, 0.25);
}
/* A photo that cannot be loaded keeps its card and alt text instead of
   breaking the layout or the rest of the form. */
.tga-photo-broken { opacity: 0.35; }

/* ── Validation feedback ──
   A message under its own field plus one summary for the page. Both carry a
   non-colour cue (icon + wording) because colour alone is not perceivable to
   everyone. */
.tga-field-error {
    font-size: 0.76rem; line-height: 1.35; color: #fca5a5;
    margin-top: -0.15rem;
}
body.body--light .tga-field-error { color: #b91c1c; }
.tga-field-error:empty { display: none; }
.tga-errors {
    display: flex; align-items: flex-start; gap: 0.6rem; width: 100%;
    box-sizing: border-box; margin-top: 0.35rem; padding: 0.75rem 0.9rem;
    border: 1px solid rgba(239, 68, 68, 0.45); border-radius: 0.6rem;
    background: rgba(239, 68, 68, 0.09);
}
body.body--light .tga-errors {
    border-color: rgba(185, 28, 28, 0.4); background: rgba(254, 226, 226, 0.7);
}
.tga-errors-icon { color: #f87171; font-size: 1.15rem; margin-top: 0.1rem; }
body.body--light .tga-errors-icon { color: #b91c1c; }
.tga-errors-title {
    font-size: 0.85rem; font-weight: 600; color: #fecaca;
}
body.body--light .tga-errors-title { color: #7f1d1d; }
.tga-errors-item {
    font-size: 0.82rem; line-height: 1.45; color: #fca5a5;
}
body.body--light .tga-errors-item { color: #991b1b; }
/* consultation gate: filled only when the request needs one */
.tga-consult {
    display: flex; flex-direction: column; align-items: flex-start; gap: 0.3rem;
    width: 100%; margin-top: 0.6rem; padding: 0.9rem 1rem;
    border: 1px solid rgba(245, 158, 11, 0.4);
    border-radius: 0.7rem;
    background: rgba(245, 158, 11, 0.08);
}
/* Where the sample goes: sits with the sample code in the confirmation, the
   one moment the requester needs both. Address keeps its line breaks. */
.tga-dropoff-box {
    display: flex; flex-direction: column; gap: 0.35rem; align-items: center;
    margin-top: 0.9rem; padding: 0.85rem 1.1rem;
    border: 1px solid rgba(165, 180, 252, 0.35); border-radius: 10px;
    background: rgba(99, 102, 241, 0.07); max-width: 46rem;
}
.tga-dropoff-lead { font-size: 0.82rem; font-weight: 600; color: #a5b4fc; text-align: center; }
body.body--light .tga-dropoff-lead { color: #4338ca; }
.tga-dropoff-addr {
    font-size: 0.85rem; line-height: 1.5; white-space: pre-line;
    text-align: center; color: #cbd5e1;
}
body.body--light .tga-dropoff-addr { color: #334155; }
.tga-consult-link { font-size: 0.82rem; font-weight: 600; color: #a5b4fc !important; }
body.body--light .tga-consult-link { color: #4338ca !important; }

/* ── Quasar input harmonization ── */
body.body--dark .q-field--outlined .q-field__control { background: rgba(255,255,255,0.02); }
body.body--light .q-field__control { background: #fff; }

/* NiceGUI injects its own styles into .q-page; ensure no double scrollbars */
.q-page { padding: 0 !important; }
</style>
"""
