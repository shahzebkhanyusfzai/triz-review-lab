import threading
import time
import uuid
import json
import os
from datetime import datetime
import pandas as pd  # <-- add at top of file if not already there
from flask import Flask, render_template, request, jsonify, abort
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
load_dotenv()
import base64   # <--- NEW
from openai import OpenAI   # <--- NEW
from flask import Flask, render_template, request, jsonify, abort, send_from_directory
from backend.scraping.category_map import CATEGORY_URLS
from backend.scraping.amazon_scraper import run_category_scrape
from exports.step2_combined_analysis_triz import run_step2_for_csv

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXPORTS_DIR = os.path.join(BASE_DIR, "exports")
GENERATED_IMAGES_DIR = os.path.join(EXPORTS_DIR, "generated_images")
os.makedirs(GENERATED_IMAGES_DIR, exist_ok=True)

openai_client = OpenAI()  # uses OPENAI_API_KEY from .env


CATEGORIES = list(CATEGORY_URLS.keys())

# ---- Category list (from your screenshot) ----
CATEGORIES = [
    "Any Department",
    "Amazon Devices & Accessories",
    "Amazon Renewed",
    "Appliances",
    "Apps & Games",
    "Arts, Crafts & Sewing",
    "Audible Books & Originals",
    "Automotive",
    "Baby",
    "Beauty & Personal Care",
    "Books",
    "Camera & Photo Products",
    "CDs & Vinyl",
    "Cell Phones & Accessories",
    "Clothing, Shoes & Jewelry",
    "Collectible Coins",
    "Computers & Accessories",
    "Digital Educational Resources",
    "Digital Music",
    "Electronics",
    "Entertainment Collectibles",
    "Gift Cards",
    "Grocery & Gourmet Food",
    "Handmade Products",
    "Health & Household",
    "Home & Kitchen",
    "Industrial & Scientific",
    "Kindle Store",
    "Kitchen & Dining",
    "Movies & TV",
    "Musical Instruments",
    "Office Products",
    "Patio, Lawn & Garden",
    "Pet Supplies",
    "Software",
    "Sports & Outdoors",
    "Sports Collectibles",
    "Tools & Home Improvement",
    "Toys & Games",
    "Unique Finds",
    "Video Games",
]

# ---- In-memory job storage just for demo ----
# job_id -> dict(status, current, total, message, output_path, project_id, redirect_url)
jobs = {}
step2_jobs = {}
# === Image generation config (Step 3) ===
IMAGE_MODEL = "gpt-image-1"
IMAGE_SIZE = "1024x1024"

# ---------- Project helpers ----------
STEP2_SUFFIXES = [
    "_with_analysis.csv",
    "_topic_counts.csv",
    "_problem_category_counts.csv",
    "_contradiction_category_counts.csv",
    "_contradiction_theme_counts_openai.csv",
    "_triz_mapping_openai.csv",
    "_triz_mapping_summary_openai.csv",
]

def is_source_csv(fname: str) -> bool:
    if not fname.endswith(".csv"):
        return False
    if not fname.startswith("reviews_"):
        return False
    for suf in STEP2_SUFFIXES:
        if fname.endswith(suf):
            return False
    return True


def list_projects():
    projects = []
    if not os.path.exists(EXPORTS_DIR):
        return projects

    for fname in os.listdir(EXPORTS_DIR):
        if not is_source_csv(fname):
            continue

        full_path = os.path.join(EXPORTS_DIR, fname)
        try:
            stat = os.stat(full_path)
        except OSError:
            continue

        project_id = os.path.splitext(fname)[0]
        created_ts = stat.st_mtime
        created_at = datetime.fromtimestamp(created_ts).strftime("%Y-%m-%d %H:%M")

        parts = project_id.split("_")
        label = "Project"
        if len(parts) >= 3:
            category_parts = parts[1:-2]
            if category_parts:
                label = " ".join(category_parts).replace("-", " ").replace("_", " ").title()

        projects.append(
            {
                "id": project_id,
                "file_name": fname,
                "label": label,
                "created_at": created_at,
                "created_ts": created_ts,
            }
        )

    projects.sort(key=lambda p: p["created_ts"], reverse=True)
    return projects



def get_project(project_id: str):
    for p in list_projects():
        if p["id"] == project_id:
            return p
    return None


