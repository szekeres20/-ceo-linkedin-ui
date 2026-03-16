#!/usr/bin/env python3
"""
CEO LinkedIn Finder
--------------------
Reads a CSV of companies (expects 'Domain' and 'Name' columns),
searches Startpage for each company's CEO LinkedIn profile, and outputs
a CSV with: Domain, Company, CEO_First_Name, CEO_Last_Name, LinkedIn_URL, Status

Usage:
    python3 find_ceo_linkedin.py input.csv output.csv
    python3 find_ceo_linkedin.py input.csv output.csv --limit 50
    python3 find_ceo_linkedin.py input.csv output.csv --delay 2.5 --workers 2

Requirements:
    pip install beautifulsoup4 pandas
    (curl must be available — it is on Mac/Linux by default)

Notes:
    - Uses Startpage.com via curl — no API keys, no CAPTCHA issues.
    - Results write to output.csv in real-time; Ctrl+C is safe.
    - Re-running the same command skips already-completed rows automatically.
    - Speed: ~1 company/2.5s per worker. --workers 2 roughly doubles throughput.
"""

import csv
import json
import os
import re
import subprocess
import sys
import time
import threading
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote_plus

try:
    from bs4 import BeautifulSoup
    import pandas as pd
except ImportError:
    print("Missing dependencies. Run:")
    print("  pip install beautifulsoup4 pandas")
    sys.exit(1)


# ── Config ─────────────────────────────────────────────────────────────────────

CURL_TIMEOUT = 12
STARTPAGE_URL = "https://www.startpage.com/do/dsearch?query={query}&cat=web"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

CEO_KEYWORDS = [
    "chief executive officer", "ceo", "co-ceo", "co-founder & ceo",
    "founder & ceo", "founder and ceo", "president & ceo", "president and ceo",
    "managing director", "executive director",
]

OUTPUT_COLUMNS = ["Domain", "Company", "CEO_First_Name", "CEO_Last_Name", "LinkedIn_URL", "Status"]

lock = threading.Lock()


# ── Startpage search ───────────────────────────────────────────────────────────

def fetch_startpage(query: str, max_retries: int = 2) -> str:
    """Fetch Startpage HTML for a query via curl. Returns HTML string."""
    url = STARTPAGE_URL.format(query=quote_plus(query))
    for attempt in range(max_retries):
        try:
            result = subprocess.run(
                [
                    "curl", "-s", "-L",
                    "--max-time", str(CURL_TIMEOUT),
                    "-H", f"User-Agent: {USER_AGENT}",
                    "-H", "Accept: text/html,application/xhtml+xml",
                    "-H", "Accept-Language: en-US,en;q=0.9",
                    url,
                ],
                capture_output=True,
                text=True,
                timeout=CURL_TIMEOUT + 5,
            )
            html = result.stdout or ""
        except Exception:
            html = ""

        if html and len(html) > 5000:
            return html

        # Too short — likely a soft block; wait and retry
        time.sleep((attempt + 1) * 5)

    return ""


# ── Name parsing ───────────────────────────────────────────────────────────────

def parse_name_from_title(title: str) -> tuple[str, str]:
    """
    Extract first/last name from a LinkedIn result title like:
      "Tim Cook - CEO at Apple | LinkedIn"
      "Jane Doe – Chief Executive Officer | LinkedIn"
    Returns (first_name, last_name).
    """
    # Strip LinkedIn suffix variants
    title = re.sub(r'\s*[\|\-–]\s*LinkedIn.*$', '', title, flags=re.IGNORECASE).strip()

    # Take the name part before the first separator
    name_part = re.split(r'\s*[-–|,·]\s*', title)[0].strip()

    # Remove anything in parentheses (e.g. "MBA", "Ph.D")
    name_part = re.sub(r'\(.*?\)', '', name_part).strip()

    # Split into tokens and keep only capitalised name-like tokens
    tokens = name_part.split()
    name_tokens = [t for t in tokens if re.match(r"^[A-Z][a-zA-Z'\-\.]{1,}$", t)]

    if len(name_tokens) >= 2:
        return name_tokens[0], name_tokens[-1]
    elif len(name_tokens) == 1:
        return name_tokens[0], ""
    return "", ""


def parse_name_from_url(url: str) -> tuple[str, str]:
    """
    Fallback: infer name from LinkedIn URL slug.
    e.g. /in/tim-cook-apple → ("Tim", "Cook")
    Only returns a result if at least 2 parts are found (real name, not a username).
    """
    match = re.search(r'linkedin\.com/in/([^/?&#]+)', url)
    if not match:
        return "", ""
    slug = match.group(1)
    # Remove trailing hash-like IDs (e.g. -1a2b3c or -628496ba)
    slug = re.sub(r'-[a-f0-9]{6,}$', '', slug)
    parts = [p.capitalize() for p in slug.split('-') if p.isalpha() and len(p) > 1]
    # Only return if we got at least first + last — single-word slugs are usernames
    if len(parts) >= 2:
        return parts[0], parts[-1]
    return "", ""


