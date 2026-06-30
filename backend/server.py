"""Flask backend for label generator."""

import os
import sys
import json
import uuid
import base64
import tempfile
import traceback
import zipfile
import io as _io
import xml.etree.ElementTree as ET
from flask import Flask, request, jsonify, send_file, send_from_directory, Response
from flask_cors import CORS
from generator import generate_labels, generate_range, generate_pdf, progress

app = Flask(__name__)
CORS(app)

OUTPUT_DIR = os.path.join(tempfile.gettempdir(), "label-generator")
os.makedirs(OUTPUT_DIR, exist_ok=True)
# Ensure we use absolute path so cwd doesn't matter
OUTPUT_DIR = os.path.abspath(OUTPUT_DIR)

# --- Static UI roots (used when hosting as a web app) ---
# When SMARTLABEL_WEB_ROOT is set (e.g. in the Docker image) it points at the
# repo root; otherwise we resolve it relative to this file (backend/..).
_HERE = os.path.dirname(os.path.abspath(__file__))
WEB_ROOT = os.path.abspath(os.environ.get("SMARTLABEL_WEB_ROOT", os.path.join(_HERE, "..")))
RENDERER_DIR = os.path.join(WEB_ROOT, "renderer")
DOCS_DIR = os.path.join(WEB_ROOT, "docs")
ASSETS_DIR = os.path.join(WEB_ROOT, "assets")
BUILD_DIR = os.path.join(WEB_ROOT, "build")


def _read_version():
    try:
        with open(os.path.join(WEB_ROOT, "package.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "web")
    except Exception:
        return "web"


APP_VERSION = _read_version()

# Example CSVs shipped with the app (mirrors the desktop EXAMPLES list).
EXAMPLES = [
    {
        "file": "k1_cells.csv",
        "name": "K1 Cells (Letter+Number)",
        "description": "Anita's layout: prefix + cell like K1-A1 … K1-D16. No arrows. 64 labels. Also drop the .xlsx straight in.",
    },
    {
        "file": "k2_locations_with_arrows.csv",
        "name": "K2 Aisles — Full Set",
        "description": "All locations across K2 aisles 02–04 (and friends), every level 1/2/3 with mixed UP/DOWN arrows. ~1,656 labels.",
    },
    {
        "file": "k2_ceiling_labels.csv",
        "name": "K2 Ceiling Labels (EW)",
        "description": "End-of-row / ceiling location labels using the K2-EW-XXX format. No arrows. ~175 labels.",
    },
    {
        "file": "smartlabel_mixed_request.csv",
        "name": "Mixed Request Demo",
        "description": "EVEN-only ranges, multi-aisle ranges, single locations, and mixed levels in one file. 271 labels.",
    },
]

# Per-job progress registry so concurrent users don't clobber each other.
JOBS = {}

# Track if generation is in progress
generating = False
gen_error = None


@app.errorhandler(Exception)
def handle_exception(e):
    import traceback
    tb = traceback.format_exc()
    sys.stderr.write(f"UNHANDLED: {tb}\n")
    sys.stderr.flush()
    return jsonify({"error": str(e), "tb": tb}), 500


@app.route("/api/preview", methods=["POST"])
def preview():
    data = request.json
    ranges = data.get("ranges", [])
    arrow_rules = data.get("arrowRules", {"1": "down", "2": "down", "3": "up"})

    all_locations = []
    for r in ranges:
        locs = generate_range(r["start"], r["end"], arrow_rules)
        all_locations.extend(locs)

    return jsonify({"locations": all_locations, "count": len(all_locations)})


@app.route("/api/generate", methods=["POST"])
def generate():
    global generating, gen_error
    data = request.json
    ranges = data.get("ranges", [])
    arrow_rules = data.get("arrowRules", {"1": "down", "2": "down", "3": "up"})

    output_path = os.path.join(OUTPUT_DIR, "labels.pdf")

    generating = True
    gen_error = None
    try:
        result = generate_labels(ranges, arrow_rules, output_path)
    except Exception as e:
        gen_error = str(e)
        generating = False
        return jsonify({"error": str(e)}), 500
    generating = False

    if result is None:
        return jsonify({"error": "No locations generated"}), 400

    return send_file(os.path.abspath(output_path), mimetype="application/pdf",
                     as_attachment=True, download_name="warehouse_labels.pdf")


@app.route("/api/generate-direct", methods=["POST"])
def generate_direct():
    data = request.json
    locations = data.get("locations", [])

    if not locations:
        return jsonify({"error": "No locations provided"}), 400

    # Per-job id + temp file so concurrent requests never collide.
    job_id = data.get("jobId") or uuid.uuid4().hex
    prog = {"current": 0, "total": len(locations), "done": False}
    JOBS[job_id] = prog
    output_path = os.path.join(OUTPUT_DIR, f"labels-{job_id}.pdf")

    try:
        generate_pdf(locations, output_path, progress_target=prog)
        with open(output_path, "rb") as f:
            pdf_data = f.read()
    except BaseException as e:
        tb = traceback.format_exc()
        return Response(f"ERROR: {e}\n\nTRACEBACK:\n{tb}", status=500, mimetype="text/plain")
    finally:
        JOBS.pop(job_id, None)
        try:
            os.remove(output_path)
        except OSError:
            pass

    return Response(pdf_data, mimetype="application/pdf",
                    headers={"Content-Disposition": "attachment; filename=warehouse_labels.pdf"})


_XL_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _col_index(ref):
    """A1 -> 0, B1 -> 1, AA1 -> 26. Takes a cell ref, returns 0-based column."""
    letters = "".join(ch for ch in ref if ch.isalpha())
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1 if idx > 0 else 0


def extract_rows_from_xlsx(data):
    """Pull a grid of strings out of an .xlsx (first worksheet), stdlib only.

    Returns a list of rows, each a list of cell strings ordered by column.
    """
    z = zipfile.ZipFile(_io.BytesIO(data))

    shared = []
    try:
        ss = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in ss.findall(f"{_XL_NS}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{_XL_NS}t")))
    except KeyError:
        pass

    sheet_names = sorted(
        n for n in z.namelist()
        if n.startswith("xl/worksheets/") and n.endswith(".xml")
    )
    if not sheet_names:
        return []
    sheet = ET.fromstring(z.read(sheet_names[0]))

    rows = []
    for row in sheet.iter(f"{_XL_NS}row"):
        cells = {}
        max_col = -1
        for c in row.findall(f"{_XL_NS}c"):
            ref = c.get("r") or ""
            ci = _col_index(ref) if ref else 0
            t = c.get("t")
            v = c.find(f"{_XL_NS}v")
            inline = c.find(f"{_XL_NS}is")
            if t == "s" and v is not None and v.text is not None:
                idx = int(v.text)
                val = shared[idx] if 0 <= idx < len(shared) else ""
            elif t == "inlineStr" and inline is not None:
                val = "".join(x.text or "" for x in inline.iter(f"{_XL_NS}t"))
            else:
                val = v.text if (v is not None and v.text is not None) else ""
            cells[ci] = val
            max_col = max(max_col, ci)
        rows.append([cells.get(i, "") for i in range(max_col + 1)])
    return rows