def step2_job(project_id: str, csv_path: str):
    """
    Background worker that runs the combined Step 2 TRIZ pipeline
    for a single project CSV.
    """
    # initial state
    step2_jobs[project_id] = {
        "status": "running",
        "message": f"Step 2 is running for {os.path.basename(csv_path)}...",
        "result": None,
    }

    try:
        # This is your big pipeline in exports/step2_combined_analysis_triz.py
        result = run_step2_for_csv(csv_path)

        step2_jobs[project_id]["status"] = "completed"
        step2_jobs[project_id]["message"] = "Step 2 finished successfully."
        step2_jobs[project_id]["result"] = result  # paths to output files
    except Exception as e:
        step2_jobs[project_id]["status"] = "error"
        step2_jobs[project_id]["message"] = f"Error while running Step 2: {e}"


# ---------- Background scraper job ----------

def scraper_job(job_id: str, subcategory_url: str, max_reviews: int):
    """Background worker that runs the Selenium-based scrape.

    `max_reviews` is a global cap on how many individual reviews we collect
    across all listings.
    """
    jobs[job_id] = {
        "status": "running",
        "current": 0,
        "total": max_reviews,
        "message": (
            f"Starting scrape for '{subcategory_url}' "
            f"(up to {max_reviews} reviews)..."
        ),
        "output_path": None,
        "project_id": None,
        "redirect_url": None,
    }

    exports_dir = EXPORTS_DIR

    def progress_callback(stage: str, current: int, total: int, message: str):
        jobs[job_id]["current"] = min(current, total)
        jobs[job_id]["total"] = total
        jobs[job_id]["message"] = message

    try:
        output_path = run_category_scrape(
            category="Custom",
            max_listings=max_reviews,  # interpreted as max_reviews inside
            exports_dir=exports_dir,
            progress_callback=progress_callback,
            start_url=subcategory_url,
        )

        # Derive project id from output filename
        output_basename = os.path.basename(output_path)
        project_id = os.path.splitext(output_basename)[0]
        redirect_url = f"/project/{project_id}"

        jobs[job_id]["status"] = "completed"
        jobs[job_id]["output_path"] = output_path
        jobs[job_id]["project_id"] = project_id
        jobs[job_id]["redirect_url"] = redirect_url
        jobs[job_id]["message"] = f"Done! Data saved to {output_path}"

    except Exception as e:
        jobs[job_id]["status"] = "error"
        jobs[job_id]["message"] = f"Error: {e}"


def build_full_prompt_for_idea(theme_payload: dict, idea: dict) -> str:
    """
    Build a richer prompt using the idea's image_prompt, plus title and theme name,
    similar to your standalone testing script.
    """
    image_prompt = (idea.get("image_prompt") or "").strip()
    title = (idea.get("title") or "").strip()

    # Try to get a human-readable theme name
    theme_name = (
        theme_payload.get("theme_meta", {}).get("name")
        or theme_payload.get("name")
        or theme_payload.get("theme_name")
        or theme_payload.get("theme_id")
        or ""
    )

    extra_style = (
        "High-quality concept render suitable for an Amazon listing, "
        "clean lighting, no text, neutral background."
    )

    parts = [
        image_prompt,
        "",
        f"Design concept title: {title}." if title else "",
        f"Customer contradiction theme: {theme_name}." if theme_name else "",
        extra_style,
    ]
    # Filter out empty strings and join with newlines
    return "\n".join([p for p in parts if p])


def generate_image_bytes(prompt: str) -> bytes:
    """
    Call OpenAI Image API and return raw PNG bytes.
    """
    resp = openai_client.images.generate(
        model=IMAGE_MODEL,
        prompt=prompt,
        n=1,
        size=IMAGE_SIZE,
    )
    b64 = resp.data[0].b64_json
    return base64.b64decode(b64)


# ---------- Routes ----------

@app.route("/")
def home():
    """Home page: list all saved projects."""
    projects = list_projects()
    return render_template("home.html", projects=projects)


@app.route("/project/new")
def new_project():
    """Step 1 UI – scrape or upload CSV to create a project."""
    return render_template("index.html")

