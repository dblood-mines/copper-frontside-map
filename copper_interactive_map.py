import argparse
import base64
import html
import io
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import fitz  # PyMuPDF
from PIL import Image

# --- Configuration ---
PDF_PATH = "Copper Mountain Frontside Map.pdf"
COORDS_FILE = "frontside_coords.json"
OUTPUT_HTML = "index.html"
RENDER_DPI = 200  # Must match pick_coords.py

LIFTS_URL = "https://api.coppercolorado.com/api/v1/dor/agent-friendly/lifts"
TRAILS_URL = "https://api.coppercolorado.com/api/v1/dor/agent-friendly/trails"

STATUS_COLORS = {
    "open": "#2ecc71",       # Green (used for open lifts & fallback)
    "on hold": "#f39c12",    # Orange
    "closed": "#95a5a6",     # gray
    #"closed": "#e74c3c",     # Red
    "expected": "#5dade2",   # Light Blue
}
DEFAULT_COLOR = "#95a5a6"    # Gray fallback

DIFFICULTY_COLORS = {
    "easiest": "#2ecc71",         # Green
    "more_difficult": "#2471a3",  # Royal Blue (distinct from Expected light blue)
    "most_difficult": "#1a1a1a",  # Black
    "extreme": "#1a1a1a",         # Black
}

DIFFICULTY_LABELS = {
    "easiest": "Easiest",
    "more_difficult": "More Difficult",
    "most_difficult": "Most Difficult",
    "extreme": "Extreme",
}


def fetch_status_map(url: str) -> dict:
    """Parses Copper Mountain's Markdown table API for status and difficulty."""
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    data_map = {}

    name_idx = 0
    status_idx = 2
    diff_idx = 3  # 4th column on the trails table

    for line in resp.text.splitlines():
        line = line.strip()
        if not line or "|" not in line or set(line) <= set("|-: "):
            continue

        parts = [p.strip() for p in line.strip("|").split("|")]
        lower_parts = [p.lower() for p in parts]

        # Dynamically locate columns from the header row
        if "name" in lower_parts and "status" in lower_parts:
            name_idx = lower_parts.index("name")
            status_idx = lower_parts.index("status")
            for key in ("difficulty", "rating", "ability"):
                if key in lower_parts:
                    diff_idx = lower_parts.index(key)
                    break
            continue

        if len(parts) > max(name_idx, status_idx):
            name = parts[name_idx].lower()
            status = parts[status_idx].lower().replace("_", " ").strip()
            difficulty = parts[diff_idx].lower().strip() if len(parts) > diff_idx else ""
            if name:
                data_map[name] = {
                    "status": status,
                    "difficulty": difficulty,
                }

    print(f"[Info] Loaded {len(data_map)} entries from {url.split('/')[-1]}")
    return data_map


def render_pdf_base64(pdf_path: str, dpi: int = 200) -> tuple[str, int, int]:
    """Renders page 1 of the PDF once and returns (base64_png, width, height)."""
    doc = fitz.open(pdf_path)
    page = doc.load_page(0)
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0), alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, pix.width, pix.height


def build_svg_elements(coords: dict, trail_data: dict, lift_data: dict) -> str:
    """Builds interactive SVG polylines for all mapped trails and lifts."""
    elements = []

    # Trails
    for name, points in coords.get("trails", {}).items():
        if len(points) < 2:
            continue
        info = trail_data.get(name.lower(), {})
        raw_status = info.get("status", "unknown")
        raw_diff = info.get("difficulty", "")

        if raw_status == "open":
            color = DIFFICULTY_COLORS.get(raw_diff, STATUS_COLORS["open"])
        else:
            color = STATUS_COLORS.get(raw_status, DEFAULT_COLOR)

        pts_str = " ".join(f"{x},{y}" for x, y in points)
        safe_name = html.escape(name)
        safe_status = html.escape(raw_status.title())
        diff_label = DIFFICULTY_LABELS.get(raw_diff, "")
        type_label = f"Trail • {diff_label}" if diff_label else "Trail"

        elements.append(
            f'<polyline class="feature trail" points="{pts_str}" '
            f'stroke="{color}" data-name="{safe_name}" data-type="{html.escape(type_label)}" '
            f'data-status="{safe_status}" data-color="{color}" />'
        )

    # Lifts
    for name, points in coords.get("lifts", {}).items():
        if len(points) < 2:
            continue
        info = lift_data.get(name.lower(), {})
        raw_status = info.get("status", "unknown")
        color = STATUS_COLORS.get(raw_status, DEFAULT_COLOR)
        pts_str = " ".join(f"{x},{y}" for x, y in points)
        safe_name = html.escape(name)
        safe_status = html.escape(raw_status.title())

        elements.append(
            f'<polyline class="feature lift" points="{pts_str}" '
            f'stroke="{color}" data-name="{safe_name}" data-type="Lift" '
            f'data-status="{safe_status}" data-color="{color}" />'
        )
        for x, y in (points[0], points[-1]):
            elements.append(
                f'<circle class="terminal" cx="{x}" cy="{y}" r="9" fill="{color}" />'
            )

    return "\n        ".join(elements)


