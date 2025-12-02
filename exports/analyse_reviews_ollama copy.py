#!/usr/bin/env python3
import json
import random
import textwrap
from typing import Any, Dict, List

import pandas as pd
import ollama

# === CONFIG ===
REVIEWS_CSV = "reviews.csv"
OUTPUT_CSV = "reviews_with_analysis.csv"
CATEGORIES_JSON = "categories.json"
CONTRADICTION_THEMES_JSON = "contradiction_themes.json"
THEME_IDEAS_JSON = "theme_ideas_and_prompts.json"

MODEL_NAME = "llama3.1:8b"

MAX_REVIEWS = 500
SAMPLE_FOR_TAXONOMY = 120
RANDOM_SEED = 42
MAX_THEMES = 12
IDEAS_PER_THEME = 3

# 🔴 toggle this while testing
USE_EXISTING_ANALYSIS = True   # True = start from reviews_with_analysis.csv


MASTER_SYSTEM_PROMPT = """
You are part of a TRIZ-inspired review analysis pipeline for e-commerce products.

Your job is:
1) To derive taxonomies (lists of categories) from sample reviews.
2) To assign those categories and extract contradictions for each individual review.
3) To summarise contradictions into themes and propose concept-level solution ideas with image prompts.

Important rules:
- Reviews can come from ANY product category (phone holders, shoes, apps, furniture, tools, etc.).
- Do NOT assume a specific category; infer from the product title and review text.
- When asked for JSON, always return STRICT, VALID JSON.
- Do not add explanations or extra keys beyond those requested.
""".strip()


def call_ollama(messages: List[Dict[str, str]], temperature: float = 0.0) -> str:
    resp = ollama.chat(
        model=MODEL_NAME,
        messages=messages,
        options={"temperature": temperature},
    )
    return resp["message"]["content"].strip()


def extract_json_block(text: str) -> str:
    first = text.find("{")
    last = text.rfind("}")
    if first == -1 or last == -1 or last <= first:
        raise ValueError("No JSON object found in text.")
    return text[first:last + 1]


def safe_get(row: pd.Series, col: str) -> str:
    val = row.get(col, "")
    if pd.isna(val):
        return ""
    return str(val)


# === STEP 1: TAXONOMY DISCOVERY ===

def build_taxonomy_discovery_prompt(sample_rows: List[Dict[str, str]]) -> str:
    header = textwrap.dedent("""
    You are designing THREE taxonomies for analysing customer reviews
    for an e-commerce product category.

    Using the sample reviews below, infer and propose:

    1. "topic_categories": 7–10 broad categories that describe the main FOCUS of the review.

    2. "problem_categories": 7–15 categories that describe TYPES OF PROBLEMS or complaints.

    3. "contradiction_categories": 7–15 categories that describe typical TRADE-OFFS
       (what customers want to improve vs what tends to get worse).

    You MUST return STRICT JSON with this exact structure:

    {
      "topic_categories": [
        { "name": "...", "description": "..." }
      ],
      "problem_categories": [
        { "name": "...", "description": "..." }
      ],
      "contradiction_categories": [
        { "name": "...", "description": "..." }
      ]
    }

    IMPORTANT:
    - The first character of your output MUST be '{'.
    - The last character of your output MUST be '}'.
    - Do NOT use markdown, bullet points, or any natural language explanation outside of JSON.
    - Do NOT add any extra top-level keys.

    Keep names short (3–6 words) and descriptions concise (1–2 sentences).

    Here are the sample reviews:
    """).strip()

    lines = [header, ""]
    for i, r in enumerate(sample_rows, start=1):
        block = textwrap.dedent(f"""
        {i}) PRODUCT_TITLE: {r["product_title"]}
           REVIEW_TITLE: {r["review_title"]}
           REVIEW_BODY: {r["review_body"]}
        """).strip()
        lines.append(block)
    return "\n\n".join(lines)


