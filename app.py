"""
Streamlit UI for the Invoice Processing Agent.

Run: streamlit run app.py
"""

import os
import time
from pathlib import Path
import streamlit as st
from pipeline import run_pipeline
from models import PipelineResult

# API key: Streamlit Cloud secrets take priority, then env var, then sidebar input
_PRELOADED_KEY = st.secrets.get("ANTHROPIC_API_KEY", "") if hasattr(st, "secrets") else ""
_PRELOADED_KEY = _PRELOADED_KEY or os.getenv("ANTHROPIC_API_KEY", "")

# ── Page config ────────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Invoice Agent",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

INVOICE_DIR = Path(__file__).parent / "data" / "invoices"

# Streamlit Cloud mounts source as read-only — fall back to /tmp which is always writable.
# Locally the app directory is writable, so the DB stays next to the code.
import tempfile as _tempfile
_app_dir = Path(__file__).parent
_db_path = (
    _app_dir / "inventory.db"
    if os.access(str(_app_dir), os.W_OK)
    else Path(_tempfile.gettempdir()) / "inventory.db"
)

if not _db_path.exists():
    from setup_db import setup
    setup(str(_db_path))

# ── Sidebar ────────────────────────────────────────────────────────────────────

with st.sidebar:
    st.title("🧾 Invoice Agent")
    st.caption("Multi-agent pipeline powered by Claude")
    st.divider()

    if _PRELOADED_KEY:
        api_key = _PRELOADED_KEY
        st.success("API key loaded", icon="🔑")
    else:
        api_key = st.text_input(
            "Anthropic API Key",
            type="password",
            help="Your Anthropic API key. Never stored.",
        )
    st.divider()
    st.markdown("""
    **Pipeline stages**
    1. 🔍 **Ingestion** — Claude extracts data from any format
    2. ✅ **Validation** — checks inventory (SQLite)
    3. 🤔 **Approval** — 3-round reflection loop
    4. 💳 **Payment** — mock banking API
    """)
    st.divider()
    if _db_path.exists():
        st.success("Inventory DB ready")
    else:
        st.warning("Inventory DB not found. Run `python setup_db.py` first.")


# ── Helper: status badge ───────────────────────────────────────────────────────

def badge(text: str, color: str) -> str:
    colors = {
        "green":  ("#d1fae5", "#065f46"),
        "red":    ("#fee2e2", "#991b1b"),
        "yellow": ("#fef3c7", "#92400e"),
        "blue":   ("#dbeafe", "#1e40af"),
        "gray":   ("#f3f4f6", "#374151"),
    }
    bg, fg = colors.get(color, colors["gray"])
    return (
        f'<span style="background:{bg};color:{fg};padding:2px 10px;'
        f'border-radius:12px;font-weight:600;font-size:0.85em">{text}</span>'
    )


def overall_badge(status: str) -> str:
    mapping = {
        "paid":     ("APPROVED & PAID",  "green"),
        "rejected": ("REJECTED",         "red"),
        "error":    ("ERROR",            "red"),
    }
    text, color = mapping.get(status, (status.upper(), "gray"))
    return badge(text, color)


# ── Pipeline result renderer ───────────────────────────────────────────────────