@app.route("/project/<project_id>")
def view_project(project_id):
    project = get_project(project_id)
    if not project:
        abort(404)

    base_name = os.path.splitext(project["file_name"])[0]

    step2_csv = os.path.join(EXPORTS_DIR, f"{base_name}_with_analysis.csv")
    topic_counts = os.path.join(EXPORTS_DIR, f"{base_name}_topic_counts.csv")
    theme_ideas = os.path.join(EXPORTS_DIR, f"{base_name}_theme_ideas_and_prompts_openai.json")

    has_step2 = os.path.exists(step2_csv) and os.path.exists(topic_counts)
    has_step3 = os.path.exists(theme_ideas)

    return render_template(
        "project_step2_placeholder.html",
        project=project,
        has_step2=has_step2,
        has_step3=has_step3,
    )

@app.route("/project/<project_id>/step3")
def view_project_step3(project_id):
    """
    Step 3 page – show OpenAI contradiction themes for this project
    with TRIZ mapping + ideas + full image prompts.
    """
    project = get_project(project_id)
    if not project:
        abort(404)

    base_name = os.path.splitext(project["file_name"])[0]
    base_dir = EXPORTS_DIR

    themes_path = os.path.join(
        base_dir, f"{base_name}_contradiction_themes_openai.json"
    )
    ideas_path = os.path.join(
        base_dir, f"{base_name}_theme_ideas_and_prompts_openai.json"
    )
    triz_path = os.path.join(
        base_dir, f"{base_name}_triz_mapping_openai.json"
    )

    theme_cards = []
    themes_basic = []
    load_error = None

    # ---- Preferred: rich view with ideas + TRIZ mapping ----
    if os.path.exists(ideas_path):
        try:
            with open(ideas_path, "r", encoding="utf-8") as f:
                ideas_payload = json.load(f)
            idea_themes = ideas_payload.get("themes", [])
        except Exception as e:
            load_error = f"Failed to load ideas JSON: {e}"
            idea_themes = []

        # Build TRIZ lookup: theme_id -> mapping
        triz_by_id = {}
        if os.path.exists(triz_path):
            try:
                with open(triz_path, "r", encoding="utf-8") as f:
                    triz_data = json.load(f)
                for t in triz_data.get("themes", []):
                    tid = t.get("theme_id")
                    if tid:
                        triz_by_id[tid] = t
            except Exception as e:
                # Not fatal – we just won't show TRIZ headers
                print(f"[Step3] Failed to load TRIZ mapping JSON: {e}")

        # Merge: theme_meta (from clustering) + TRIZ mapping + ideas
        for payload in idea_themes:
            tid = payload.get("theme_id")
            if not tid:
                continue

            meta = payload.get("theme_meta") or {}
            raw_ideas = payload.get("ideas", [])

            # ---- TRIZ mapping for this theme ----
            triz_info = triz_by_id.get(tid) or {}
            primary_type = triz_info.get("primary_type", "")

            # Prefer TRIZ "original" name/description if present
            display_name = (
                triz_info.get("original_name")
                or meta.get("name")
                or ""
            )
            display_description = (
                triz_info.get("original_description")
                or meta.get("description")
                or ""
            )

            tech = triz_info.get("technical") or {}
            tech_pairs = [
                {"number": n, "name": nm}
                for n, nm in zip(
                    tech.get("principle_numbers") or [],
                    tech.get("principle_names") or [],
                )
            ]
            tech_block = None
            if tech:
                tech_block = {
                    "improving_parameter": tech.get("improving_parameter") or "",
                    "worsening_parameter": tech.get("worsening_parameter") or "",
                    "principles": tech_pairs,
                }

            phys = triz_info.get("physical") or {}
            phys_pairs = [
                {"number": n, "name": nm}
                for n, nm in zip(
                    phys.get("principle_numbers") or [],
                    phys.get("principle_names") or [],
                )
            ]
            phys_block = None
            if phys:
                phys_block = {
                    "separation_types": phys.get("separation_types") or [],
                    "principles": phys_pairs,
                }

            # ---- Normalise idea objects for the template ----
            ideas = []
            for idx, idea in enumerate(raw_ideas):
                principle_pairs = [
                    {"number": n, "name": nm}
                    for n, nm in zip(
                        idea.get("triz_principle_numbers") or [],
                        idea.get("triz_principle_names") or [],
                    )
                ]

                # Look for previously generated image
                image_filename = f"{base_name}_{tid}_idea{idx + 1}.png"
                image_path = os.path.join(GENERATED_IMAGES_DIR, image_filename)
                image_url = None
                if os.path.exists(image_path):
                    image_url = f"/generated-images/{image_filename}"

                ideas.append(
                    {
                        "id": idea.get("id", ""),
                        "title": idea.get("title", ""),
                        "description": idea.get("description", ""),
                        "image_prompt": idea.get("image_prompt", ""),
                        "principles": principle_pairs,
                        "image_url": image_url,
                    }
                )

            theme_cards.append(
                {
                    "id": tid,                              # e.g. C1
                    "name": display_name,                   # "Suction Stability vs Adjustability"
                    "description": display_description,     # full theme description
                    "primary_type": primary_type,           # technical / physical / mixed
                    "technical": tech_block,                # improving/worsening + principles[]
                    "physical": phys_block,                 # separation_types + principles[]
                    "ideas": ideas,                         # list of ideas with TRIZ principles + prompt
                }
            )

    # ---- Fallback: old simple theme list if no rich data ----
    if not theme_cards:
        if os.path.exists(themes_path):
            try:
                with open(themes_path, "r", encoding="utf-8") as f:
                    theme_data = json.load(f)
                themes_basic = theme_data.get("themes", [])
            except Exception as e:
                load_error = f"Failed to load themes JSON: {e}"
        else:
            load_error = (
                "No OpenAI contradiction themes found for this project. "
                "Please run Step 2 first so the themes + ideas files are generated."
            )

    return render_template(
        "project_step3.html",
        project=project,
        theme_cards=theme_cards,
        themes=themes_basic,
        load_error=load_error,
    )

