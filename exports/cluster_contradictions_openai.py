#!/usr/bin/env python3
"""
cluster_contradictions_openai.py

Step 2b of the TRIZ review pipeline:
- Read contradictions extracted by analyse_reviews_ollama.py
- Use a strong OpenAI model to cluster them into themes
- Generate concept ideas + image prompts for each theme
- Export JSON + small CSVs ready for bar charts / UI
"""

import os
import json
from typing import Any, Dict, List, Tuple

import pandas as pd
from openai import OpenAI

# ========= CONFIG =========

REVIEWS_ANALYSIS_CSV = "reviews_with_analysis.csv"
THEMES_JSON = "contradiction_themes_openai.json"
THEME_IDEAS_JSON = "theme_ideas_and_prompts_openai.json"
THEME_COUNTS_CSV = "contradiction_theme_counts_openai.csv"

# Use a strong model – switch to "gpt-5.1" if you want maximum quality
OPENAI_MODEL = "gpt-5.1"

# How many sample sentences to show per theme when generating ideas
MAX_EXAMPLES_PER_THEME = 10


# ========= OPENAI HELPER =========

client = OpenAI()  # reads OPENAI_API_KEY from environment


def call_openai_json(
    messages: List[Dict[str, str]],
    model: str = OPENAI_MODEL,
    temperature: float = 0.2,
) -> Dict[str, Any]:
    """
    Call the OpenAI chat API and return parsed JSON.
    We tell the model to ONLY return a JSON object; if it misbehaves,
    we try to salvage the first {...} block.
    """
    resp = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temperature,
    )
    text = resp.choices[0].message.content.strip()

    # Try direct JSON first
    try:
        return json.loads(text)
    except Exception:
        # Fallback: extract first {...} block
        first = text.find("{")
        last = text.rfind("}")
        if first == -1 or last == -1 or last <= first:
            raise ValueError(f"Model did not return JSON:\n{text}")
        jtxt = text[first : last + 1]
        return json.loads(jtxt)


# ========= CONTRADICTION SENTENCE EXTRACTION =========