def render_result(result: PipelineResult):
    if result.error:
        st.error(f"Pipeline error: {result.error}")
        return

    # ── Summary row ─────────────────────────────────────────────────────────
    inv   = result.invoice
    val   = result.validation
    appr  = result.approval
    pay   = result.payment

    # Status banner
    st.markdown(
        f"### {overall_badge(result.overall_status)}",
        unsafe_allow_html=True,
    )

    if inv:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Invoice",  inv.invoice_number)
        c2.metric("Total",    f"${inv.total:,.2f} {inv.currency}")
        c3.metric("Vendor",   inv.vendor or "(missing)")
        c4.metric("Items",    len(inv.line_items))

    st.divider()

    # ── Stage 1: Ingestion ───────────────────────────────────────────────────
    with st.expander("🔍 Stage 1 — Ingestion", expanded=True):
        if inv is None:
            st.error("Extraction failed.")
            return

        col_raw, col_extracted = st.columns(2)

        with col_raw:
            st.subheader("Raw file content")
            st.text(inv.raw_content or "(empty)")

        with col_extracted:
            st.subheader("Extracted data")

            items_data = [
                {
                    "Item": li.item,
                    "Qty": li.quantity,
                    "Unit Price": f"${li.unit_price:,.2f}",
                    "Note": li.note or "",
                }
                for li in inv.line_items
            ]
            st.dataframe(items_data, use_container_width=True, hide_index=True)

            if inv.fraud_signals:
                st.markdown("**Fraud signals detected:**")
                for s in inv.fraud_signals:
                    st.markdown(f"- 🚨 {s}")

            if inv.data_quality_issues:
                st.markdown("**Data quality issues:**")
                for i in inv.data_quality_issues:
                    st.markdown(f"- ⚠️ {i}")

            if not inv.fraud_signals and not inv.data_quality_issues:
                st.success("No issues detected during extraction.")

    # ── Stage 2: Validation ──────────────────────────────────────────────────
    with st.expander(
        f"{'✅' if val and val.passed else '⚠️'} Stage 2 — Validation",
        expanded=True,
    ):
        if val is None:
            st.warning("Validation did not run.")
        else:
            if val.passed:
                st.success("All validation checks passed.")
            else:
                st.error(f"{len(val.flags)} issue(s) found:")
                for f in val.flags:
                    st.markdown(f"- {f}")

            if val.item_checks:
                st.subheader("Inventory check")
                checks_data = []
                for ic in val.item_checks:
                    status_icon = {
                        "ok":         "✅",
                        "exceeded":   "❌",
                        "unknown":    "❓",
                        "zero_stock": "🚫",
                        "negative":   "⚠️",
                    }.get(ic.status, "")
                    checks_data.append({
                        "Item":      ic.item,
                        "Requested": ic.requested,
                        "In Stock":  ic.in_stock if ic.in_stock is not None else "N/A",
                        "Status":    f"{status_icon} {ic.status}",
                    })
                st.dataframe(checks_data, use_container_width=True, hide_index=True)

    # ── Stage 3: Approval ────────────────────────────────────────────────────
    with st.expander(
        f"{'✅' if appr and appr.approved else '❌'} Stage 3 — Approval (3-Round Reflection)",
        expanded=True,
    ):
        if appr is None:
            st.warning("Approval did not run.")
        else:
            decision_color = "green" if appr.approved else "red"
            decision_text  = "APPROVED" if appr.approved else "REJECTED"
            st.markdown(
                f"**Decision:** {badge(decision_text, decision_color)} &nbsp; "
                f"Confidence: {badge(appr.confidence, 'blue')}",
                unsafe_allow_html=True,
            )
            if appr.requires_vp_review:
                st.warning("Escalated to VP review.")

            st.markdown(f"**Final reasoning:** {appr.final_reasoning}")

            with st.expander("Round 1 — Initial assessment"):
                st.markdown(appr.initial_assessment)

            with st.expander("Round 2 — Devil's advocate critique"):
                st.markdown(appr.critique)

    # ── Stage 4: Payment ─────────────────────────────────────────────────────
    with st.expander(
        f"{'💳' if pay else '⏭️'} Stage 4 — Payment",
        expanded=True,
    ):
        if pay is None:
            if result.overall_status == "rejected":
                st.error("Invoice was rejected — no payment processed.")
            else:
                st.info("Payment stage not reached.")
        else:
            st.success(
                f"Payment of **${pay.amount:,.2f} {pay.currency}** "
                f"sent to **{pay.vendor}** at {pay.timestamp}"
            )


# ── Tabs ───────────────────────────────────────────────────────────────────────

tab_single, tab_batch = st.tabs(["Single Invoice", "Batch Processing"])


# ══════════════════════════════════════════════════════════════════════════════
# SINGLE INVOICE TAB
# ══════════════════════════════════════════════════════════════════════════════

