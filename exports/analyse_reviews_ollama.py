#!/usr/bin/env python3
"""
analyse_reviews_ollama.py

Step 1 of the TRIZ review pipeline (local / Ollama):

- Load raw reviews from reviews.csv
- Discover taxonomies (topics, problems, contradiction categories)
- Classify each review + extract contradictions
- (Optionally) discover local themes + idea prompts
- Export:
    reviews_with_analysis.csv
    categories.json
    contradiction_themes.json
    theme_ideas_and_prompts.json
    topic_counts.csv, problem_category_counts.csv, contradiction_category_counts.csv, etc.
"""

import json

import pandas as pd

from analyse_reviews_ollama_utils import (
    discover_taxonomies,
    classify_reviews,
    print_stats,
    discover_contradiction_themes,
    generate_theme_ideas,
    export_stats_for_ui,
)

# ===== FILE PATHS / HIGH-LEVEL CONFIG =====

REVIEWS_CSV = "reviews.csv"
OUTPUT_CSV = "reviews_with_analysis.csv"
CATEGORIES_JSON = "categories.json"
CONTRADICTION_THEMES_JSON = "contradiction_themes.json"
THEME_IDEAS_JSON = "theme_ideas_and_prompts.json"

MAX_REVIEWS = 500

# 🔴 toggle this while testing
USE_EXISTING_ANALYSIS = True   # True = start from reviews_with_analysis.csv


def main() -> None:
    if USE_EXISTING_ANALYSIS:
        # 🔹 DEV / TEST MODE
        print(f"[*] DEV MODE: loading existing analysed file {OUTPUT_CSV} ...")
        df_out = pd.read_csv(OUTPUT_CSV)
        print(f"[*] Loaded {len(df_out)} analysed reviews from {OUTPUT_CSV}.")

        # taxonomies are not strictly needed for themes/ideas, but we try to load them
        try:
            with open(CATEGORIES_JSON, "r", encoding="utf-8") as f:
                taxonomies = json.load(f)
            print(f"[*] Loaded existing taxonomies from {CATEGORIES_JSON}.")
        except FileNotFoundError:
            taxonomies = {}
            print(f"(!) {CATEGORIES_JSON} not found. Continuing without taxonomies.")
    else:
        # 🔹 FULL PIPELINE MODE
        print(f"[*] Loading {REVIEWS_CSV} ...")
        df = pd.read_csv(REVIEWS_CSV)
        df = df.head(MAX_REVIEWS).reset_index(drop=True)
        print(f"[*] Loaded {len(df)} reviews.")

        # 1) Discover taxonomies
        taxonomies = discover_taxonomies(df)
        with open(CATEGORIES_JSON, "w", encoding="utf-8") as f:
            json.dump(taxonomies, f, indent=2, ensure_ascii=False)
        print(f"[*] Saved taxonomies to {CATEGORIES_JSON}")

        # 2) Classify reviews and extract contradictions
        df_out = classify_reviews(df, taxonomies)
        df_out.to_csv(OUTPUT_CSV, index=False)
        print(f"[*] Saved analysed reviews to {OUTPUT_CSV}")

    # From here on, df_out is ready (either loaded or freshly created)

    # 3) Print quick stats to terminal
    print_stats(df_out)

    # 4) Discover higher-level contradiction themes (local, optional)
    themes = discover_contradiction_themes(df_out)
    with open(CONTRADICTION_THEMES_JSON, "w", encoding="utf-8") as f:
        json.dump(themes, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved contradiction themes to {CONTRADICTION_THEMES_JSON}")

    # 5) For each theme, generate solution ideas + image prompts (local, optional)
    ideas = generate_theme_ideas(themes, df_out)
    with open(THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
        json.dump(ideas, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved theme ideas + prompts to {THEME_IDEAS_JSON}")

    # 6) Export summary tables for UI bar charts etc.
    export_stats_for_ui(df_out, themes)
    print("[*] Exported summary CSVs for visualisation.")


if __name__ == "__main__":
    main()