def is_ceo_title(text: str) -> bool:
    """Return True if the text looks like a CEO/executive title."""
    lower = text.lower()
    return any(kw in lower for kw in CEO_KEYWORDS)


# ── Core result extraction ─────────────────────────────────────────────────────

def extract_best_result(html: str) -> tuple[str, str]:
    """
    Parse Startpage HTML and return (title, linkedin_url) for the best CEO match.
    Each result block shows the same LinkedIn URL ~4 times with different text;
    we collect ALL occurrences per URL and pick the richest title.
    """
    soup = BeautifulSoup(html, "html.parser")

    # Collect ALL (url → list of titles) from every <a> with a linkedin.com/in/ href
    url_titles: dict[str, list[str]] = {}

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not re.search(r'linkedin\.com/in/', href, re.IGNORECASE):
            continue

        # Normalise URL — strip query strings and trailing junk
        clean_url = re.sub(r'["\'\s<>].*$', '', href)
        clean_url = re.sub(r'[?#&].*$', '', clean_url)

        # Grab text from h3 inside the link, or the link itself
        h3 = a.find("h3")
        text = h3.get_text(strip=True) if h3 else a.get_text(separator=" ", strip=True)
        text = text.strip()

        if clean_url not in url_titles:
            url_titles[clean_url] = []
        if text:
            url_titles[clean_url].append(text)

    if not url_titles:
        return "", ""

    # For each URL, pick the best title and score the candidate
    candidates: list[tuple[str, str, int]] = []  # (title, url, score)

    for url, titles in url_titles.items():
        best_title = max(titles, key=lambda t: (is_ceo_title(t), len(t)), default="")

        score = 0
        if is_ceo_title(best_title):
            score += 4
        if re.search(r'^[A-Z][a-z]+ [A-Z][a-z]+', best_title):
            score += 2   # looks like "First Last ..." at the start
        if re.search(r'[-–|]', best_title):
            score += 1   # has a separator → "Name - Role" format

        candidates.append((best_title, url, score))

    best = max(candidates, key=lambda x: x[2])
    return best[0], best[1]


# ── Main lookup ────────────────────────────────────────────────────────────────

def find_ceo(company: str, domain: str) -> dict:
    """Search Startpage for the company CEO's LinkedIn profile."""
    result = {
        "CEO_First_Name": "",
        "CEO_Last_Name": "",
        "LinkedIn_URL": "",
        "Status": "Not found",
    }

    # Primary query: company name
    query = f'"{company}" CEO site:linkedin.com/in'
    html = fetch_startpage(query)

    if not html:
        # Fallback: domain-based query
        if domain:
            query = f'{domain} CEO site:linkedin.com/in'
            html = fetch_startpage(query)

    if not html:
        result["Status"] = "Error - fetch failed"
        return result

    title, url = extract_best_result(html)

    # If nothing CEO-specific found, try without site: filter
    if not url:
        query2 = f'"{company}" CEO linkedin.com/in'
        html2 = fetch_startpage(query2)
        if html2:
            title, url = extract_best_result(html2)

    if not url:
        result["Status"] = "Not found"
        return result

    result["LinkedIn_URL"] = url

    # Extract name: title first, then URL slug as fallback
    first, last = ("", "")
    if title:
        first, last = parse_name_from_title(title)
    if not first:
        first, last = parse_name_from_url(url)

    # Reject if first "name" looks like a username (not a real capitalised name)
    if first and (
        len(first) < 2
        or not first[0].isupper()
        or not re.match(r'^[A-Za-z\-]+$', first)
    ):
        first, last = "", ""

    result["CEO_First_Name"] = first
    result["CEO_Last_Name"] = last

    if first and last:
        result["Status"] = "Found"
    elif first:
        result["Status"] = "Found (last name unclear)"
    elif url:
        result["Status"] = "Found (name parse failed)"

    return result


# ── Progress / resume ──────────────────────────────────────────────────────────

def get_cache_path(output_path: str) -> str:
    stem = Path(output_path).stem
    return f"/tmp/ceo_finder_{stem}_cache.json"


def load_cache(path: str) -> dict:
    if os.path.exists(path):
        with open(path, "r") as f:
            return json.load(f)
    return {}


def save_cache(path: str, cache: dict) -> None:
    with open(path, "w") as f:
        json.dump(cache, f, indent=2)