with tab_single:
    col_left, col_right = st.columns([1, 2])

    with col_left:
        st.subheader("Select Invoice")

        source = st.radio("Input source", ["Test invoices", "Upload file"], horizontal=True)

        selected_path = None

        if source == "Test invoices":
            if INVOICE_DIR.exists():
                invoice_files = sorted(INVOICE_DIR.glob("*"))
                invoice_files = [f for f in invoice_files if f.suffix.lower() in
                                 (".txt", ".json", ".csv", ".xml", ".pdf")]
                if invoice_files:
                    labels = {f.name: str(f) for f in invoice_files}
                    chosen = st.selectbox(
                        "Invoice file",
                        options=list(labels.keys()),
                        index=0,
                    )
                    selected_path = labels[chosen]
                else:
                    st.warning(
                        "No invoices found in data/invoices/. "
                        "Download them from the case repo and place them there."
                    )
            else:
                st.warning("data/invoices/ folder not found.")
        else:
            uploaded = st.file_uploader(
                "Upload invoice",
                type=["txt", "json", "csv", "xml", "pdf"],
            )
            if uploaded:
                # Save to a separate uploads folder so uploaded files don't
                # appear in the test invoice dropdown or pollute data/invoices/.
                upload_dir = Path(__file__).parent / "data" / "uploads"
                upload_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = upload_dir / uploaded.name
                tmp_path.write_bytes(uploaded.read())
                selected_path = str(tmp_path)
                st.success(f"Saved: {uploaded.name}")

        st.divider()

        run_btn = st.button(
            "Run Pipeline",
            type="primary",
            disabled=(not api_key or not selected_path),
            use_container_width=True,
        )
        if not api_key:
            st.caption("Add your API key in the sidebar to enable.")

    with col_right:
        st.subheader("Pipeline Output")

        if run_btn and selected_path and api_key:
            # Streaming state — populated by on_stage("approval") before tokens arrive
            _ss = {"r1_slot": None, "r2_slot": None, "r1_text": "", "r2_text": ""}

            with st.status("Running pipeline...", expanded=True) as status_box:
                def on_stage(stage):
                    labels = {
                        "ingestion":  "Extracting invoice data with Claude...",
                        "validation": "Checking inventory database...",
                        "approval":   "Running 3-round approval deliberation...",
                        "payment":    "Processing payment...",
                    }
                    st.write(labels.get(stage, stage))
                    if stage == "approval":
                        st.caption("Watch the AI deliberate in real time:")
                        st.markdown("**Round 1** — Initial assessment")
                        _ss["r1_slot"] = st.empty()
                        st.markdown("**Round 2** — Devil's advocate")
                        _ss["r2_slot"] = st.empty()

                def on_r1_token(tok):
                    _ss["r1_text"] += tok
                    _ss["r1_slot"].markdown(_ss["r1_text"] + " ▌")

                def on_r2_token(tok):
                    _ss["r2_text"] += tok
                    _ss["r2_slot"].markdown(_ss["r2_text"] + " ▌")

                result = run_pipeline(
                    selected_path, api_key,
                    on_stage=on_stage,
                    on_approval_token={"round1": on_r1_token, "round2": on_r2_token},
                )

                # Remove typing cursor from final streamed text
                if _ss["r1_slot"] and _ss["r1_text"]:
                    _ss["r1_slot"].markdown(_ss["r1_text"])
                if _ss["r2_slot"] and _ss["r2_text"]:
                    _ss["r2_slot"].markdown(_ss["r2_text"])

                status_box.update(label="Pipeline complete", state="complete")

            render_result(result)

        elif not run_btn:
            st.info("Select an invoice and click **Run Pipeline** to begin.")


# ══════════════════════════════════════════════════════════════════════════════
# BATCH TAB
# ══════════════════════════════════════════════════════════════════════════════

with tab_batch:
    st.subheader("Process All Test Invoices")

    if not INVOICE_DIR.exists() or not list(INVOICE_DIR.glob("*")):
        st.warning(
            "No invoices found in data/invoices/. "
            "Clone the case repo and copy the data folder here."
        )
    elif not api_key:
        st.info("Add your Anthropic API key in the sidebar to run batch processing.")
    else:
        invoice_files = sorted([
            f for f in INVOICE_DIR.glob("*")
            if f.suffix.lower() in (".txt", ".json", ".csv", ".xml", ".pdf")
        ])
        st.write(f"Found **{len(invoice_files)}** invoice files.")

        if st.button("Run All Invoices", type="primary"):
            results = []
            progress = st.progress(0, text="Starting...")
            result_placeholder = st.empty()

            for i, f in enumerate(invoice_files):
                progress.progress(
                    (i + 1) / len(invoice_files),
                    text=f"Processing {f.name} ({i+1}/{len(invoice_files)})..."
                )
                r = run_pipeline(str(f), api_key)
                results.append(r)

            progress.empty()
            st.success(f"Processed {len(results)} invoices.")

            # Summary table
            rows = []
            for r in results:
                inv  = r.invoice
                val  = r.validation
                appr = r.approval

                status_icon = {
                    "paid":     "✅",
                    "rejected": "❌",
                    "error":    "💥",
                }.get(r.overall_status, "?")

                rows.append({
                    "File":        Path(r.source_file).name,
                    "Invoice #":   inv.invoice_number if inv else "—",
                    "Vendor":      (inv.vendor[:25] if inv and inv.vendor else "—"),
                    "Total":       f"${inv.total:,.2f}" if inv else "—",
                    "Currency":    inv.currency if inv else "—",
                    "Validation":  "✅" if (val and val.passed) else ("⚠️" if val else "—"),
                    "Flags":       len(val.flags) if val else "—",
                    "Approval":    ("✅ Approved" if (appr and appr.approved) else ("❌ Rejected" if appr else "—")),
                    "Status":      f"{status_icon} {r.overall_status}",
                })

            st.dataframe(rows, use_container_width=True, hide_index=True)

            # Quick stats
            total     = len(results)
            paid      = sum(1 for r in results if r.overall_status == "paid")
            rejected  = sum(1 for r in results if r.overall_status == "rejected")
            errors    = sum(1 for r in results if r.overall_status == "error")

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Total",    total)
            c2.metric("Approved", paid,     delta=f"{paid/total:.0%}" if total else "—")
            c3.metric("Rejected", rejected, delta=f"-{rejected/total:.0%}" if total else "—", delta_color="inverse")
            c4.metric("Errors",   errors)
