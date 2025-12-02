#!/usr/bin/env python3
"""
step2_openai_triz_utils.py

Shared helpers for Step 2 of the TRIZ review pipeline:
- extracting contradiction sentences from CSV
- clustering into themes (OpenAI)
- TRIZ mapping (technical vs physical)
- generating ideas + image prompts per theme
"""

import json

from typing import Any, Dict, List, Tuple  # already there

import pandas as pd
from openai import OpenAI

# Global OpenAI client – uses OPENAI_API_KEY (and optional OPENAI_ORGANIZATION)
client = OpenAI()


# ========= GENERIC CHAT → JSON HELPER =========

def call_openai_json(
    messages: List[Dict[str, str]],
    model: str,
    temperature: float = 0.2,
) -> Dict[str, Any]:
    """
    Call OpenAI chat API and return parsed JSON.
    We first try direct JSON; if that fails, we try to peel out the {...} block.
    """
    resp = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temperature,
    )
    text = resp.choices[0].message.content.strip()

    try:
        return json.loads(text)
    except Exception:
        first = text.find("{")
        last = text.rfind("}")
        if first == -1 or last == -1 or last <= first:
            raise ValueError(f"Model did not return JSON:\n{text}")
        jtxt = text[first:last + 1]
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


# ========= THEME DISCOVERY =========

def _build_theme_prompt(sentences: List[str]) -> List[Dict[str, str]]:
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


def discover_themes(sentences: List[str], model: str) -> Dict[str, Any]:
    if not sentences:
        raise ValueError("No contradiction sentences found.")

    print(f"[*] Discovering contradiction themes from {len(sentences)} sentences using OpenAI...")
    messages = _build_theme_prompt(sentences)
    data = call_openai_json(messages, model=model)

    if "themes" not in data or not isinstance(data["themes"], list):
        raise ValueError("OpenAI response missing 'themes' list.")

    print(f"[*] Discovered {len(data['themes'])} themes.")
    for t in data["themes"]:
        tid = t.get("id")
        name = t.get("name")
        members = t.get("member_indices", [])
        print(f"    - {tid}: {name} (items: {len(members)})")

    return data


def export_theme_counts_csv(themes: List[Dict[str, Any]], out_path: str) -> None:
    rows = []
    for t in themes:
        rows.append(
            {
                "theme_id": t.get("id", ""),
                "theme_name": t.get("name", ""),
                "n_items": len(t.get("member_indices", [])),
            }
        )
    if rows:
        pd.DataFrame(rows).to_csv(out_path, index=False)
        print(f"[*] Saved contradiction theme counts to {out_path}")


# ========= TRIZ MAPPING =========

def _build_triz_user_prompt(themes: List[Dict[str, Any]]) -> str:
    lines = []
    for t in themes:
        lines.append(f"- {t.get('id')}: {t.get('name')} – {t.get('description')}")
    theme_block = "\n".join(lines)

    json_schema = """{
  "themes": [
    {
      "theme_id": "C1",
      "original_name": "...",
      "original_description": "...",
      "primary_type": "technical | physical | mixed",
      "technical": {
        "improving_parameter": "string or null",
        "worsening_parameter": "string or null",
        "principle_numbers": [1, 10, 35],
        "principle_names": ["Segmentation", "Preliminary action", "Parameter changes"]
      },
      "physical": {
        "separation_types": ["Space", "Time"],
        "principle_numbers": [1, 2, 3],
        "principle_names": ["Segmentation", "Taking out", "Local quality"]
      }
    }
  ]
}"""

    prompt = f"""
We are working with TRIZ (Theory of Inventive Problem Solving).

You are given a set of high-level contradiction THEMES mined from customer reviews
for a car phone holder. Each theme is already phrased as a trade-off.

YOUR TASKS, FOR EACH THEME:

1) Decide whether it is best treated as:
   - a TECHNICAL contradiction (conflict between two different system parameters),
   - a PHYSICAL contradiction (the same parameter must be in opposite states), or
   - a MIXED case (both aspects are important).

2) For TECHNICAL or MIXED themes:
   - Choose ONE TRIZ "improving" parameter and ONE "worsening" parameter that best fit.
     Use the standard TRIZ list of 39 technical parameters.
   - Using the standard TRIZ contradiction matrix, select 3–4 recommended
     inventive principle NUMBERS between 1 and 40 for that parameter pair.
   - Also give the corresponding inventive principle NAMES.

3) For PHYSICAL or MIXED themes:
   - Decide which separation types apply: any subset of ["Space", "Time", "Condition", "Scale"].
   - For those separation types, choose 3–4 inventive principle NUMBERS (1..40)
     that are especially relevant, plus their NAMES.

Return a SINGLE JSON object with EXACTLY this shape (no extra top-level keys):

{json_schema}

Rules:
- If a theme is purely technical and you have no physical advice, set "physical": null.
- If it is purely physical, set "technical": null.
- If it is mixed, fill BOTH "technical" and "physical".
- principle_numbers must be integers between 1 and 40.
- principle_names must match those numbers.

Here are the themes:

{theme_block}
"""
    return prompt.strip()


