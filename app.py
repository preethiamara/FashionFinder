

import json
import os
import time
import uuid
import traceback

from flask import Flask, Response, request, jsonify, render_template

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


@app.route("/regions")
def regions():
    return jsonify(
        {code: {"name": r["name"], "currency": r["currency"]} for code, r in core.REGIONS.items()}
    )


@app.route("/catalog/stats")
def catalog_stats():
    import catalog

    stores = [s for s in catalog.stats() if s["status"] == "ok"]
    return jsonify(
        {"stores": len(stores), "products": sum(s["product_count"] or 0 for s in stores)}
    )


@app.route("/analyze", methods=["POST"])
def analyze():
    started = time.perf_counter()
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
    try:
        budget = float(budget_raw) if budget_raw else None
    except ValueError:
        return jsonify({"error": "Budget must be a number."}), 400
    region = request.form.get("region", core.DEFAULT_REGION)

    core.load_keys()
    try:
        attributes = core.analyze_clothing_image(saved_path, request.form.get("garment"))
        core.log(f"[analyze] photo read in {time.perf_counter() - started:.1f}s")
    except (core.MissingKeyError, core.ModelBusyError) as exc:
        return jsonify({"error": str(exc)}), 503
    except Exception as exc:
        print(core.redact(traceback.format_exc()))
        return jsonify({"error": core.redact(f"Couldn't analyze the image: {exc}")}), 500

    # One JSON object per line, sent as each stage is ready: the garment's
    # attributes, then results that get better ordered until "final" is true.
    def stream():
        def line(**data):
            data["elapsed_s"] = round(time.perf_counter() - started, 1)
            return json.dumps(data) + "\n"

        yield line(attributes=attributes, region=core.get_region(region)["name"])
        try:
            for results, errors, final in core.search_stages(
                attributes, max_price=budget, region=region, image_path=saved_path
            ):
                core.log(
                    f"[analyze] {len(results)} results sent at "
                    f"{time.perf_counter() - started:.1f}s{' (final)' if final else ''}"
                )
                yield line(results=results, search_error=" | ".join(errors) or None, final=final)
        except Exception as exc:
            print(core.redact(traceback.format_exc()))
            yield line(error=core.redact(f"The search stopped early: {exc}"))

    return Response(
        stream(),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