@app.route("/generated-images/<path:filename>")
def serve_generated_image(filename):
    """
    Serve images that were generated from Step 3 prompts.
    """
    return send_from_directory(GENERATED_IMAGES_DIR, filename)


@app.route("/api/projects/<project_id>/generate-image", methods=["POST"])
def generate_image_for_idea(project_id):
    """
    Generate an image for either:
      - a stored idea (theme_id + idea_index), using its image_prompt
        unless an override 'prompt' is provided, OR
      - an ad-hoc / merged idea when only 'prompt' is sent.

    Returns JSON: {status, image_url, filename}.
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    data = request.get_json() or {}
    theme_id = (data.get("theme_id") or "").strip()
    idea_index = data.get("idea_index")
    override_prompt = (data.get("prompt") or "").strip()

    base_name = os.path.splitext(project["file_name"])[0]

    prompt = None
    idea_idx_int = None

    # Case 1: prompt-only call (merged / ad-hoc idea)
    if override_prompt and (not theme_id or idea_index is None):
        prompt = override_prompt

    # Case 2: look up an existing idea in the JSON (with optional override)
    else:
        if not theme_id or idea_index is None:
            return jsonify(
                {
                    "error": (
                        "Either send 'prompt' by itself, or provide "
                        "'theme_id' and 'idea_index'."
                    )
                }
            ), 400

        try:
            idea_idx_int = int(idea_index)
        except (TypeError, ValueError):
            return jsonify({"error": "idea_index must be an integer"}), 400

        ideas_path = os.path.join(
            EXPORTS_DIR, f"{base_name}_theme_ideas_and_prompts_openai.json"
        )
        if not os.path.exists(ideas_path):
            return jsonify(
                {"error": "Theme ideas JSON not found for this project."}
            ), 400

        try:
            with open(ideas_path, "r", encoding="utf-8") as f:
                ideas_payload = json.load(f)
        except Exception as e:
            return jsonify({"error": f"Failed to read ideas JSON: {e}"}), 500

        theme_payload = None
        for t in ideas_payload.get("themes", []):
            if t.get("theme_id") == theme_id:
                theme_payload = t
                break

        if not theme_payload:
            return jsonify({"error": f"No theme found with id {theme_id}"}), 404

        ideas = theme_payload.get("ideas", [])
        if idea_idx_int < 0 or idea_idx_int >= len(ideas):
            return jsonify({"error": "idea_index out of range"}), 400

        # If user edited the prompt, use that; otherwise use stored prompt
        prompt = override_prompt or (ideas[idea_idx_int].get("image_prompt") or "")

    if not prompt:
        return jsonify({"error": "No image prompt provided."}), 400

    if not os.getenv("OPENAI_API_KEY"):
        return jsonify(
            {"error": "OPENAI_API_KEY is not configured on the server."}
        ), 500

    try:
        resp = openai_client.images.generate(
            model="gpt-image-1",
            prompt=prompt,
            size="1024x1024",
        )
        img_b64 = resp.data[0].b64_json
        img_bytes = base64.b64decode(img_b64)
    except Exception as e:
        return jsonify({"error": f"OpenAI image generation failed: {e}"}), 500

    os.makedirs(GENERATED_IMAGES_DIR, exist_ok=True)

    # Stored ideas keep deterministic filenames; merged ones get a timestamped name
    if theme_id and idea_idx_int is not None:
        filename = f"{base_name}_{theme_id}_idea{idea_idx_int + 1}.png"
    else:
        filename = f"{base_name}_merged_{int(time.time())}.png"

    out_path = os.path.join(GENERATED_IMAGES_DIR, filename)
    with open(out_path, "wb") as f:
        f.write(img_bytes)

    image_url = f"/generated-images/{filename}"

    return jsonify(
        {"status": "ok", "image_url": image_url, "filename": filename}
    )


@app.route("/api/projects/<project_id>/merge-ideas", methods=["POST"])
def merge_ideas_for_project(project_id):
    """
    Combine multiple selected ideas into a single, improved idea using OpenAI.

    Expected body:
      {
        "selections": [
          {"theme_id": "C1", "idea_index": 0},
          {"theme_id": "C2", "idea_index": 1}
        ]
      }

    Returns:
      { "status": "ok",
        "idea": { "id", "title", "description", "image_prompt" }
      }
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    if not os.getenv("OPENAI_API_KEY"):
        return jsonify(
            {"error": "OPENAI_API_KEY is not configured on the server."}
        ), 500

    data = request.get_json() or {}
    selections = data.get("selections") or []
    if not selections:
        return jsonify({"error": "No ideas selected."}), 400

    base_name = os.path.splitext(project["file_name"])[0]
    ideas_path = os.path.join(
        EXPORTS_DIR, f"{base_name}_theme_ideas_and_prompts_openai.json"
    )
    if not os.path.exists(ideas_path):
        return jsonify(
            {"error": "Theme ideas JSON not found for this project."}
        ), 400

    try:
        with open(ideas_path, "r", encoding="utf-8") as f:
            ideas_payload = json.load(f)
    except Exception as e:
        return jsonify({"error": f"Failed to read ideas JSON: {e}"}), 500

    themes_by_id = {t.get("theme_id"): t for t in ideas_payload.get("themes", [])}

    selected_ideas = []
    for sel in selections:
        theme_id = (sel.get("theme_id") or "").strip()
        idx = sel.get("idea_index")
        if not theme_id or idx is None:
            continue
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            continue

        theme = themes_by_id.get(theme_id)
        if not theme:
            continue

        ideas = theme.get("ideas") or []
        if idx < 0 or idx >= len(ideas):
            continue

        idea = ideas[idx]
        meta = theme.get("theme_meta") or {}

        selected_ideas.append(
            {
                "theme_id": theme_id,
                "theme_name": meta.get("name") or theme.get("name") or "",
                "theme_description": meta.get("description")
                or theme.get("description")
                or "",
                "idea_id": idea.get("id") or "",
                "title": idea.get("title") or "",
                "description": idea.get("description") or "",
                "image_prompt": idea.get("image_prompt") or "",
            }
        )

    if not selected_ideas:
        return jsonify(
            {"error": "Could not resolve any of the selected ideas in JSON."}
        ), 400

    system_msg = (
        "You are a senior industrial designer and TRIZ practitioner. "
        "You are given several existing product concepts that solve similar user problems. "
        "Combine them into ONE improved, coherent product idea that keeps the same context "
        "and solves the same contradictions, but simplifies overlapping features."
    )

    user_payload = {
        "instruction": (
            "Based on the list of selected ideas, produce ONE improved combined idea. "
            "Stay within the same product category and problem space. "
            "Return JSON with fields: "
            "`id` (short code like 'Merged-1'), "
            "`title` (one-line concept name), "
            "`description` (2–4 paragraphs of plain text), "
            "`image_prompt` (detailed illustration prompt, no text overlays)."
        ),
        "selected_ideas": selected_ideas,
    }

    try:
        completion = openai_client.chat.completions.create(
            model="gpt-4.1-mini",
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_msg},
                {
                    "role": "user",
                    "content": json.dumps(
                        user_payload, ensure_ascii=False, indent=2
                    ),
                },
            ],
        )
        raw = completion.choices[0].message.content
        combined = json.loads(raw)
    except Exception as e:
        return jsonify({"error": f"OpenAI merge call failed: {e}"}), 500

    idea = combined.get("idea", combined)
    merged_idea = {
        "id": idea.get("id") or "Merged-1",
        "title": idea.get("title") or "Merged idea",
        "description": idea.get("description") or "",
        "image_prompt": idea.get("image_prompt") or "",
    }

    return jsonify({"status": "ok", "idea": merged_idea})