def map_themes_to_triz(themes: List[Dict[str, Any]], model: str) -> Dict[str, Any]:
    system_prompt = (
        "You are an expert TRIZ consultant. You know the 39 technical parameters, "
        "the standard contradiction matrix, the 40 inventive principles, and the "
        "separation principles for physical contradictions. You ALWAYS follow the "
        "requested JSON schema."
    )

    user_prompt = _build_triz_user_prompt(themes)

    resp = client.chat.completions.create(
        model=model,
        temperature=0.0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )

    content = resp.choices[0].message.content
    data = json.loads(content)
    return data


def export_triz_csv(mapping: Dict[str, Any], out_path: str) -> None:
    themes = mapping.get("themes", [])
    rows = []

    for t in themes:
        theme_id = t.get("theme_id", "")
        name = t.get("original_name", "")
        primary_type = t.get("primary_type", "")

        tech = t.get("technical")
        phys = t.get("physical")

        if tech:
            imp = tech.get("improving_parameter") or ""
            wors = tech.get("worsening_parameter") or ""
            nums = tech.get("principle_numbers") or []
            names = tech.get("principle_names") or []
            tech_principles = "; ".join(f"{n} {nm}" for n, nm in zip(nums, names))
        else:
            imp = ""
            wors = ""
            tech_principles = ""

        if phys:
            sep_types = ", ".join(phys.get("separation_types") or [])
            p_nums = phys.get("principle_numbers") or []
            p_names = phys.get("principle_names") or []
            phys_principles = "; ".join(f"{n} {nm}" for n, nm in zip(p_nums, p_names))
        else:
            sep_types = ""
            phys_principles = ""

        rows.append(
            {
                "theme_id": theme_id,
                "theme_name": name,
                "primary_type": primary_type,
                "improving_parameter": imp,
                "worsening_parameter": wors,
                "technical_principles": tech_principles,
                "physical_separation_types": sep_types,
                "physical_principles": phys_principles,
            }
        )

    fieldnames = [
        "theme_id",
        "theme_name",
        "primary_type",
        "improving_parameter",
        "worsening_parameter",
        "technical_principles",
        "physical_separation_types",
        "physical_principles",
    ]

    df = pd.DataFrame(rows, columns=fieldnames)
    df.to_csv(out_path, index=False)
    print(f"[*] Saved TRIZ summary CSV to {out_path}")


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


