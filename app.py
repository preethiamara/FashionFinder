

import os
import uuid
import traceback

from flask import Flask, request, jsonify, render_template

import core

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 8 MB


def _allowed(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    if "image" not in request.files:
        return jsonify({"error": "No image uploaded."}), 400

    file = request.files["image"]
    if file.filename == "" or not _allowed(file.filename):
        return jsonify({"error": "Please upload a JPG, PNG, or WEBP image."}), 400

    ext = file.filename.rsplit(".", 1)[1].lower()
    saved_name = f"{uuid.uuid4().hex}.{ext}"
    saved_path = os.path.join(UPLOAD_DIR, saved_name)
    file.save(saved_path)

    budget_raw = request.form.get("budget", "").strip()
    budget = float(budget_raw) if budget_raw else None

    try:
        attributes = core.analyze_clothing_image(saved_path)
    except Exception as exc:
        traceback.print_exc()
        return jsonify({"error": f"Couldn't analyze the image: {exc}"}), 500

    search_phrase = attributes.get("search_phrase") or attributes.get("category", "clothing item")

    try:
        shopping_results = core.shopping_search(search_phrase, max_price=budget)
    except Exception as exc:
        traceback.print_exc()
        shopping_results = []
        search_error = f"Google Shopping: {exc}"
    else:
        search_error = None

    try:
        amazon_results = core.amazon_search(search_phrase, max_price=budget)
    except Exception as exc:
        traceback.print_exc()
        amazon_results = []
        amazon_error = f"Amazon: {exc}"
    else:
        amazon_error = None

    results = shopping_results + amazon_results
    results.sort(
        key=lambda r: (core.price_to_float(r.get("price")) is None, core.price_to_float(r.get("price")) or 0)
    )
    errors = [e for e in (search_error, amazon_error) if e]
    search_error = " | ".join(errors) if errors else None

    return jsonify(
        {
            "attributes": attributes,
            "search_phrase": search_phrase,
            "results": results,
            "search_error": search_error,
        }
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