@app.route("/api/start-scrape", methods=["POST"])
def start_scrape():
    data = request.get_json() or {}
    subcategory_url = (data.get("subcategory_url") or "").strip()
    max_reviews = int(data.get("max_reviews") or 0)

    if not subcategory_url or max_reviews <= 0:
        return jsonify(
            {"error": "Subcategory URL and max reviews are required."}
        ), 400

    job_id = str(uuid.uuid4())

    thread = threading.Thread(
        target=scraper_job,
        args=(job_id, subcategory_url, max_reviews),
        daemon=True,
    )
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/progress/<job_id>", methods=["GET"])
def get_progress(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Unknown job id"}), 404

    total = job.get("total") or 1
    percent = int((job.get("current", 0) / total) * 100)

    return jsonify(
        {
            "status": job["status"],
            "current": job["current"],
            "total": job["total"],
            "percent": percent,
            "message": job["message"],
            "output_path": job["output_path"],
            "project_id": job.get("project_id"),
            "redirect_url": job.get("redirect_url"),
        }
    )


@app.route("/api/upload-csv", methods=["POST"])
def upload_csv():
    """
    Upload an already-scraped CSV and turn it into a new project.

    Returns:
      { status, project_id, redirect_url }
    """
    file = request.files.get("file")
    if not file or file.filename == "":
        return jsonify({"error": "No file uploaded"}), 400

    os.makedirs(EXPORTS_DIR, exist_ok=True)

    base_name = os.path.splitext(file.filename)[0]
    safe_base = secure_filename(base_name) or "uploaded"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"reviews_{safe_base}_{timestamp}.csv"

    dest_path = os.path.join(EXPORTS_DIR, filename)
    file.save(dest_path)

    project_id = os.path.splitext(filename)[0]
    return jsonify(
        {
            "status": "ok",
            "project_id": project_id,
            "redirect_url": f"/project/{project_id}",
        }
    )


@app.route("/api/projects/<project_id>", methods=["DELETE"])
def delete_project(project_id):
    """
    Delete project = delete its CSV file.
    (Later we can also clean up step2/step3 outputs with same base name.)
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    file_path = os.path.join(EXPORTS_DIR, project["file_name"])
    try:
        os.remove(file_path)
    except OSError as e:
        return jsonify({"error": f"Failed to delete file: {e}"}), 500

    return jsonify({"status": "ok"})


# ---------- Step 2: run / upload analysis (placeholder) ----------

@app.route("/api/projects/<project_id>/run-step2", methods=["POST"])
def run_step2(project_id):
    """
    Start Step 2 analysis for this project in the background.
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    csv_path = os.path.join(EXPORTS_DIR, project["file_name"])
    if not os.path.exists(csv_path):
        return jsonify({"error": "Source CSV not found on server."}), 400

    # If it's already running, just return current status
    existing = step2_jobs.get(project_id)
    if existing and existing.get("status") == "running":
        return jsonify(
            {
                "status": "running",
                "message": existing.get(
                    "message",
                    "Step 2 is already running for this project.",
                ),
            }
        )

    # Start background job
    thread = threading.Thread(
        target=step2_job,
        args=(project_id, csv_path),
        daemon=True,
    )
    thread.start()

    return jsonify(
        {
            "status": "started",
            "message": "Step 2 analysis started...",
        }
    )

@app.route("/api/projects/<project_id>/step2-status", methods=["GET"])
def get_step2_status(project_id):
    """
    Return the current Step 2 job status for this project.
    """
    job = step2_jobs.get(project_id)
    if not job:
        # not started yet
        return jsonify(
            {
                "status": "idle",
                "message": "Step 2 has not been started for this project yet.",
            }
        )

    return jsonify(job)


def _load_counts_csv(path, label_col, count_col, label_prefix=None):
    """
    Helper: read a simple 2-column CSV and turn it into {labels, counts}.
    Returns None if file does not exist.
    """
    if not os.path.exists(path):
        return None

    df = pd.read_csv(path)
    if label_col not in df.columns or count_col not in df.columns:
        # fallback: use first two columns generically
        df = df.iloc[:, :2]
        df.columns = ["label", "count"]
        label_col, count_col = "label", "count"

    labels = df[label_col].fillna("Unknown").astype(str).tolist()
    counts = df[count_col].fillna(0).astype(int).tolist()

    if label_prefix:
        labels = [f"{label_prefix}{lbl}" for lbl in labels]

    return {"labels": labels, "counts": counts}


@app.route("/api/projects/<project_id>/step2-data", methods=["GET"])
def get_step2_data(project_id):
    """
    Return the per-project analysis data for charts:
      - topic counts
      - problem category counts
      - contradiction category counts
      - OpenAI contradiction theme counts
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    base_name = os.path.splitext(project["file_name"])[0]
    base_dir = EXPORTS_DIR

    topic_path = os.path.join(base_dir, f"{base_name}_topic_counts.csv")
    problem_path = os.path.join(base_dir, f"{base_name}_problem_category_counts.csv")
    contr_path = os.path.join(base_dir, f"{base_name}_contradiction_category_counts.csv")
    theme_counts_path = os.path.join(
        base_dir, f"{base_name}_contradiction_theme_counts_openai.csv"
    )

    topic_counts = _load_counts_csv(topic_path, "topic_category", "count")
    problem_counts = _load_counts_csv(problem_path, "problem_category", "count")
    contr_counts = _load_counts_csv(contr_path, "contradiction_category", "count")

    # Theme counts: we want "C1 – name" labels
    if os.path.exists(theme_counts_path):
        df_theme = pd.read_csv(theme_counts_path)
        ids = df_theme["theme_id"].fillna("").astype(str)
        names = df_theme["theme_name"].fillna("").astype(str)
        labels = (ids + " – " + names).str.strip(" –").tolist()
        counts = df_theme["n_items"].fillna(0).astype(int).tolist()
        theme_counts = {"labels": labels, "counts": counts}
    else:
        theme_counts = None

    return jsonify(
        {
            "topic_counts": topic_counts,
            "problem_category_counts": problem_counts,
            "contradiction_category_counts": contr_counts,
            "openai_theme_counts": theme_counts,
        }
    )


@app.route("/api/projects/<project_id>/upload-step2", methods=["POST"])
def upload_step2(project_id):
    """
    Upload an already-generated *analysed* reviews CSV for this project.

    Expected file: something like reviews_..._with_analysis.csv
    We store it as "<project_base>_with_analysis.csv" so that
    step2_combined_analysis_triz will detect it and skip the LLaMA pass.
    """
    project = get_project(project_id)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    file = request.files.get("file")
    if not file or file.filename == "":
        return jsonify({"error": "No file uploaded"}), 400

    os.makedirs(EXPORTS_DIR, exist_ok=True)

    # Base name of the original Step 1 CSV, e.g.
    #   file_name = "reviews_cell_phone_mounts_20251124_145058.csv"
    #   base_name = "reviews_cell_phone_mounts_20251124_145058"
    base_name = os.path.splitext(project["file_name"])[0]

    # We ALWAYS store the uploaded analysed file as:
    #   "<base_name>_with_analysis.csv"
    filename = f"{base_name}_with_analysis.csv"
    dest_path = os.path.join(EXPORTS_DIR, filename)

    # Save uploaded file (we assume it already contains topic_category,
    # problem_categories, contradictions, etc.)
    file.save(dest_path)

    # If there was an old Step 2 job result, clear it – the source changed.
    step2_jobs.pop(project_id, None)

    return jsonify(
        {
            "status": "ok",
            "message": (
                "Analysed reviews CSV uploaded. "
                "You can now click 'Run Step 2' to run the OpenAI/TRIZ part only."
            ),
            "step2_file_name": filename,
        }
    )


if __name__ == "__main__":
    # For dev only
    app.run(host="127.0.0.1", port=5000, debug=True, use_reloader=False)