def _build_ideas_prompt(
    theme: Dict[str, Any],
    sentences: List[str],
    meta: List[Dict[str, Any]],
    product_context: str,
    max_examples_per_theme: int,
    triz_info: Dict[str, Any] | None,
) -> List[Dict[str, str]]:
    tid = theme.get("id", "C?")
    tname = theme.get("name", "")
    tdesc = theme.get("description", "")
    member_indices = theme.get("member_indices", [])

    examples: List[str] = []
    for i in member_indices[:max_examples_per_theme]:
        if 0 <= i < len(sentences):
            examples.append(f"- {sentences[i]}")
    examples_block = "\n".join(examples) if examples else "No specific examples provided."

    # Build a human-readable TRIZ summary block
    if triz_info:
        lines = []
        primary_type = triz_info.get("primary_type", "")
        if primary_type:
            lines.append(f"Primary contradiction type: {primary_type}.")

        tech = triz_info.get("technical") or {}
        if tech:
            imp = tech.get("improving_parameter") or ""
            wors = tech.get("worsening_parameter") or ""
            t_nums = tech.get("principle_numbers") or []
            t_names = tech.get("principle_names") or []
            tech_pairs = ", ".join(f"{n} – {nm}" for n, nm in zip(t_nums, t_names))
            lines.append(
                f"Technical contradiction: improve '{imp}' while worsening '{wors}'. "
                f"Recommended technical TRIZ principles: {tech_pairs}."
            )

        phys = triz_info.get("physical") or {}
        if phys:
            sep_types = ", ".join(phys.get("separation_types") or [])
            p_nums = phys.get("principle_numbers") or []
            p_names = phys.get("principle_names") or []
            phys_pairs = ", ".join(f"{n} – {nm}" for n, nm in zip(p_nums, p_names))
            lines.append(
                f"Physical separation types: {sep_types}. "
                f"Recommended physical TRIZ principles: {phys_pairs}."
            )

        triz_block = "\n".join(lines)
    else:
        triz_block = (
            "No explicit TRIZ mapping was provided. Use any suitable TRIZ principles "
            "you know, and still list the principle numbers and names you used."
        )

    # NEW JSON template – each idea must say which principle(s) it uses
    json_template = """{
  "theme_id": "<theme id>",
  "ideas": [
    {
      "id": "ID1",
      "title": "...",
      "description": "...",
      "triz_principle_numbers": [1, 10],
      "triz_principle_names": ["Segmentation", "Preliminary action"],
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

TRIZ guidance for this theme (from a previous mapping step):
{triz_block}

YOUR TASK:

Generate 3–5 concrete design concepts that could resolve or improve this contradiction theme.

For each concept, you MUST:

- Ground the idea in 1–3 of the TRIZ principles listed above
  (technical and/or physical).
- Clearly apply those principles in the way the idea works.
- Return the principle numbers and names you used for that idea in the fields
  "triz_principle_numbers" and "triz_principle_names".

Output format (STRICT):

{json_template}

Rules:
- "triz_principle_numbers" must be a non-empty list of integers (1..40).
- "triz_principle_names" must be the same length as "triz_principle_numbers"
  and each name must correspond to that number.
- Use ONLY principles that you actually used to inspire the idea.
- Do NOT add any keys outside this schema.
- Do NOT add commentary or markdown.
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
    model: str,
    max_examples_per_theme: int = 10,
    triz_by_id: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    if not themes:
        raise ValueError("No themes to generate ideas for.")

    product_context = build_product_context(df)
    all_theme_payloads: List[Dict[str, Any]] = []

    for theme in themes:
        tid = theme.get("id", "C?")
        print(f"[*] Generating ideas for theme {tid} - {theme.get('name', '')} ...")

        member_indices = theme.get("member_indices", [])
        review_indices = sorted(
            {meta[i]["review_index"] for i in member_indices if 0 <= i < len(meta)}
        )

        theme_meta = {
            "name": theme.get("name", ""),
            "description": theme.get("description", ""),
            "review_indices": review_indices,
        }

        # pull TRIZ info for this theme from the mapping
        triz_info = triz_by_id.get(tid) if triz_by_id else None

        messages = _build_ideas_prompt(
            theme,
            sentences,
            meta,
            product_context,
            max_examples_per_theme,
            triz_info,
        )
        data = call_openai_json(messages, model=model)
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
