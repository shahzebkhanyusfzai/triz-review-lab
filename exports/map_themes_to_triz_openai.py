#!/usr/bin/env python3
import json
import csv
from typing import Any, Dict, List, Optional

from openai import OpenAI

# ---------- CONFIG ----------

THEMES_JSON = "contradiction_themes_openai.json"
TRIZ_MAPPING_JSON = "triz_mapping_openai.json"
TRIZ_MAPPING_CSV = "triz_mapping_summary_openai.csv"

OPENAI_MODEL = "gpt-5.1"   # make sure you have access to this model

client = OpenAI()


# ---------- HELPERS ----------

def load_themes() -> List[Dict[str, Any]]:
    """
    Load themes from contradiction_themes_openai.json and normalise structure.
    Expected format (from cluster_contradictions_openai.py):

    {
      "themes": [
        {
          "id": "C1",
          "name": "...",
          "description": "...",
          "member_indices": [...],
          ...
        },
        ...
      ]
    }
    """
    with open(THEMES_JSON, "r", encoding="utf-8") as f:
        data = json.load(f)

    raw = data.get("themes", [])
    themes = []
    for t in raw:
        themes.append(
            {
                "id": t.get("id") or t.get("theme_id"),
                "name": t.get("name", "").strip(),
                "description": t.get("description", "").strip(),
            }
        )
    return themes


def build_triz_user_prompt(themes: List[Dict[str, Any]]) -> str:
    """
    Build the big user prompt listing all themes.
    """
    lines = []
    for t in themes:
        lines.append(
            f"- {t['id']} | {t['name']}: {t['description']}"
        )
    theme_block = "\n".join(lines)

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
     Use the standard TRIZ list of 39 technical parameters
     (e.g. "Stability of the object's position", "Ease of operation",
     "Convenience of use", "Strength", "Weight of moving object", etc.).
   - Using the standard TRIZ contradiction matrix, select 3–4 recommended
     inventive principle NUMBERS between 1 and 40 for that parameter pair.
   - Also give the corresponding inventive principle NAMES
     (e.g. 1 Segmentation, 10 Preliminary action, 35 Parameter changes, ...).

3) For PHYSICAL or MIXED themes:
   - Decide which separation types apply: any subset of this list:
     ["Space", "Time", "Condition", "Scale"].
   - For those separation types, choose 3–4 inventive principle NUMBERS (1..40)
     that are especially relevant, plus their NAMES.

Use your OWN knowledge of:
- the TRIZ 39 technical parameters,
- the technical contradiction matrix, and
- the 40 inventive principles.

You do NOT need to see the matrix here; just rely on your training.

Return a SINGLE JSON object with EXACTLY this shape (no extra top-level keys):

{{
  "themes": [
    {{
      "theme_id": "C1",
      "original_name": "...",
      "original_description": "...",
      "primary_type": "technical | physical | mixed",
      "technical": {{
        "improving_parameter": "string or null",
        "worsening_parameter": "string or null",
        "principle_numbers": [1, 10, 35],
        "principle_names": ["Segmentation", "Preliminary action", "Parameter changes"]
      }},
      "physical": {{
        "separation_types": ["Space", "Time"],
        "principle_numbers": [1, 2, 3],
        "principle_names": ["Segmentation", "Taking out", "Local quality"]
      }}
    }}
  ]
}}

Rules:
- If a theme is purely technical and you have no physical advice, set "physical": null.
- If it is purely physical, set "technical": null.
- If it is mixed, fill BOTH "technical" and "physical".
- principle_numbers must ALWAYS be integers between 1 and 40.
- principle_names must match those numbers.

Now here are the THEMES:

{theme_block}
"""
    return prompt.strip()


def call_openai_triz_mapping(themes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Call GPT-5.1 with response_format=json_object so we get clean JSON back.
    """
    system_prompt = (
        "You are an expert TRIZ consultant. You know the 39 technical "
        "parameters, the standard technical contradiction matrix, the "
        "40 inventive principles, and the separation principles for "
        "physical contradictions. You ALWAYS follow the requested JSON schema."
    )

    user_prompt = build_triz_user_prompt(themes)

    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        temperature=0.0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )

    content = resp.choices[0].message.content
    # response_format=json_object guarantees valid JSON
    data = json.loads(content)
    return data


def write_mapping_json(mapping: Dict[str, Any]) -> None:
    with open(TRIZ_MAPPING_JSON, "w", encoding="utf-8") as f:
        json.dump(mapping, f, indent=2, ensure_ascii=False)
    print(f"[*] Saved TRIZ mapping JSON to {TRIZ_MAPPING_JSON}")


def write_mapping_csv(mapping: Dict[str, Any]) -> None:
    """
    Flatten the JSON into a CSV summary for quick inspection / charts.

    Columns:
    theme_id, theme_name, primary_type,
    improving_parameter, worsening_parameter,
    technical_principles, physical_separation_types, physical_principles
    """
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
            tech_principles = "; ".join(
                f"{n} {nm}" for n, nm in zip(nums, names)
            )
        else:
            imp = ""
            wors = ""
            tech_principles = ""

        if phys:
            sep_types = ", ".join(phys.get("separation_types") or [])
            p_nums = phys.get("principle_numbers") or []
            p_names = phys.get("principle_names") or []
            phys_principles = "; ".join(
                f"{n} {nm}" for n, nm in zip(p_nums, p_names)
            )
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

    with open(TRIZ_MAPPING_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"[*] Saved TRIZ summary CSV to {TRIZ_MAPPING_CSV}")


# ---------- MAIN ----------

def main() -> None:
    print(f"[*] Loading themes from {THEMES_JSON} ...")
    themes = load_themes()
    print(f"[*] Loaded {len(themes)} themes.")

    print("[*] Calling OpenAI GPT-5.1 for TRIZ mapping ...")
    mapping = call_openai_triz_mapping(themes)
    print("[*] Received TRIZ mapping from OpenAI.")

    write_mapping_json(mapping)
    write_mapping_csv(mapping)


if __name__ == "__main__":
    main()