def generate_html(b64_img: str, width: int, height: int, refresh_sec: int):
    """Fetches latest statuses and writes the standalone interactive HTML map."""
    lift_data = fetch_status_map(LIFTS_URL)
    trail_data = fetch_status_map(TRAILS_URL)

    with open(COORDS_FILE, "r") as f:
        coords = json.load(f)

    svg_shapes = build_svg_elements(coords, trail_data, lift_data)
    updated_at = datetime.now(ZoneInfo("America/Denver")).strftime("%b %d, %Y at %I:%M %p %Z")
    meta_refresh = f'<meta http-equiv="refresh" content="{refresh_sec}">' if refresh_sec > 0 else ""

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  {meta_refresh}
  <title>Copper Mountain Frontside — Live Status</title>
  <style>
    body {{
      margin: 0;
      background: #111;
      font-family: system-ui, -apple-system, sans-serif;
      display: flex;
      justify-content: center;
      align-items: flex-start;
      min-height: 100vh;
    }}
    .map-container {{
      position: relative;
      width: 100%;
      max-width: 1600px;
    }}
    svg {{
      width: 100%;
      height: auto;
      display: block;
    }}
    .feature {{
      fill: none;
      stroke-linecap: round;
      stroke-linejoin: round;
      cursor: pointer;
      transition: stroke-width 0.15s ease, opacity 0.15s ease;
    }}
    .trail {{
      stroke-width: 9;
      opacity: 0.85;
    }}
    .lift {{
      stroke-width: 11;
      stroke-dasharray: 1 22;
      opacity: 0.95;
    }}
    .feature:hover {{
      stroke-width: 16;
      opacity: 1;
      filter: drop-shadow(0 0 6px rgba(0, 0, 0, 0.8));
    }}
    .terminal {{
      stroke: #111;
      stroke-width: 2.5;
      pointer-events: none;
    }}
    #tooltip {{
      position: fixed;
      display: none;
      background: rgba(20, 20, 20, 0.94);
      color: #fff;
      padding: 8px 12px;
      border-radius: 8px;
      font-size: 14px;
      pointer-events: none;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.4);
      z-index: 100;
      border-left: 5px solid #fff;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 4px;
      font-weight: 600;
      font-size: 12px;
      margin-left: 6px;
    }}
    .legend {{
      position: fixed;
      bottom: 18px;
      left: 18px;
      background: rgba(255, 255, 255, 0.94);
      color: #111;
      padding: 12px 16px;
      border-radius: 10px;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.3);
      font-size: 13px;
      z-index: 50;
    }}
    .legend h4 {{ margin: 0 0 6px 0; font-size: 14px; }}
    .legend-section {{ font-size: 11px; font-weight: 700; text-transform: uppercase; color: #555; margin: 8px 0 4px 0; }}
    .legend-row {{ display: flex; align-items: center; margin: 3px 0; }}
    .swatch {{
      width: 14px; height: 14px; border-radius: 3px;
      margin-right: 8px; border: 1px solid rgba(0,0,0,0.3);
    }}
    .timestamp {{ margin-top: 8px; font-size: 11px; color: #555; }}
  </style>
</head>
<body>
  <div class="map-container">
    <svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">
      <image href="data:image/png;base64,{b64_img}" width="{width}" height="{height}" />
      <g id="overlays">
        {svg_shapes}
      </g>
    </svg>
  </div>

  <div id="tooltip"></div>

  <div class="legend">
    <h4>Copper Frontside Status</h4>
    <div class="legend-section">Open Trails</div>
    <div class="legend-row"><span class="swatch" style="background:#2ecc71;"></span>Easiest</div>
    <div class="legend-row"><span class="swatch" style="background:#2471a3;"></span>More Difficult</div>
    <div class="legend-row"><span class="swatch" style="background:#1a1a1a;"></span>Most Difficult / Extreme</div>
    <div class="legend-section">Lifts &amp; Other Status</div>
    <div class="legend-row"><span class="swatch" style="background:#2ecc71;"></span>Open Lift (Dotted)</div>
    <div class="legend-row"><span class="swatch" style="background:#f39c12;"></span>On Hold</div>
    <div class="legend-row"><span class="swatch" style="background:#95a5a6;"></span>Closed</div>
    <div class="legend-row"><span class="swatch" style="background:#5dade2;"></span>Expected</div>
    <div class="timestamp">Updated: {updated_at}</div>
  </div>

  <script>
    const tooltip = document.getElementById('tooltip');
    document.querySelectorAll('.feature').forEach(el => {{
      el.addEventListener('mousemove', e => {{
        const name = el.dataset.name;
        const type = el.dataset.type;
        const status = el.dataset.status;
        const color = el.dataset.color;
        const badgeTextColor = (color === '#1a1a1a' || color === '#2471a3') ? '#fff' : '#111';

        tooltip.style.borderLeftColor = color;
        tooltip.innerHTML = `<strong>${{name}}</strong> (${{type}})<span class="badge" style="background:${{color}};color:${{badgeTextColor}}">${{status}}</span>`;
        tooltip.style.display = 'block';
        tooltip.style.left = (e.clientX + 14) + 'px';
        tooltip.style.top = (e.clientY + 14) + 'px';
      }});
      el.addEventListener('mouseleave', () => {{
        tooltip.style.display = 'none';
      }});
    }});
  </script>
</body>
</html>"""

    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"[{updated_at}] Updated {OUTPUT_HTML}")


def main():
    parser = argparse.ArgumentParser(description="Generate live interactive Copper Mountain Frontside map.")
    parser.add_argument(
        "--interval",
        type=int,
        default=0,
        help="Auto-refresh interval in minutes (e.g., 15). Omit or set 0 to run once."
    )
    args = parser.parse_args()

    print("Rendering base trail map from PDF...")
    b64_img, width, height = render_pdf_base64(PDF_PATH, dpi=RENDER_DPI)
    refresh_sec = args.interval * 60

    if args.interval <= 0:
        generate_html(b64_img, width, height, refresh_sec=0)
        return

    print(f"Auto-refresh enabled: updating every {args.interval} minute(s). Press Ctrl+C to stop.")
    while True:
        try:
            generate_html(b64_img, width, height, refresh_sec=refresh_sec)
        except Exception as e:
            print(f"[Error] Failed to refresh data: {e}")
        time.sleep(refresh_sec)


if __name__ == "__main__":
    main()