def get_processed_domains(output_path: str) -> set[str]:
    """Read the output CSV to find already-written rows (resume support)."""
    if not os.path.exists(output_path):
        return set()
    done = set()
    try:
        with open(output_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                domain = (row.get("Domain") or "").strip().lower()
                company = (row.get("Company") or "").strip()
                if domain:
                    done.add(domain)
                if company:
                    done.add(company)
    except Exception:
        pass
    return done


# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Find CEO LinkedIn profiles for a list of companies via Startpage."
    )
    parser.add_argument("input_csv", help="Input CSV (needs 'Name' and/or 'Domain' columns)")
    parser.add_argument("output_csv", help="Output CSV file")
    parser.add_argument("--limit", type=int, default=None, help="Max companies to process")
    parser.add_argument("--delay", type=float, default=2.5, help="Delay between requests in seconds (default: 2.5)")
    parser.add_argument("--workers", type=int, default=3, help="Parallel workers (default: 3, max: 3)")
    parser.add_argument("--name-col", default="Name", help="Column for company name (default: 'Name')")
    parser.add_argument("--domain-col", default="Domain", help="Column for domain (default: 'Domain')")
    args = parser.parse_args()

    args.workers = max(1, min(3, args.workers))

    # Load input
    try:
        df = pd.read_csv(args.input_csv)
    except Exception as e:
        print(f"❌ Could not read input: {e}")
        sys.exit(1)

    # Resume support: check which rows are already in the output file + in-progress cache
    cache_path = get_cache_path(args.output_csv)
    cache = load_cache(cache_path)
    already_in_output = get_processed_domains(args.output_csv)
    done_keys = already_in_output | set(cache.keys())

    # Build work list
    rows = []
    for _, row in df.iterrows():
        company = str(row.get(args.name_col, "")).strip() if args.name_col in df.columns else ""
        domain = str(row.get(args.domain_col, "")).strip() if args.domain_col in df.columns else ""
        if company or domain:
            rows.append((company, domain))

    if args.limit:
        rows = rows[:args.limit]

    to_do = [
        (c, d) for c, d in rows
        if d.lower() not in done_keys and c not in done_keys
    ]
    already_done_count = len(rows) - len(to_do)

    print(f"Total: {len(rows)} | Cached/done: {already_done_count} | To process: {len(to_do)}")
    if not to_do:
        print(f"\n{'─'*55}")
        print(f"Nothing to do — all rows already processed.")
        print(f"Results → {args.output_csv}")
        return

    print(f"Running with {args.workers} worker(s), {args.delay}s delay...\n")

    # Prepare output file
    write_header = not os.path.exists(args.output_csv) or os.path.getsize(args.output_csv) == 0
    out_file = open(args.output_csv, "a", newline="", encoding="utf-8")
    writer = csv.DictWriter(out_file, fieldnames=OUTPUT_COLUMNS)
    if write_header:
        writer.writeheader()
        out_file.flush()

    done_count = 0
    found_count = 0
    start_time = time.time()

    def process_one(item):
        company, domain = item
        # Stagger starts slightly to avoid simultaneous Startpage hits
        time.sleep(args.delay + (abs(hash(company + domain)) % 10) * 0.15)
        return company, domain, find_ceo(company, domain)

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(process_one, item): item for item in to_do}

            for future in as_completed(futures):
                try:
                    company, domain, result = future.result()
                except Exception as ex:
                    company, domain = futures[future]
                    result = {
                        "CEO_First_Name": "", "CEO_Last_Name": "",
                        "LinkedIn_URL": "", "Status": f"Error: {ex}"
                    }

                with lock:
                    writer.writerow({"Domain": domain, "Company": company, **result})
                    out_file.flush()

                    cache[company or domain] = result
                    done_count += 1
                    if result["Status"] == "Found":
                        found_count += 1

                    if done_count % 10 == 0:
                        save_cache(cache_path, cache)

                    elapsed = time.time() - start_time
                    rate = done_count / elapsed if elapsed > 0 else 0
                    remaining = (len(to_do) - done_count) / rate if rate > 0 else 0
                    icon = "✅" if result["Status"] == "Found" else ("⚠️ " if "unclear" in result["Status"] or "parse" in result["Status"] else "❌")
                    name_str = f"{result['CEO_First_Name']} {result['CEO_Last_Name']}".strip() or "—"
                    print(
                        f"[{done_count}/{len(to_do)}] {company or domain} → "
                        f"{icon} {name_str} | "
                        f"{result['LinkedIn_URL'][:50] if result['LinkedIn_URL'] else 'no URL'}"
                        f"  ({rate:.1f}/s, ~{remaining:.0f}s left)"
                    )

    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted! Progress saved — re-run the same command to resume.")

    save_cache(cache_path, cache)
    out_file.close()

    print(f"\n{'─'*55}")
    print(f"Done. {done_count} processed ({already_done_count} skipped), {found_count} CEOs found.")
    print(f"Results → {args.output_csv}")

    if done_count == len(to_do) and os.path.exists(cache_path):
        os.remove(cache_path)
        print("Cache cleaned up.")


if __name__ == "__main__":
    main()
