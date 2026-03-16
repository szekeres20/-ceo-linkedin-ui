import io
import time
from dataclasses import dataclass
from typing import Optional

import pandas as pd
import streamlit as st

# Reuse your existing logic (safe to import; it only runs main() when executed)
from find_ceo_linkedin import find_ceo


@dataclass
class RunConfig:
    name_col: str
    domain_col: str
    limit: Optional[int]
    delay_s: float


def _normalize_df(df: pd.DataFrame) -> pd.DataFrame:
    # Keep original columns; just ensure string-ish columns are not NaN.
    return df.copy()


def _run_enrichment(df: pd.DataFrame, cfg: RunConfig) -> pd.DataFrame:
    out_rows: list[dict] = []

    total = len(df) if cfg.limit is None else min(len(df), cfg.limit)
    progress = st.progress(0)
    status = st.empty()
    table = st.empty()

    last_request_at = 0.0

    for i in range(total):
        row = df.iloc[i]
        company = ""
        domain = ""
        if cfg.name_col in df.columns:
            company = str(row.get(cfg.name_col, "")).strip()
            if company.lower() == "nan":
                company = ""
        if cfg.domain_col in df.columns:
            domain = str(row.get(cfg.domain_col, "")).strip()
            if domain.lower() == "nan":
                domain = ""

        label = company or domain or f"row {i+1}"
        status.write(f"Processing {i+1}/{total}: {label}")

        # Basic pacing to reduce soft-blocking
        now = time.time()
        since = now - last_request_at
        if i > 0 and since < cfg.delay_s:
            time.sleep(cfg.delay_s - since)

        result = find_ceo(company=company, domain=domain)
        last_request_at = time.time()

        out_rows.append(
            {
                "Domain": domain,
                "Company": company,
                "CEO_First_Name": result.get("CEO_First_Name", ""),
                "CEO_Last_Name": result.get("CEO_Last_Name", ""),
                "LinkedIn_URL": result.get("LinkedIn_URL", ""),
                "Status": result.get("Status", ""),
            }
        )

        out_df = pd.DataFrame(out_rows)
        table.dataframe(out_df, use_container_width=True, hide_index=True)
        progress.progress(int(((i + 1) / total) * 100))

    status.write("Done.")
    return pd.DataFrame(out_rows)


def main() -> None:
    st.set_page_config(page_title="CEO LinkedIn Finder", layout="wide")
    st.title("CEO LinkedIn Finder (no terminal)")

    st.markdown(
        "Upload a CSV, click **Run**, then download the enriched results as CSV. "
        "This uses Startpage search (no API keys)."
    )

    uploaded = st.file_uploader("Input CSV", type=["csv"])
    if not uploaded:
        st.stop()

    try:
        df = pd.read_csv(uploaded)
    except Exception as e:
        st.error(f"Could not read CSV: {e}")
        st.stop()

    df = _normalize_df(df)

    st.subheader("Settings")
    col1, col2, col3 = st.columns(3)

    with col1:
        name_col = st.text_input("Company name column", value="Name")
        domain_col = st.text_input("Domain column", value="Domain")

    with col2:
        limit = st.number_input(
            "Max rows to process (0 = all)",
            min_value=0,
            value=0,
            step=50,
        )
        limit_val: Optional[int] = int(limit) if int(limit) > 0 else None

    with col3:
        delay_s = st.number_input("Delay between requests (seconds)", min_value=0.0, value=2.5, step=0.5)

    st.subheader("Preview")
    st.dataframe(df.head(20), use_container_width=True, hide_index=True)

    can_run = (name_col in df.columns) or (domain_col in df.columns)
    if not can_run:
        st.warning(
            f"Your CSV must contain at least one of these columns: `{name_col}` or `{domain_col}` "
            "(or change the column names above)."
        )
        st.stop()

    if st.button("Run", type="primary"):
        cfg = RunConfig(
            name_col=name_col,
            domain_col=domain_col,
            limit=limit_val,
            delay_s=float(delay_s),
        )

        results_df = _run_enrichment(df, cfg)

        csv_bytes = results_df.to_csv(index=False).encode("utf-8")
        st.download_button(
            "Download results CSV",
            data=csv_bytes,
            file_name="ceo_linkedin_results.csv",
            mime="text/csv",
        )


if __name__ == "__main__":
    main()

