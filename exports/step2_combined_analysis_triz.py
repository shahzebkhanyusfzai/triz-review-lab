#!/usr/bin/env python3
"""
step2_combined_analysis_triz.py

Single entrypoint for Step 2 of the TRIZ review pipeline:

1) Local analysis with Ollama (Llama 3.1 8B):
   - Load raw reviews from reviews.csv
   - Discover taxonomies (topics, problems, contradiction categories)
   - Classify each review + extract contradictions
   - Export reviews_with_analysis.csv + basic stats CSVs

2) OpenAI TRIZ pipeline (GPT-5.1):
   - Read contradictions from the analysed dataframe
   - Cluster contradiction sentences into themes
   - Map each theme to TRIZ (technical vs physical, parameters, principles)
   - Generate concept ideas + image prompts for each theme
   - Export JSON + CSV summaries for UI

Inputs:
    reviews.csv          (from Step 1 scraping UI)

Intermediate / outputs:
    reviews_with_analysis.csv
    categories.json

    topic_counts.csv
    problem_category_counts.csv
    contradiction_category_counts.csv
    (optionally) contradiction_theme_counts.csv  [local themes, if enabled]

    contradiction_themes_openai.json
    contradiction_theme_counts_openai.csv
    triz_mapping_openai.json
    triz_mapping_summary_openai.csv
    theme_ideas_and_prompts_openai.json
"""

import os
import json
import pandas as pd
import sys

# ---- Local / Ollama utils ----
# ---- Local / Ollama utils ----
from .analyse_reviews_ollama_utils import (
    discover_taxonomies,
    classify_reviews,
    print_stats,
    export_stats_for_ui,
    # the following are optional; we can use them if you want local themes/ideas too
    discover_contradiction_themes,
    generate_theme_ideas,
)

# ---- OpenAI TRIZ utils ----
from .step2_openai_triz_utils import (
    load_contradiction_sentences,
    discover_themes,
    export_theme_counts_csv,
    map_themes_to_triz,
    export_triz_csv,
    generate_ideas_for_themes,
)

# ========= FILE PATHS / CONFIG =========

# Inputs
REVIEWS_CSV = "reviews.csv"

# Local (Ollama) outputs
OUTPUT_CSV = "reviews_with_analysis.csv"
CATEGORIES_JSON = "categories.json"
LOCAL_THEMES_JSON = "contradiction_themes.json"
LOCAL_THEME_IDEAS_JSON = "theme_ideas_and_prompts.json"

# OpenAI TRIZ outputs
OPENAI_THEMES_JSON = "contradiction_themes_openai.json"
OPENAI_THEME_COUNTS_CSV = "contradiction_theme_counts_openai.csv"

TRIZ_MAPPING_JSON = "triz_mapping_openai.json"
TRIZ_MAPPING_CSV = "triz_mapping_summary_openai.csv"

OPENAI_THEME_IDEAS_JSON = "theme_ideas_and_prompts_openai.json"

MAX_REVIEWS = 500

# If True and reviews_with_analysis.csv exists, skip re-running Ollama classification
USE_EXISTING_ANALYSIS = False

# If True, also compute local (Ollama) contradiction themes + idea prompts
RUN_LOCAL_THEMES_AND_IDEAS = False  # usually you rely on the OpenAI themes instead

# OpenAI model + options
OPENAI_MODEL = "gpt-5.1"
MAX_EXAMPLES_PER_THEME = 10


# ========= PART 1: LOCAL ANALYSIS (OLLAMA) =========

