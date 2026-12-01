"""Lime "league" card, the look of Top Trial Creator Prospects (qcl_page.prospects_html), for any ranked creator list.

Used for a coach's Top 10 creators.
Columns sort in the browser; views first. CPM sorts lowest first and only ranks creators with 100,000+ views.
"""
import json
from datetime import timedelta

CPM_MIN_VIEWS = 100_000

TIPS = {
    "views": "Views on every platform post uploaded in the last 7 days.",
    "cpm": "Earned ÷ views × 1,000. Lower is better.\nOnly creators with 100,000+ views are ranked by CPM.",
    "v10k": "Videos with 10,000+ views, last 7 days.",
    "v1m": "Videos with 1,000,000+ views, last 7 days.",
}
COLS = [["views", "Views", "Views"], ["cpm", "CPM", "CPM"], ["v10k", "10k+ videos", "10k+"], ["v1m", "1M+ videos", "1M+"]]


def league_html(rows, d, kicker, title, badge="🏆", n=10, empty="No creator posts in the past 7 days."):
    """rows: dicts with name, views, earned, v10k, v1m. d: last day of the 7-day window."""
    data = []
    for r in rows:
        v = float(r.get("views") or 0)
        if v <= 0:
            continue
        e = r.get("earned")
        data.append({"name": r["name"], "views": v, "cpm": (float(e) / v * 1000) if e is not None and e == e else None,
                     "cpm_ok": v >= CPM_MIN_VIEWS, "v10k": int(r.get("v10k") or 0), "v1m": int(r.get("v1m") or 0)})
    span = f"{d - timedelta(days=6):%b %-d} – {d:%b %-d}"
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800;900&display=swap" rel="stylesheet">
<style>html, body {{margin: 0; background: transparent; color: #EDEDED; font-family: "Source Sans 3", "Source Sans Pro", sans-serif;}}
.league {{position: relative; overflow: hidden; border-radius: 22px; padding: 22px 22px 16px; margin: 4px 2px 6px;
  background: linear-gradient(135deg, #E4FF7A 0%, #C8FB32 42%, #A6DA14 100%);
  box-shadow: 0 0 0 1px rgba(200,251,50,.35), 0 6px 18px -10px rgba(200,251,50,.35);}}
.league::before {{content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(-45deg, rgba(0,0,0,.035) 0 2px, transparent 2px 14px);}}
.league::after {{content: ""; position: absolute; width: 340px; height: 340px; right: -120px; top: -170px;
  border-radius: 50%; background: radial-gradient(circle, rgba(255,255,255,.45), transparent 65%); pointer-events: none;}}
.league > * {{position: relative; z-index: 1;}}
.top {{display: flex; align-items: center; gap: 14px; padding: 0 2px 16px;}}
.badge {{width: 52px; height: 52px; border-radius: 14px; background: #111; display: grid; place-items: center;
  font-size: 1.7rem; box-shadow: 0 6px 16px rgba(0,0,0,.25); flex: none;}}
.title {{color: #111; line-height: 1.05; flex: 1; min-width: 0;}}
.kicker {{font-size: .78rem; font-weight: 800; letter-spacing: .16em; text-transform: uppercase; opacity: .65;}}
.main {{font-size: 1.75rem; font-weight: 900; letter-spacing: -0.02em; margin-top: 3px;}}
.span {{background: rgba(17,17,17,.88); color: #C8FB32; border-radius: 999px; padding: 7px 14px; font-size: .78rem;
  font-weight: 700; letter-spacing: .04em; white-space: nowrap;}}
.table {{background: #121212; border-radius: 16px; padding: 10px 18px 12px;
  box-shadow: inset 0 0 0 1px rgba(255,255,255,.06), 0 10px 30px -10px rgba(0,0,0,.6);}}
.row {{display: grid; grid-template-columns: 2.1rem minmax(7rem, 1.7fr) repeat({len(COLS)}, minmax(0, 1fr));
  align-items: center; gap: 10px; padding: 8px 6px; font-size: 1rem; border-radius: 10px; border-top: 1px solid rgba(255,255,255,.05);}}
.row:not(.head):hover {{background: rgba(255,255,255,.10); box-shadow: inset 0 0 0 1px rgba(255,255,255,.18);}}
.head + .row {{border-top: none;}}
.head {{border-top: none; white-space: normal; line-height: 1.2; align-items: end; font-size: .72rem; letter-spacing: .06em; text-transform: uppercase;
  color: rgba(237,237,237,.55); padding-bottom: 2px;}}
.rk {{text-align: right; opacity: .75; font-variant-numeric: tabular-nums;}}
.rk span {{display: inline-grid; place-items: center; width: 1.7rem; height: 1.7rem; border-radius: 50%;}}
.z .rk {{opacity: 1;}}
.z1 .rk span {{background: #C8FB32; color: #111; box-shadow: 0 0 12px rgba(200,251,50,.55);}}
.z2 .rk span {{background: rgba(200,251,50,.68); color: #111;}} .z3 .rk span {{background: rgba(200,251,50,.38); color: #EDEDED;}}
.z1 {{background: rgba(200,251,50,.10);}} .z2 {{background: rgba(200,251,50,.07);}} .z3 {{background: rgba(200,251,50,.05);}}
.z4 {{background: rgba(200,251,50,.035);}} .z5 {{background: rgba(200,251,50,.02);}}
.z4 .rk span {{background: rgba(200,251,50,.24); color: #EDEDED;}} .z5 .rk span {{background: rgba(200,251,50,.14); color: #EDEDED;}}
.z4 .nm, .z5 .nm {{color: #E6F2BC;}}
.nm {{font-weight: 700; color: #EDEDED; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;}}
.z1 .nm {{color: #C8FB32; text-shadow: 0 0 10px rgba(200,251,50,.45);}} .z2 .nm {{color: #D3F865;}} .z3 .nm {{color: #DFF29A;}}
.num {{text-align: right; font-variant-numeric: tabular-nums; opacity: .9; white-space: nowrap;}}
.num.on {{color: #C8FB32; font-weight: 700; opacity: 1;}}
.srt {{cursor: pointer; user-select: none;}} .srt:hover, .srt.on {{color: #C8FB32;}}
.head .short {{display: none;}}
@media (max-width: 980px) {{ .head .long {{display: none;}} .head .short {{display: inline;}} }}
.empty {{padding: 14px 6px; color: rgba(237,237,237,.6);}}
@media (max-width: 700px) {{
  .main {{font-size: 1.25rem;}} .badge {{width: 42px; height: 42px; font-size: 1.35rem;}} .span {{display: none;}}
  .table {{padding: 6px 8px;}}
  .row {{grid-template-columns: 1.5rem minmax(4rem, 1fr) repeat({len(COLS)}, minmax(0, 1fr)); font-size: .78rem; gap: 6px; padding: 7px 2px;}}
  .head {{font-size: .6rem; letter-spacing: .02em;}}}}
</style></head><body>
<div class="league"><div class="top"><div class="badge">{esc(badge)}</div>
<div class="title"><div class="kicker">{esc(kicker)}</div><div class="main">{esc(title)}</div></div>
<div class="span">{span}</div></div><div class="table" id="tbl"></div></div>
<script>
const DATA = {json.dumps(data, ensure_ascii=False).replace("</", "<\\/")};
const COLS = {json.dumps(COLS)};
const HTIP = {json.dumps(TIPS, ensure_ascii=False)};
const N = {n}, EMPTY = {json.dumps(empty)};
let key = "views", dir = -1;
const fmt = (v, k) => v == null ? "—" : k === "cpm" ? "$" + v.toFixed(2) : Math.round(v).toLocaleString("en-US");
const sv = (r, k) => k === "cpm" ? (r.cpm_ok && r.cpm != null ? -r.cpm : null) : r[k];
const esc = t => String(t).replace(/[&<>"]/g, c => ({{"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}}[c]));
function render() {{
  const rows = DATA.filter(r => sv(r, key) != null)
    .sort((a, b) => ((sv(a, key) - sv(b, key)) * dir) || ((b.views || 0) - (a.views || 0))).slice(0, N);
  let h = '<div class="row head"><span class="rk">#</span><span>Creator</span>';
  for (const [k, l, s] of COLS)
    h += '<span class="num' + (key === k ? ' on' : '') + '" title="' + esc(HTIP[k] || "") + '"><span class="srt' + (key === k ? ' on' : '') + '" data-k="' + k +
         '"><span class="long">' + l + '</span><span class="short">' + s + '</span>' + (key === k ? (dir < 0 ? ' ▼' : ' ▲') : '') + '</span></span>';
  h += '</div>';
  if (!rows.length) h += '<div class="empty">' + esc(EMPTY) + '</div>';
  rows.forEach((r, j) => {{
    const i = j + 1;
    h += '<div class="row' + (i <= 5 ? ' z z' + i : '') + '"><span class="rk"><span>' + i + '</span></span><span class="nm">' + esc(r.name) + '</span>';
    for (const [k] of COLS) h += '<span class="num' + (key === k ? ' on' : '') + '">' + fmt(r[k], k) + '</span>';
    h += '</div>';
  }});
  document.getElementById("tbl").innerHTML = h;
  document.querySelectorAll(".srt").forEach(el => el.onclick = () => {{ dir = el.dataset.k === key ? -dir : -1; key = el.dataset.k; render(); }});
  parent.postMessage({{type: "streamlit:iframe:setSize", width: document.body.scrollWidth,
                       height: document.documentElement.scrollHeight}}, "*");
}}
render();
</script></body></html>"""