def load_contradiction_sentences(
    df: pd.DataFrame,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """
    From the reviews_with_analysis.csv dataframe, extract one short
    sentence per contradiction.

    Returns:
      sentences: list of strings (index i is used in clustering)
      meta: list of dicts with keys:
            - review_index: original row index in df
            - categories: contradiction_categories from that contradiction
    """
    sentences: List[str] = []
    meta: List[Dict[str, Any]] = []

    for idx, row in df.iterrows():
        raw = row.get("contradictions", "")
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            contr_list = json.loads(raw)
        except Exception:
            continue
        if not isinstance(contr_list, list):
            continue

        for c in contr_list:
            if not isinstance(c, dict):
                continue
            improving = str(c.get("improving", "")).strip()
            worsening = str(c.get("worsening", "")).strip()
            cats = c.get("contradiction_categories", [])
            if not improving and not worsening:
                continue

            sentence = (
                f"Customers want to improve '{improving}' "
                f"but this tends to worsen '{worsening}'. "
                f"Categories: {', '.join(cats) if cats else 'None'}."
            )
            sentences.append(sentence)
            meta.append(
                {
                    "review_index": int(idx),
                    "categories": cats,
                }
            )

    return sentences, meta


# ========= THEME DISCOVERY WITH OPENAI =========

def build_theme_prompt(sentences: List[str]) -> List[Dict[str, str]]:
    """
    Build messages for theme clustering.
    We give the model the full list of contradiction sentences with indices
    and ask it to group ALL of them into 5–12 themes.
    """
    header = """
You are helping with a TRIZ-style analysis of product review contradictions.

We extracted a list of short sentences, each describing a contradiction that
customers experience with a product (what they want to improve vs what gets worse).

Index i in the list identifies each sentence.

YOUR TASK:

1. Group ALL sentences into 5–12 high-level contradiction themes.
   - Each theme should capture a recurring pattern or trade-off.
   - Themes should be specific enough to be useful for design work.

2. Coverage requirement:
   - Every sentence index from 0 to N-1 MUST appear in at least one theme's
     "member_indices" list. Do NOT drop or ignore any sentences.
   - You may assign a sentence to more than one theme if it clearly belongs
     in multiple places, but try to avoid unnecessary duplication.

3. For each theme, produce:
   - "id": a short code like "C1", "C2", ...
   - "name": a short descriptive label (3–6 words), e.g. "Grip vs Easy Removal".
   - "description": 1–2 sentences summarising the type of contradiction.
   - "member_indices": a list of integer indices pointing to the sentences
     that belong to this theme.

4. Output format:
   - Return a SINGLE JSON object with exactly this structure:

     {
       "themes": [
         {
           "id": "C1",
           "name": "...",
           "description": "...",
           "member_indices": [0, 5, 7]
         }
       ]
     }

   - Do NOT include any other top-level keys.
   - Do NOT include commentary, markdown, or text outside the JSON.
""".strip()

    # Build a plain-text list of sentences with indices
    lines = [header, "", "Here is the full list of contradiction sentences:"]
    for i, sent in enumerate(sentences):
        lines.append(f"[{i}] {sent}")

    user_content = "\n".join(lines)

    messages = [
        {
            "role": "system",
            "content": (
                "You are an expert in TRIZ and customer feedback analysis. "
                "You follow JSON formatting instructions exactly."
            ),
        },
        {"role": "user", "content": user_content},
    ]
    return messages


def discover_themes_with_openai(sentences: List[str]) -> Dict[str, Any]:
    if not sentences:
        raise ValueError("No contradiction sentences found.")

    print(f"[*] Discovering contradiction themes from {len(sentences)} sentences using OpenAI...")
    messages = build_theme_prompt(sentences)
    data = call_openai_json(messages)

    if "themes" not in data or not isinstance(data["themes"], list):
        raise ValueError("OpenAI response missing 'themes' list.")

    print(f"[*] Discovered {len(data['themes'])} themes.")
    for t in data["themes"]:
        tid = t.get("id")
        name = t.get("name")
        members = t.get("member_indices", [])
        print(f"    - {tid}: {name} (items: {len(members)})")

    return data


# ========= IDEA + PROMPT GENERATION =========

def build_product_context(df: pd.DataFrame, max_titles: int = 5) -> str:
    titles = (
        df["product_title"]
        .dropna()
        .astype(str)
        .str.slice(0, 120)
        .unique()
        .tolist()
    )
    titles = titles[:max_titles]
    if not titles:
        return "Product category: Unknown."
    return "Example product titles: " + "; ".join(titles)


def build_ideas_prompt(
    theme: Dict[str, Any],
    sentences: List[str],
    meta: List[Dict[str, Any]],
    product_context: str,
) -> List[Dict[str, str]]:
    """
    Ask the model to generate 3–5 design ideas + image prompts for ONE theme.
    """
    tid = theme.get("id", "C?")
    tname = theme.get("name", "")
    tdesc = theme.get("description", "")
    member_indices = theme.get("member_indices", [])

    # Collect a few example contradiction sentences for grounding
    examples: List[str] = []
    for i in member_indices[:MAX_EXAMPLES_PER_THEME]:
        if 0 <= i < len(sentences):
            examples.append(f"- {sentences[i]}")

    examples_block = "\n".join(examples) if examples else "No specific examples provided."

    # Keep JSON template OUTSIDE the f-string so braces are literal
    json_template = """{
  "theme_id": "<theme id>",
  "ideas": [
    {
      "id": "ID1",
      "title": "...",
      "description": "...",
      "image_prompt": "..."
    }
  ]
}"""

    user_content = f"""
You are continuing the same TRIZ-style analysis task.

We have ONE contradiction theme:

- Theme ID: {tid}
- Theme Name: {tname}
- Theme Description: {tdesc}

Product context:
{product_context}

Here are some example contradiction sentences for this theme:
{examples_block}

YOUR TASK:

Generate 3–5 concrete design concepts that could resolve or improve this contradiction theme.

For each concept, provide:

- "id": a short code like "ID1", "ID2", etc.
- "title": short descriptive name (max 12 words).
- "description": 2–4 sentences explaining the idea at concept level.
- "image_prompt": a clear text prompt that could be used to generate a product concept image.
  The image prompt should mention the product type and key design elements of the idea.

Return a SINGLE JSON object with this structure:

{json_template}

Do NOT include any other keys or free text.
""".strip()

    messages = [
        {
            "role": "system",
            "content": (
                "You are an industrial designer and TRIZ practitioner. "
                "You output ONLY valid JSON when asked."
            ),
        },
        {"role": "user", "content": user_content},
    ]
    return messages


def generate_ideas_for_themes(
    themes: List[Dict[str, Any]],
    sentences: List[str],
    meta: List[Dict[str, Any]],
    df: pd.DataFrame,
) -> Dict[str, Any]:
    """
    For each theme, ask OpenAI to produce 3–5 ideas + image prompts.
    We also attach some meta (theme name, description, and the review_indices covered).
    """
    if not themes:
        raise ValueError("No themes to generate ideas for.")

    product_context = build_product_context(df)
    all_theme_payloads: List[Dict[str, Any]] = []

    for theme in themes:
        tid = theme.get("id", "C?")
        print(f"[*] Generating ideas for theme {tid} - {theme.get('name', '')} ...")

        member_indices = theme.get("member_indices", [])
        # Compute which original review rows this theme touches
        review_indices = sorted(
            {meta[i]["review_index"] for i in member_indices if 0 <= i < len(meta)}
        )

        # Add this into theme meta
        theme_meta = {
            "name": theme.get("name", ""),
            "description": theme.get("description", ""),
            "review_indices": review_indices,
        }

        messages = build_ideas_prompt(theme, sentences, meta, product_context)
        data = call_openai_json(messages)
        ideas = data.get("ideas", [])

        print(f"    -> received {len(ideas)} ideas.")

        all_theme_payloads.append(
            {
                "theme_id": tid,
                "ideas": ideas,
                "theme_meta": theme_meta,
            }
        )

    return {"themes": all_theme_payloads}


# ========= MAIN =========

def main() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY environment variable is not set. "
            "Export it before running this script."
        )

    print(f"[*] Loading {REVIEWS_ANALYSIS_CSV} ...")
    df = pd.read_csv(REVIEWS_ANALYSIS_CSV)
    print(f"[*] Loaded {len(df)} analysed reviews.")

    # 1) Build contradiction sentences from per-review analysis
    sentences, meta = load_contradiction_sentences(df)
    print(f"[*] Extracted {len(sentences)} contradiction sentences from CSV.")

    if not sentences:
        print("[!] No contradictions found in the CSV. Nothing to cluster.")
        return

    # 2) Discover themes with OpenAI
    theme_data = discover_themes_with_openai(sentences)
    themes = theme_data.get("themes", [])

    # Save raw themes JSON
    with open(THEMES_JSON, "w", encoding="utf-8") as f:
        json.dump(theme_data, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved contradiction themes to {THEMES_JSON}")

    # Also export a small CSV for charts (theme id / name / member count)
    rows_for_csv = []
    for t in themes:
        rows_for_csv.append(
            {
                "theme_id": t.get("id", ""),
                "theme_name": t.get("name", ""),
                "n_items": len(t.get("member_indices", [])),
            }
        )
    if rows_for_csv:
        pd.DataFrame(rows_for_csv).to_csv(THEME_COUNTS_CSV, index=False)
        print(f"[*] Saved contradiction theme counts to {THEME_COUNTS_CSV}")

    # 3) Generate ideas + image prompts per theme
    ideas_payload = generate_ideas_for_themes(themes, sentences, meta, df)
    with open(THEME_IDEAS_JSON, "w", encoding="utf-8") as f:
        json.dump(ideas_payload, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved theme ideas + prompts to {THEME_IDEAS_JSON}")


if __name__ == "__main__":
    main()