@app.route("/api/parse-spreadsheet", methods=["POST"])
def parse_spreadsheet():
    """Accept a base64-encoded .xlsx or text/CSV file and return its rows.

    The renderer turns rows into locations (single source of truth for the
    row -> location mapping), so this only does extraction.
    """
    data = request.json or {}
    b64 = data.get("contentBase64", "")
    try:
        raw = base64.b64decode(b64)
    except Exception:
        return jsonify({"error": "Could not decode file contents."}), 400

    try:
        if raw[:2] == b"PK":  # zip magic -> xlsx
            rows = extract_rows_from_xlsx(raw)
        else:
            text = raw.decode("utf-8-sig", "replace")
            rows = [line.split(",") for line in text.splitlines() if line.strip()]
    except Exception as e:
        return jsonify({"error": f"Could not parse spreadsheet: {e}"}), 400

    return jsonify({"rows": rows})


@app.route("/api/progress", methods=["GET"])
def get_progress():
    job_id = request.args.get("job")
    if job_id:
        return jsonify(JOBS.get(job_id, {"current": 0, "total": 0, "done": False}))
    return jsonify(progress)


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "version": APP_VERSION})


@app.route("/api/version", methods=["GET"])
def version():
    return jsonify({"version": APP_VERSION})


@app.route("/api/examples", methods=["GET"])
def examples():
    return jsonify(EXAMPLES)


# ---------- Static UI (web hosting mode) ----------

@app.route("/")
def index():
    return send_from_directory(RENDERER_DIR, "index.html")


@app.route("/<path:filename>")
def renderer_files(filename):
    """Serve renderer assets (style.css, renderer.js, web-api.js, index.html)."""
    return send_from_directory(RENDERER_DIR, filename)


@app.route("/build/<path:filename>")
def build_files(filename):
    return send_from_directory(BUILD_DIR, filename)


@app.route("/guide.html")
def guide_page():
    return send_from_directory(DOCS_DIR, "guide.html")


@app.route("/examples.html")
def examples_page():
    return send_from_directory(DOCS_DIR, "examples.html")


@app.route("/prompt-guide.html")
def prompt_guide_page():
    return send_from_directory(DOCS_DIR, "prompt-guide.html")


@app.route("/examples/<path:filename>")
def example_download(filename):
    return send_from_directory(os.path.join(ASSETS_DIR, "examples"), filename, as_attachment=True)


if __name__ == "__main__":
    # Desktop spawns this as `python server.py <port>` (bind localhost).
    # Hosted/container mode: set HOST=0.0.0.0 and PORT via env.
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", 5555))
    host = os.environ.get("HOST", "127.0.0.1")
    app.run(host=host, port=port, debug=False, threaded=True)