def run_local_ollama_analysis() -> tuple[pd.DataFrame, dict]:
    """
    Returns:
        df_out: analysed reviews dataframe (with topic_category, problem_categories, contradictions, etc.)
        local_themes: dict with "themes" (may be empty if local theming is disabled)
    """
    # --- load or compute analysis ---
    if USE_EXISTING_ANALYSIS and os.path.exists(OUTPUT_CSV):
        print(f"[*] DEV MODE: loading existing analysed file {OUTPUT_CSV} ...")
        df_out = pd.read_csv(OUTPUT_CSV)
        print(f"[*] Loaded {len(df_out)} analysed reviews from {OUTPUT_CSV}.")

        # taxonomies are not strictly needed for TRIZ step, but we try to load them
        try:
            with open(CATEGORIES_JSON, "r", encoding="utf-8") as f:
                taxonomies = json.load(f)
            print(f"[*] Loaded existing taxonomies from {CATEGORIES_JSON}.")
        except FileNotFoundError:
            taxonomies = {}
            print(f"(!) {CATEGORIES_JSON} not found. Continuing without taxonomies.")
    else:
        print(f"[*] Loading {REVIEWS_CSV} ...")
        df = pd.read_csv(REVIEWS_CSV)
        df = df.head(MAX_REVIEWS).reset_index(drop=True)
        print(f"[*] Loaded {len(df)} reviews.")

        # 1) discover taxonomies
        taxonomies = discover_taxonomies(df)
        with open(CATEGORIES_JSON, "w", encoding="utf-8") as f:
            json.dump(taxonomies, f, indent=2, ensure_ascii=False)
        print(f"[*] Saved taxonomies to {CATEGORIES_JSON}")

        # 2) classify reviews and extract contradictions
        df_out = classify_reviews(df, taxonomies)
        df_out.to_csv(OUTPUT_CSV, index=False)
        print(f"[*] Saved analysed reviews to {OUTPUT_CSV}")

    # 3) quick stats for your console
    print_stats(df_out)

    # 4) optionally discover LOCAL themes + ideas with Ollama (separate from OpenAI TRIZ)
    local_themes: dict
    if RUN_LOCAL_THEMES_AND_IDEAS:
        print("[*] Discovering local contradiction themes with Ollama ...")
        local_themes = discover_contradiction_themes(df_out)
        with open(LOCAL_THEMES_JSON, "w", encoding="utf-8") as f:
            json.dump(local_themes, f, indent=2, ensure_ascii=False)
        print(f"[*] Saved local contradiction themes to {LOCAL_THEMES_JSON}")

        print("[*] Generating local theme ideas + image prompts (Ollama) ...")
        local_ideas = generate_theme_ideas(local_themes, df_out)
        with open(LOCAL_THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
            json.dump(local_ideas, f, indent=2, ensure_ascii=False)
        print(f"[*] Saved local theme ideas to {LOCAL_THEME_IDEAS_JSON}")
    else:
        local_themes = {"themes": []}

    # 5) export summary CSVs for UI (topic/problem/contradiction category counts + local theme sizes)
    stats_dir = os.path.dirname(os.path.abspath(REVIEWS_CSV))
    stats_prefix = os.path.splitext(os.path.basename(REVIEWS_CSV))[0]

    export_stats_for_ui(
        df_out,
        local_themes,
        out_dir=stats_dir,
        prefix=stats_prefix,
    )
    print("[*] Exported summary CSVs for visualisation (topic/problem/contradiction counts).")

    return df_out, local_themes



# ========= PART 2: OPENAI TRIZ PIPELINE =========

def run_openai_triz_pipeline(df: pd.DataFrame) -> None:
    """
    Use GPT-5.1 to:
      - cluster contradictions into themes,
      - map themes to TRIZ (technical vs physical),
      - generate ideas + image prompts for each theme.
    """

    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY environment variable is not set. "
            "Export it before running this script."
        )

    # 1) Build contradiction sentences from the analysed dataframe
    sentences, meta = load_contradiction_sentences(df)
    print(f"[*] Extracted {len(sentences)} contradiction sentences from analysed reviews.")
    if not sentences:
        print("[!] No contradictions found in the dataframe. Nothing to send to OpenAI.")
        return

    # 2) Discover themes with GPT-5.1
    theme_data = discover_themes(
        sentences,
        model=OPENAI_MODEL,
    )
    themes = theme_data.get("themes", [])

    with open(OPENAI_THEMES_JSON, "w", encoding="utf-8") as f:
        json.dump(theme_data, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved OpenAI contradiction themes to {OPENAI_THEMES_JSON}")

    export_theme_counts_csv(themes, OPENAI_THEME_COUNTS_CSV)

    # 3) Map themes to TRIZ (technical vs physical, parameters, inventive principles)
    print("[*] Calling GPT-5.1 for TRIZ mapping ...")
    triz_mapping = map_themes_to_triz(
        themes,
        model=OPENAI_MODEL,
    )
    with open(TRIZ_MAPPING_JSON, "w", encoding="utf-8") as f:
        json.dump(triz_mapping, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved TRIZ mapping JSON to {TRIZ_MAPPING_JSON}")

    export_triz_csv(triz_mapping, TRIZ_MAPPING_CSV)

    # Build a quick lookup: theme_id -> TRIZ data
    triz_by_id = {}
    for t in triz_mapping.get("themes", []):
        tid = t.get("theme_id")
        if tid:
            triz_by_id[tid] = t

    # 4) Generate ideas + image prompts for each theme (these feed Step 3: image generation)
    ideas_payload = generate_ideas_for_themes(
        themes=themes,
        sentences=sentences,
        meta=meta,
        df=df,
        model=OPENAI_MODEL,
        max_examples_per_theme=MAX_EXAMPLES_PER_THEME,
        triz_by_id=triz_by_id,
    )
    with open(OPENAI_THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
        json.dump(ideas_payload, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved OpenAI theme ideas + prompts to {OPENAI_THEME_IDEAS_JSON}")


# ========= MAIN =========

def main(reviews_csv: str | None = None) -> dict:
    """
    Run the full Step 2 pipeline for a specific reviews CSV.

    reviews_csv:
        - Absolute or relative path to the source reviews CSV.
        - If None, falls back to the default REVIEWS_CSV constant ("reviews.csv").
    Returns:
        Dict with the key output paths so the caller (or Flask) can use them.
    """
    global REVIEWS_CSV, OUTPUT_CSV, CATEGORIES_JSON
    global LOCAL_THEMES_JSON, LOCAL_THEME_IDEAS_JSON
    global OPENAI_THEMES_JSON, OPENAI_THEME_COUNTS_CSV
    global TRIZ_MAPPING_JSON, TRIZ_MAPPING_CSV, OPENAI_THEME_IDEAS_JSON

    # 1) Decide which CSV we're using
    if reviews_csv is not None:
        REVIEWS_CSV = reviews_csv

    # Normalise to absolute, then derive base_dir + base_name
    reviews_csv_abs = os.path.abspath(REVIEWS_CSV)
    base_dir = os.path.dirname(reviews_csv_abs)
    base_name = os.path.splitext(os.path.basename(reviews_csv_abs))[0]

    # 2) Point all outputs next to this CSV, with a per-project prefix
    OUTPUT_CSV = os.path.join(base_dir, f"{base_name}_with_analysis.csv")
    CATEGORIES_JSON = os.path.join(base_dir, f"{base_name}_categories.json")
    LOCAL_THEMES_JSON = os.path.join(base_dir, f"{base_name}_contradiction_themes.json")
    LOCAL_THEME_IDEAS_JSON = os.path.join(
        base_dir, f"{base_name}_theme_ideas_and_prompts.json"
    )

    OPENAI_THEMES_JSON = os.path.join(
        base_dir, f"{base_name}_contradiction_themes_openai.json"
    )
    OPENAI_THEME_COUNTS_CSV = os.path.join(
        base_dir, f"{base_name}_contradiction_theme_counts_openai.csv"
    )

    TRIZ_MAPPING_JSON = os.path.join(
        base_dir, f"{base_name}_triz_mapping_openai.json"
    )
    TRIZ_MAPPING_CSV = os.path.join(
        base_dir, f"{base_name}_triz_mapping_summary_openai.csv"
    )

    OPENAI_THEME_IDEAS_JSON = os.path.join(
        base_dir, f"{base_name}_theme_ideas_and_prompts_openai.json"
    )

    # 3) Local analysis with Ollama → reviews_with_analysis + stats
    df_out, _local_themes = run_local_ollama_analysis()

    # 4) OpenAI TRIZ pipeline on top of that analysis
    run_openai_triz_pipeline(df_out)

    print(
        "\n[*] Step 2 combined pipeline finished successfully.\n"
        f"    - Analysed reviews: {OUTPUT_CSV}\n"
        f"    - OpenAI TRIZ themes: {OPENAI_THEMES_JSON}\n"
        f"    - TRIZ mapping summary: {TRIZ_MAPPING_CSV}\n"
        f"    - Theme ideas + prompts: {OPENAI_THEME_IDEAS_JSON}"
    )

    # Return the key paths so UI / Flask can use them later
    return {
        "reviews_csv": reviews_csv_abs,
        "reviews_with_analysis_csv": OUTPUT_CSV,
        "categories_json": CATEGORIES_JSON,
        "openai_themes_json": OPENAI_THEMES_JSON,
        "openai_theme_counts_csv": OPENAI_THEME_COUNTS_CSV,
        "triz_mapping_json": TRIZ_MAPPING_JSON,
        "triz_mapping_csv": TRIZ_MAPPING_CSV,
        "theme_ideas_json": OPENAI_THEME_IDEAS_JSON,
    }


def run_step2_for_csv(reviews_csv_path: str) -> dict:
    """
    Convenience wrapper so other code (e.g. Flask) can call the pipeline directly.
    """
    return main(reviews_csv_path)


if __name__ == "__main__":
    # CLI usage:
    #   python step2_combined_analysis_triz.py exports/reviews_whatever.csv
    arg_path = sys.argv[1] if len(sys.argv) > 1 else None
    main(arg_path)
