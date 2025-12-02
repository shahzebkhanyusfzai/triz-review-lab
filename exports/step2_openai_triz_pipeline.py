#!/usr/bin/env python3
"""
step2_openai_triz_pipeline.py

Step 2 of the TRIZ review pipeline (OpenAI side):

- Read contradictions from reviews_with_analysis.csv
- Cluster contradiction sentences into themes (GPT-5.1)
- Map each theme to TRIZ (technical vs physical, parameters, principles)
- Generate concept ideas + image prompts for each theme
- Export JSON + CSV summaries for UI

Inputs (from Step 1 / Ollama):
    reviews_with_analysis.csv

Outputs:
    contradiction_themes_openai.json
    contradiction_theme_counts_openai.csv
    triz_mapping_openai.json
    triz_mapping_summary_openai.csv
    theme_ideas_and_prompts_openai.json
"""

import os
import json

import pandas as pd

from step2_openai_triz_utils import (
    load_contradiction_sentences,
    discover_themes,
    export_theme_counts_csv,
    map_themes_to_triz,
    export_triz_csv,
    generate_ideas_for_themes,
)

# ========= CONFIG =========

REVIEWS_ANALYSIS_CSV = "reviews_with_analysis.csv"

THEMES_JSON = "contradiction_themes_openai.json"
THEME_COUNTS_CSV = "contradiction_theme_counts_openai.csv"

TRIZ_MAPPING_JSON = "triz_mapping_openai.json"
TRIZ_MAPPING_CSV = "triz_mapping_summary_openai.csv"

THEME_IDEAS_JSON = "theme_ideas_and_prompts_openai.json"

OPENAI_MODEL = "gpt-5.1"
MAX_EXAMPLES_PER_THEME = 10


def main() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY environment variable is not set. "
            "Export it before running this script."
        )

    print(f"[*] Loading {REVIEWS_ANALYSIS_CSV} ...")
    df = pd.read_csv(REVIEWS_ANALYSIS_CSV)
    print(f"[*] Loaded {len(df)} analysed reviews.")

    # 1) Build contradiction sentences
    sentences, meta = load_contradiction_sentences(df)
    print(f"[*] Extracted {len(sentences)} contradiction sentences from CSV.")
    if not sentences:
        print("[!] No contradictions found in the CSV. Nothing to do.")
        return

    # 2) Discover themes
    theme_data = discover_themes(sentences, model=OPENAI_MODEL)
    themes = theme_data.get("themes", [])

    with open(THEMES_JSON, "w", encoding="utf-8") as f:
        json.dump(theme_data, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved contradiction themes to {THEMES_JSON}")

    export_theme_counts_csv(themes, THEME_COUNTS_CSV)

    # 3) Map themes to TRIZ
    print("[*] Calling GPT-5.1 for TRIZ mapping ...")
    triz_mapping = map_themes_to_triz(themes, model=OPENAI_MODEL)
    with open(TRIZ_MAPPING_JSON, "w", encoding="utf-8") as f:
        json.dump(triz_mapping, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved TRIZ mapping JSON to {TRIZ_MAPPING_JSON}")

    export_triz_csv(triz_mapping, TRIZ_MAPPING_CSV)

    # 4) Generate ideas + image prompts per theme
    ideas_payload = generate_ideas_for_themes(
        themes,
        sentences,
        meta,
        df,
        model=OPENAI_MODEL,
        max_examples_per_theme=MAX_EXAMPLES_PER_THEME,
    )
    with open(THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
        json.dump(ideas_payload, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved theme ideas + prompts to {THEME_IDEAS_JSON}")


if __name__ == "__main__":
    main()
