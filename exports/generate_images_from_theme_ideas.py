#!/usr/bin/env python3
import os
import json
import base64
from typing import List, Optional

from openai import OpenAI

# === CONFIG ===
THEME_IDEAS_JSON = "theme_ideas_and_prompts_openai.json"
OUTPUT_DIR = "generated_images"

IMAGE_MODEL = "gpt-image-1"
IMAGE_SIZE = "1024x1024"
N_IMAGES_PER_IDEA = 1      # keep as 1

# Render ONLY 5 themes (C1–C5), one idea each
THEMES_TO_RENDER: Optional[List[str]] = ["C1"]
MAX_IDEAS_PER_THEME: Optional[int] = 1

# === INIT CLIENT ===
client = OpenAI()  # uses OPENAI_API_KEY env var


def ensure_output_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def load_theme_ideas(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "themes" not in data:
        raise ValueError("theme_ideas JSON must have top-level key 'themes'.")
    return data


def iter_ideas(data: dict):
    """
    Yields (theme, idea) pairs, respecting THEMES_TO_RENDER and MAX_IDEAS_PER_THEME.
    """
    for theme in data["themes"]:
        theme_id = theme.get("theme_id") or theme.get("id")
        if THEMES_TO_RENDER and theme_id not in THEMES_TO_RENDER:
            continue

        ideas = theme.get("ideas", [])
        for idx, idea in enumerate(ideas):
            if MAX_IDEAS_PER_THEME is not None and idx >= MAX_IDEAS_PER_THEME:
                break
            yield theme, idea


def build_full_prompt(theme: dict, idea: dict) -> str:
    """
    For now we simply use the idea's image_prompt, plus a tiny style hint.
    You can tweak this later.
    """
    image_prompt = (idea.get("image_prompt") or "").strip()
    title = idea.get("title", "").strip()
    theme_name = theme.get("theme_meta", {}).get("name", theme.get("name", ""))

    extra_style = (
        "High-quality concept render suitable for an Amazon listing, "
        "clean lighting, no text, neutral background."
    )

    # Keep it simple and deterministic
    parts = [
        image_prompt,
        "",
        f"Design concept title: {title}.",
        f"Customer contradiction theme: {theme_name}.",
        extra_style,
    ]
    return "\n".join([p for p in parts if p])


def generate_image(prompt: str) -> bytes:
    """
    Calls OpenAI Image API and returns raw image bytes (PNG by default).
    """
    result = client.images.generate(
        model=IMAGE_MODEL,
        prompt=prompt,
        n=1,
        size=IMAGE_SIZE,
        # You can also set quality="low" / "medium" / "high" once you're sure
        # quality="medium",
    )
    b64 = result.data[0].b64_json
    return base64.b64decode(b64)


def main():
    print(f"[*] Loading theme ideas from {THEME_IDEAS_JSON} ...")
    data = load_theme_ideas(THEME_IDEAS_JSON)
    ensure_output_dir(OUTPUT_DIR)

    count = 0
    for theme, idea in iter_ideas(data):
        theme_id = theme.get("theme_id") or theme.get("id")
        idea_id = idea.get("id", f"idea{count+1}")

        full_prompt = build_full_prompt(theme, idea)
        print(f"[*] Generating image for {theme_id} / {idea_id} ...")

        try:
            img_bytes = generate_image(full_prompt)
        except Exception as e:
            print(f"!!! Failed to generate image for {theme_id} / {idea_id}: {e}")
            continue

        filename = f"{theme_id}_{idea_id}.png"
        out_path = os.path.join(OUTPUT_DIR, filename)
        with open(out_path, "wb") as f:
            f.write(img_bytes)

        print(f"    -> saved {out_path}")
        count += 1

        # if you want multiple variants per idea:
        for i in range(1, N_IMAGES_PER_IDEA):
            try:
                img_bytes = generate_image(full_prompt)
            except Exception as e:
                print(f"!!! Variant {i+1} failed for {theme_id}/{idea_id}: {e}")
                break
            variant_name = f"{theme_id}_{idea_id}_v{i+1}.png"
            variant_path = os.path.join(OUTPUT_DIR, variant_name)
            with open(variant_path, "wb") as f:
                f.write(img_bytes)
            print(f"    -> saved {variant_path}")

    print(f"[*] Done. Generated {count} base images.")


if __name__ == "__main__":
    main()