def discover_taxonomies(df: pd.DataFrame) -> Dict[str, Any]:
    random.seed(RANDOM_SEED)

    n = min(SAMPLE_FOR_TAXONOMY, len(df))
    sample_df = df.sample(n=n, random_state=RANDOM_SEED).reset_index(drop=True)

    sample_rows = []
    for _, row in sample_df.iterrows():
        sample_rows.append({
            "product_title": safe_get(row, "product_title")[:150],
            "review_title": safe_get(row, "review_title")[:120],
            "review_body": safe_get(row, "review_body")[:600],
        })

    user_prompt = build_taxonomy_discovery_prompt(sample_rows)

    messages = [
        {"role": "system", "content": MASTER_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    print(f"[*] Discovering taxonomies from {n} sample reviews...")
    raw = call_ollama(messages, temperature=0.0)

    # first attempt
    try:
        jtxt = extract_json_block(raw)
        data = json.loads(jtxt)
    except Exception:
        print("!!! First attempt: model did NOT return JSON. Raw output:")
        print(raw)
        retry_prompt = textwrap.dedent("""
        You did NOT follow instructions.

        Now output ONLY a valid JSON object with this exact structure:

        {
          "topic_categories": [
            { "name": "...", "description": "..." }
          ],
          "problem_categories": [
            { "name": "...", "description": "..." }
          ],
          "contradiction_categories": [
            { "name": "...", "description": "..." }
          ]
        }

        Do NOT add any explanations, comments, or markdown.
        The first character MUST be '{' and the last MUST be '}'.
        """).strip()

        messages = [
            {"role": "system", "content": MASTER_SYSTEM_PROMPT},
            {"role": "user", "content": retry_prompt},
        ]
        raw = call_ollama(messages, temperature=0.0)
        jtxt = extract_json_block(raw)
        data = json.loads(jtxt)

    for key in ["topic_categories", "problem_categories", "contradiction_categories"]:
        if key not in data:
            raise ValueError(f"Missing key in taxonomy output: {key}")

    print("[*] Discovered taxonomies:")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return data


# === STEP 2: CLASSIFY EACH REVIEW ===

def build_taxonomy_block(name: str, cats: List[Dict[str, str]]) -> str:
    lines = [f"{name}:"]
    for c in cats:
        cname = c.get("name", "").strip()
        cdesc = c.get("description", "").strip()
        if not cname:
            continue
        lines.append(f'- "{cname}": {cdesc}')
    return "\n".join(lines)


def build_classification_prompt(row: pd.Series, taxonomies: Dict[str, Any]) -> str:
    topic_block = build_taxonomy_block(
        "TOPIC CATEGORIES",
        taxonomies.get("topic_categories", []),
    )
    problem_block = build_taxonomy_block(
        "PROBLEM CATEGORIES",
        taxonomies.get("problem_categories", []),
    )
    contr_block = build_taxonomy_block(
        "CONTRADICTION CATEGORIES",
        taxonomies.get("contradiction_categories", []),
    )

    category = safe_get(row, "category")
    product_title = safe_get(row, "product_title")
    product_description = safe_get(row, "product_description")[:600]
    review_title = safe_get(row, "review_title")
    review_rating = safe_get(row, "review_rating")
    review_variant = safe_get(row, "review_variant")
    review_body = safe_get(row, "review_body")

    prompt = f"""
You are classifying ONE customer review using the three taxonomies defined below.

{topic_block}

{problem_block}

{contr_block}

Your tasks for THIS review:

1) topic_category
   - Choose EXACTLY ONE topic category NAME from TOPIC CATEGORIES.
   - It should represent the main focus of the review.

2) problem_categories
   - A list of zero or more category NAMES from PROBLEM CATEGORIES.
   - Use this when the review clearly mentions problems or complaints.
   - If the review is purely positive with no clear issues, return [].

3) problem_notes
   - A list of 0 to 3 short phrases (3–10 words) describing concrete problems.
   - If there are no clear problems, return [].

4) contradictions
   - A list of 0 to 3 objects.
   - Each object describes a trade-off the customer implies:
     {{
       "improving": "<what they want to improve>",
       "worsening": "<what tends to get worse>",
       "contradiction_categories": ["<NAMES from CONTRADICTION CATEGORIES>"]
     }}
   - If there is no obvious contradiction, use [].

Return a SINGLE JSON object with this shape (do NOT include comments):

{{
  "topic_category": "some topic category NAME",
  "problem_categories": ["problem cat name 1", "problem cat name 2"],
  "problem_notes": ["short note 1", "short note 2"],
  "contradictions": [
    {{
      "improving": "something",
      "worsening": "something else",
      "contradiction_categories": ["some contradiction category name"]
    }}
  ]
}}

All category names MUST be EXACT matches from the lists above.
If a list is empty, use [].
Do NOT invent extra keys.

Now classify this review:

PRODUCT_CATEGORY: {category}
PRODUCT_TITLE: {product_title}

PRODUCT_DESCRIPTION (truncated):
{product_description}

REVIEW_TITLE: {review_title}
REVIEW_RATING: {review_rating}
REVIEW_VARIANT: {review_variant}

REVIEW_BODY:
{review_body}
"""
    return prompt.strip()


def classify_reviews(df: pd.DataFrame, taxonomies: Dict[str, Any]) -> pd.DataFrame:
    df = df.copy()
    df["topic_category"] = ""
    df["problem_categories"] = ""
    df["problem_notes"] = ""
    df["contradictions"] = ""

    for idx, row in df.iterrows():
        print(f"[*] Classifying review {idx + 1}/{len(df)}...")
        user_prompt = build_classification_prompt(row, taxonomies)
        messages = [
            {"role": "system", "content": MASTER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        try:
            raw = call_ollama(messages, temperature=0.0)
            jtxt = extract_json_block(raw)
            data = json.loads(jtxt)
        except Exception as e:
            print(f"!!! Failed to classify row {idx} ({e}). Raw output:")
            print(raw)
            continue

        topic = data.get("topic_category", "")
        prob_cats = data.get("problem_categories", [])
        notes = data.get("problem_notes", [])
        contr = data.get("contradictions", [])

        df.at[idx, "topic_category"] = topic
        df.at[idx, "problem_categories"] = json.dumps(prob_cats, ensure_ascii=False)
        df.at[idx, "problem_notes"] = json.dumps(notes, ensure_ascii=False)
        df.at[idx, "contradictions"] = json.dumps(contr, ensure_ascii=False)

        # print small summary to terminal
        print(f"    -> topic_category     = {topic}")
        if prob_cats:
            print(f"    -> problem_categories = {', '.join(prob_cats)}")
        if notes:
            print(f"    -> problem_notes      = {', '.join(notes)}")
        if contr:
            first_contr = contr[0]
            print(
                "    -> first contradiction = "
                f"improve '{first_contr.get('improving', '')}' "
                f"vs worsen '{first_contr.get('worsening', '')}'"
            )

    return df


# === STEP 3: BASIC STATS ===

def extract_problem_categories_list(val: str) -> List[str]:
    if not val:
        return []
    try:
        arr = json.loads(val)
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
    except Exception:
        pass
    return []


def extract_contradiction_categories_list(val: str) -> List[str]:
    if not val:
        return []
    try:
        arr = json.loads(val)
    except Exception:
        return []
    if not isinstance(arr, list):
        return []
    cats: List[str] = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        for name in item.get("contradiction_categories", []):
            if name:
                cats.append(str(name))
    return cats


def print_stats(df: pd.DataFrame) -> None:
    print("\n=== TOPIC CATEGORY COUNTS ===")
    print(df["topic_category"].value_counts())

    tmp = df.copy()
    tmp["problem_categories_list"] = tmp["problem_categories"].apply(
        extract_problem_categories_list
    )
    problems_exploded = tmp.explode("problem_categories_list")
    print("\n=== PROBLEM CATEGORY COUNTS ===")
    print(problems_exploded["problem_categories_list"].value_counts())

    tmp["contradiction_categories_list"] = tmp["contradictions"].apply(
        extract_contradiction_categories_list
    )
    contr_exploded = tmp.explode("contradiction_categories_list")
    print("\n=== CONTRADICTION CATEGORY COUNTS ===")
    print(contr_exploded["contradiction_categories_list"].value_counts())


def export_stats_for_ui(df: pd.DataFrame, themes: Dict[str, Any]) -> None:
    """
    Save simple CSV summary tables that can be turned into bar charts in the UI.
    """
    # topic counts
    topic_counts = (
        df["topic_category"].value_counts().reset_index()
    )
    topic_counts.columns = ["topic_category", "count"]
    topic_counts.to_csv("topic_counts.csv", index=False)

    # problem category counts
    tmp = df.copy()
    tmp["problem_categories_list"] = tmp["problem_categories"].apply(
        extract_problem_categories_list
    )
    problems_exploded = tmp.explode("problem_categories_list")
    problem_counts = (
        problems_exploded["problem_categories_list"].value_counts().reset_index()
    )
    problem_counts.columns = ["problem_category", "count"]
    problem_counts.to_csv("problem_category_counts.csv", index=False)

    # contradiction category counts
    tmp["contradiction_categories_list"] = tmp["contradictions"].apply(
        extract_contradiction_categories_list
    )
    contr_exploded = tmp.explode("contradiction_categories_list")
    contr_counts = (
        contr_exploded["contradiction_categories_list"]
        .value_counts()
        .reset_index()
    )
    contr_counts.columns = ["contradiction_category", "count"]
    contr_counts.to_csv("contradiction_category_counts.csv", index=False)

    # contradiction theme sizes
    rows = []
    for theme in themes.get("themes", []):
        tid = theme.get("id") or theme.get("theme_id") or ""
        name = theme.get("name") or theme.get("label") or ""
        member_idx = theme.get("member_indices") or theme.get("members") or []
        rows.append(
            {
                "theme_id": tid,
                "theme_name": name,
                "n_items": len(member_idx),
            }
        )
    if rows:
        pd.DataFrame(rows).to_csv("contradiction_theme_counts.csv", index=False)


# === STEP 4: CONTRADICTION THEMES (CLUSTERING) ===

def build_contradiction_sentences(df: pd.DataFrame):
    """
    Build a short natural-language sentence for the first contradiction in each review.
    Returns:
      sentences: List[str]
      mapping:   List[Dict] with {"row_index": int}
    """
    sentences = []
    mapping = []
    for idx, row in df.iterrows():
        txt = row.get("contradictions", "")
        if not isinstance(txt, str) or not txt.strip():
            continue
        try:
            arr = json.loads(txt)
        except Exception:
            continue
        if not isinstance(arr, list) or not arr:
            continue
        first_contr = arr[0]
        improving = str(first_contr.get("improving", "")).strip()
        worsening = str(first_contr.get("worsening", "")).strip()

        if not improving and not worsening:
            continue

        # Optionally weave in problem notes for more context.
        notes_raw = row.get("problem_notes", "")
        notes_list: List[str] = []
        if isinstance(notes_raw, str) and notes_raw.strip():
            try:
                arr_notes = json.loads(notes_raw)
                if isinstance(arr_notes, list):
                    notes_list = [str(x) for x in arr_notes if x]
            except Exception:
                pass

        sentence = f"Customers want {improving} but this tends to worsen {worsening}."
        if notes_list:
            sentence += " Example issues: " + "; ".join(notes_list[:2]) + "."

        sentences.append(sentence)
        mapping.append({"row_index": idx})
    return sentences, mapping


def build_theme_discovery_prompt(sentences: List[str]) -> str:
    header = textwrap.dedent(f"""
    You are grouping customer-review contradictions into a small set of THEMES.

    Below is a numbered list of contradiction sentences, each derived from one review.
    Your job is to cluster them into around {MAX_THEMES} themes
    (minimum 7, maximum 15 themes, if there are enough items).

    For each theme, you MUST provide:
    - "id": a short ID like "C1", "C2", ...
    - "name": a short descriptive name (3–7 words)
    - "description": 1–3 sentences summarising the core contradiction
    - "member_indices": a list of integer indices of the sentences that belong to this theme.
      Indices are 0-based and refer to the list given below.

    Return ONLY a JSON object with this exact shape:

    {{
      "themes": [
        {{
          "id": "C1",
          "name": "...",
          "description": "...",
          "member_indices": [0, 3, 5]
        }}
      ]
    }}

    Do NOT add any extra top-level keys.
    Do NOT use markdown.
    The first character MUST be '{{' and the last MUST be '}}'.
    """).strip()

    lines = [header, "", "Contradiction sentences:"]
    for i, sent in enumerate(sentences):
        lines.append(f"{i}) {sent}")
    return "\n".join(lines)


def discover_contradiction_themes(df: pd.DataFrame) -> Dict[str, Any]:
    sentences, mapping = build_contradiction_sentences(df)
    if not sentences:
        print("[*] No contradiction sentences found; skipping theme discovery.")
        return {"themes": []}

    user_prompt = build_theme_discovery_prompt(sentences)
    messages = [
        {"role": "system", "content": MASTER_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    print(f"[*] Discovering contradiction themes from {len(sentences)} sentences...")
    raw = call_ollama(messages, temperature=0.0)

    try:
        jtxt = extract_json_block(raw)
        data = json.loads(jtxt)
    except Exception:
        print("!!! First attempt: model did NOT return JSON for themes. Raw output:")
        print(raw)
        retry_prompt = textwrap.dedent("""
        You did NOT follow instructions.

        Now output ONLY a valid JSON object with this exact structure:

        {
          "themes": [
            {
              "id": "C1",
              "name": "...",
              "description": "...",
              "member_indices": [0, 3, 5]
            }
          ]
        }

        Do NOT add any explanations, comments, or markdown.
        The first character MUST be '{' and the last MUST be '}'.
        """).strip()

        messages = [
            {"role": "system", "content": MASTER_SYSTEM_PROMPT},
            {"role": "user", "content": retry_prompt},
        ]
        raw = call_ollama(messages, temperature=0.0)
        jtxt = extract_json_block(raw)
        data = json.loads(jtxt)

    if "themes" not in data or not isinstance(data["themes"], list):
        raise ValueError("Theme discovery output missing 'themes' list")

    # Attach review row indices to each theme as 'review_indices'
    for theme in data["themes"]:
        member_idx = theme.get("member_indices") or []
        review_indices = []
        for i in member_idx:
            try:
                review_indices.append(mapping[int(i)]["row_index"])
            except Exception:
                continue
        theme["review_indices"] = review_indices

    print("[*] Discovered contradiction themes:")
    for theme in data["themes"]:
        print(f"  - {theme.get('id')}: {theme.get('name')} "
              f"(items: {len(theme.get('member_indices', []))})")

    return data


# === STEP 5: THEME-LEVEL IDEAS + IMAGE PROMPTS ===

def build_product_context_summary(df: pd.DataFrame) -> str:
    """
    Build a short summary of what kind of products these reviews are about.
    Helps keep prompts generic but slightly informed.
    """
    parts = []

    if "category" in df.columns:
        top_cat = df["category"].value_counts(dropna=True)
        if not top_cat.empty:
            parts.append(f"Most reviews are under the category '{top_cat.index[0]}'.")

    if "product_title" in df.columns:
        top_titles = df["product_title"].value_counts(dropna=True).head(3).index.tolist()
        if top_titles:
            parts.append(
                "Example product titles include: "
                + "; ".join(t[:80] for t in top_titles)
            )

    if not parts:
        return "Customer reviews about one or more e-commerce products."
    return " ".join(parts)


def build_theme_idea_prompt(theme: Dict[str, Any], product_context: str) -> str:
    theme_id = theme.get("id") or theme.get("theme_id") or "C?"
    name = theme.get("name", "")
    desc = theme.get("description", "")

    prompt = textwrap.dedent(f"""
    You are a TRIZ-inspired concept designer for e-commerce products.

    Product context:
    {product_context}

    We are focusing on ONE contradiction theme:

    THEME_ID: {theme_id}
    THEME_NAME: {name}
    THEME_DESCRIPTION: {desc}

    Your tasks:

    1) Propose {IDEAS_PER_THEME} distinct concept-level design ideas
       that could help resolve this contradiction in the product's design.
       - Think at the level of form, mechanism, materials, and configuration.
       - Each idea should explicitly mention how it balances the trade-off.

    2) For EACH idea, also produce an image-generation prompt suitable
       for a diffusion-based model (e.g. SDXL, DALL-E).
       - The prompt should describe what to show in the image:
         components, views (e.g., isometric, exploded), context (car interior, desk, etc.),
         and highlight how the solution works.
       - Avoid brand names; speak in terms of "the product" or generic descriptions.
       - Do not mention TRIZ in the prompt; just describe the design.

    Return ONLY a JSON object with this exact structure:

    {{
      "theme_id": "{theme_id}",
      "ideas": [
        {{
          "id": "ID1",
          "title": "Short idea title",
          "description": "2–4 sentences describing the concept and how it resolves the contradiction.",
          "image_prompt": "A detailed prompt describing the image to generate."
        }}
      ]
    }}

    - Use exactly {IDEAS_PER_THEME} items in "ideas".
    - Do NOT add extra keys.
    - Do NOT use markdown.
    - The first character MUST be '{{' and the last MUST be '}}'.
    """).strip()

    return prompt


def generate_theme_ideas(themes: Dict[str, Any], df: pd.DataFrame) -> Dict[str, Any]:
    all_results: Dict[str, Any] = {"themes": []}
    if "themes" not in themes or not themes["themes"]:
        print("[*] No themes to generate ideas for.")
        return all_results

    product_context = build_product_context_summary(df)
    print(f"[*] Product context summary for ideas:\n{product_context}\n")

    for theme in themes["themes"]:
        theme_id = theme.get("id") or theme.get("theme_id") or "C?"
        print(f"[*] Generating ideas for theme {theme_id} - {theme.get('name', '')} ...")
        user_prompt = build_theme_idea_prompt(theme, product_context)
        messages = [
            {"role": "system", "content": MASTER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        raw = call_ollama(messages, temperature=0.2)
        try:
            jtxt = extract_json_block(raw)
            data = json.loads(jtxt)
        except Exception:
            print(f"!!! First attempt: model did NOT return JSON for theme {theme_id}. Raw output:")
            print(raw)
            retry_prompt = textwrap.dedent(f"""
            You did NOT follow instructions.

            Now output ONLY a valid JSON object with this exact structure:

            {{
              "theme_id": "{theme_id}",
              "ideas": [
                {{
                  "id": "ID1",
                  "title": "Short idea title",
                  "description": "2–4 sentences describing the concept and how it resolves the contradiction.",
                  "image_prompt": "A detailed prompt describing the image to generate."
                }}
              ]
            }}

            Use exactly {IDEAS_PER_THEME} items in "ideas".
            Do NOT add any explanations, comments, or markdown.
            The first character MUST be '{{' and the last MUST be '}}'.
            """).strip()

            messages = [
                {"role": "system", "content": MASTER_SYSTEM_PROMPT},
                {"role": "user", "content": retry_prompt},
            ]
            raw = call_ollama(messages, temperature=0.2)
            jtxt = extract_json_block(raw)
            data = json.loads(jtxt)

        # Small sanity check
        if data.get("theme_id") != theme_id:
            data["theme_id"] = theme_id

        ideas = data.get("ideas", [])
        print(f"    -> received {len(ideas)} ideas.")
        if ideas:
            first = ideas[0]
            print(f"       first idea: {first.get('title', '')}")

        # Attach original theme metadata as well
        data["theme_meta"] = {
            "name": theme.get("name"),
            "description": theme.get("description"),
            "review_indices": theme.get("review_indices", []),
        }
        all_results["themes"].append(data)

    return all_results


# === MAIN ===

def main():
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

    # 4) Discover higher-level contradiction themes
    themes = discover_contradiction_themes(df_out)
    with open(CONTRADICTION_THEMES_JSON, "w", encoding="utf-8") as f:
        json.dump(themes, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved contradiction themes to {CONTRADICTION_THEMES_JSON}")

    # 5) For each theme, generate solution ideas + image prompts
    ideas = generate_theme_ideas(themes, df_out)
    with open(THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
        json.dump(ideas, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved theme ideas + prompts to {THEME_IDEAS_JSON}")

    # 6) Export summary tables for UI bar charts etc.
    export_stats_for_ui(df_out, themes)
    print("[*] Exported summary CSVs for visualisation.")


if __name__ == "__main__":
    main()
