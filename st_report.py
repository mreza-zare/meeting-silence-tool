#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Report writers for meeting-silence-tool (HTML + CSV + JSON)."""
from __future__ import annotations

import csv
import html
import os
from collections import Counter

from st_core import (
    CACHE_DIR,
    REPORTS_DIR,
    SCAN_ERRORS_FILE,
    build_plan,
    fmt_clock,
    fmt_hms,
    load_all_cache,
    natural_key,
    now_iso,
    read_json,
    split_root,
    write_json,
)


def fmt_gap_label(min_silence: float) -> str:
    if min_silence >= 60 and abs(min_silence / 60 - round(min_silence / 60)) < 1e-6:
        return f"{int(round(min_silence / 60))} دقیقه"
    return f"{min_silence:g} ثانیه"


def collect_items(min_silence: float, pad: float, max_gap_peak_db=None):
    items = []
    for e in load_all_cache():
        plan = build_plan(e, min_silence, pad, max_gap_peak_db)
        root, rel = split_root(e["path"])
        items.append({
            "entry": e,
            "plan": plan,
            "root": root,
            "relpath": rel,
            "fullpath": e["path"],
            "search": (root + "\\" + rel).lower(),
        })
    items.sort(key=lambda it: (natural_key(it["root"]), natural_key(it["relpath"])))
    return items


def _level_badge(peak):
    if peak is None:
        return '<span class="lvl">—</span>'
    peak = float(peak)
    if peak <= -55:
        cls, label = "quiet", "ساکت"
    elif peak <= -35:
        cls, label = "low", "کم‌صدا"
    else:
        cls, label = "loud", "صدای بلند"
    warn = " ⚠" if cls == "loud" else ""
    return f'<span class="lvl {cls}">{label} ({peak:.0f} dB){warn}</span>'


CSS = r"""
:root{--bg:#f3f4f6;--card:#ffffff;--ink:#111827;--muted:#6b7280;--line:#e5e7eb;--accent:#0f766e;--accent-soft:#ccfbf1;--ok:#15803d;--ok-soft:#dcfce7;--warn:#b45309;--warn-soft:#fef3c7;--quiet:#047857;--low:#4b5563;--loud:#b91c1c;--loud-soft:#fee2e2;}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font-family:"Vazirmatn","Segoe UI",Tahoma,"Iranian Sans",sans-serif;font-size:14px;line-height:1.65}
.wrap{max-width:1180px;margin:0 auto;padding:0 18px}
header.top{background:linear-gradient(135deg,#0f766e,#134e4a);color:#fff;padding:26px 0 22px;margin-bottom:18px}
header.top h1{margin:0 0 4px;font-size:24px;font-weight:800}
header.top .sub{margin:0;opacity:.88;font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.chip{background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.25);border-radius:999px;padding:3px 12px;font-size:12.5px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
.card .k{font-size:12.5px;color:var(--muted);margin-bottom:4px}
.card .v{font-size:23px;font-weight:800;letter-spacing:.2px}
.card .v small{font-size:13px;font-weight:600;color:var(--muted);margin-inline-start:4px}
.card .h{font-size:12px;color:var(--muted);margin-top:2px}
.card.teal .v{color:var(--accent)}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:10px 12px;margin-bottom:12px}
.toolbar input{flex:1 1 240px;min-width:180px;border:1px solid var(--line);border-radius:10px;padding:8px 12px;font:inherit;background:#fafafa;outline:none}
.toolbar input:focus{border-color:var(--accent);background:#fff}
.seg{display:flex;gap:4px;background:#f3f4f6;border-radius:10px;padding:3px}
.seg button{border:0;background:transparent;font:inherit;font-size:12.5px;padding:5px 12px;border-radius:8px;cursor:pointer;color:#374151}
.seg button.active{background:#fff;color:var(--accent);font-weight:700;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.tablewrap{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;box-shadow:0 1px 2px rgba(0,0,0,.04)}
table{width:100%;border-collapse:collapse}
th{background:#f9fafb;color:#4b5563;font-size:12.5px;font-weight:700;text-align:right;padding:10px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:middle}
tr.frow{cursor:pointer}
tr.frow:hover{background:#f8fafc}
tr.frow.open{background:#f0fdfa}
tr.frow.no-detail{cursor:default}
td.num{text-align:center;color:var(--muted);width:38px;font-variant-numeric:tabular-nums}
.fname{font-weight:700;font-size:13.5px;word-break:break-word}
.fmeta{font-size:11.5px;color:var(--muted);margin-top:1px}
td.t{white-space:nowrap;font-variant-numeric:tabular-nums;font-family:Consolas,"Segoe UI",monospace;font-size:12.5px;direction:ltr;text-align:center}
.badge{display:inline-block;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:700;white-space:nowrap}
.badge.ok{background:var(--ok-soft);color:var(--ok)}
.badge.mute{background:#f3f4f6;color:#6b7280}
.badge.warn{background:var(--warn-soft);color:var(--warn)}
.chev{color:var(--muted);margin-inline-start:6px;display:inline-block;transition:transform .15s}
tr.open .chev{transform:rotate(180deg)}
tr.drow>td{background:#fbfdfd;padding:0 14px 14px}
.detailbox{border:1px solid #d1fae5;background:#f0fdfa;border-radius:12px;padding:12px 14px;margin-top:8px}
.dpath{direction:ltr;text-align:left;font-family:Consolas,monospace;font-size:12px;color:#374151;word-break:break-all;margin-bottom:6px}
.dspecs{font-size:12px;color:#4b5563;margin-bottom:10px}
table.gaps{border:1px solid #d1fae5;border-radius:10px;overflow:hidden;background:#fff}
table.gaps th{padding:6px 10px;font-size:12px;background:#ecfdf5}
table.gaps td{padding:6px 10px;font-size:12.5px;border-bottom:1px solid #f0fdfa}
table.gaps tr:last-child td{border-bottom:0}
.lvl{display:inline-block;font-size:11.5px;border-radius:6px;padding:1px 8px;white-space:nowrap}
.lvl.quiet{background:#dcfce7;color:var(--quiet)}
.lvl.low{background:#e5e7eb;color:var(--low)}
.lvl.loud{background:var(--loud-soft);color:var(--loud);font-weight:700}
.note{font-size:12px;color:var(--muted);margin:10px 2px}
.errors{background:#fff7ed;border:1px solid #fed7aa;border-radius:14px;padding:12px 16px;margin-top:14px}
.errors h3{margin:0 0 6px;font-size:14px;color:#9a3412}
.errors li{font-size:12px;direction:ltr;text-align:left;word-break:break-all}
footer{color:var(--muted);font-size:12px;padding:18px 0 34px}
.empty{padding:28px;text-align:center;color:var(--muted)}
@media (max-width:720px){th,td{padding:8px 8px}.hide-sm{display:none}}
"""

JS = r"""
(function(){
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.frow'));
  var q = document.getElementById('q');
  var state = 'all';
  function apply(){
    var term = (q.value || '').trim().toLowerCase();
    rows.forEach(function(r){
      var d = r.dataset.target ? document.getElementById(r.dataset.target) : null;
      var ok = (state === 'all' || r.dataset.status === state) &&
               (!term || r.dataset.search.indexOf(term) >= 0);
      r.hidden = !ok;
      if (d) { d.hidden = !ok || !r.classList.contains('open'); }
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('.seg button'), function(b){
    b.addEventListener('click', function(){
      Array.prototype.forEach.call(document.querySelectorAll('.seg button'), function(x){ x.classList.remove('active'); });
      b.classList.add('active'); state = b.dataset.f; apply();
    });
  });
  if (q) q.addEventListener('input', apply);
  rows.forEach(function(r){
    var d = r.dataset.target ? document.getElementById(r.dataset.target) : null;
    if (!d) return;
    r.addEventListener('click', function(){
      var sel = window.getSelection ? String(window.getSelection()) : '';
      if (sel && sel.length) return;
      r.classList.toggle('open');
      d.hidden = !r.classList.contains('open');
    });
  });
})();
"""


def _row_html(idx: int, it: dict, min_silence_label: str) -> tuple[str, str]:
    e = it["entry"]
    plan = it["plan"]
    rel = it["relpath"] or os.path.basename(e["path"])
    root = it["root"]
    esc = lambda s: html.escape(str(s), quote=True)
    search = esc(it["search"])

    specs = []
    if e.get("has_video"):
        specs.append(f"{e.get('width', 0)}×{e.get('height', 0)}")
        if e.get("fps"):
            specs.append(f"{e['fps']:g}fps")
    specs.append(f"{e['size'] / 1e6:,.0f} MB")
    fmeta = esc(root + "  ·  " + " · ".join(specs))

    status = plan["status"]
    notes = plan["notes"]
    n_notes = len(notes)
    if status == "ok":
        badge = f'<span class="badge ok">{n_notes} بخش خالی</span>'
    elif status == "no_silence":
        badge = '<span class="badge mute">ندارد</span>'
    else:
        badge = '<span class="badge warn">بدون گفتار</span>'

    has_detail = n_notes > 0 or status == "no_speech"
    target = f"d-{idx}"
    chev = '<span class="chev">▾</span>' if has_detail else ""
    row_cls = "frow" if has_detail else "frow no-detail"

    row = (
        f'<tr class="{row_cls}" data-status="{status}" data-search="{search}"'
        + (f' data-target="{target}"' if has_detail else "")
        + f'>'
        f'<td class="num">{idx}</td>'
        f'<td class="file"><div class="fname">{esc(rel)}</div><div class="fmeta">{fmeta}</div></td>'
        f'<td class="t">{fmt_hms(plan["duration"])}</td>'
        f'<td class="t">{fmt_hms(plan["cut_seconds"]) if plan["cut_seconds"] > 0 else "—"}</td>'
        f'<td class="t">{plan["cut_pct"]:.1f}%</td>'
        f'<td class="num">{n_notes}</td>'
        f'<td>{badge}{chev}</td>'
        f'</tr>'
    )
    if not has_detail:
        return row, ""

    d = []
    d.append(f'<div class="detailbox">')
    d.append(f'<div class="dpath">{esc(e["path"])}</div>')
    spec_line = [f'مدت: <span dir="ltr">{fmt_clock(plan["duration"])}</span>']
    if e.get("has_video"):
        spec_line.append(
            f'ویدئو: {esc(e.get("video_codec", "?"))} {e.get("width", 0)}×{e.get("height", 0)} @ {e.get("fps", 0):g}fps'
        )
    abr = e.get("audio_bitrate") or 0
    spec_line.append(
        f'صدا: {esc(e.get("audio_codec", "?"))}'
        + (f' {abr / 1000:.0f}k' if abr else "")
    )
    spec_line.append(f'حجم: {e["size"] / 1e6:,.1f} MB')
    if e.get("noise_floor_db") is not None:
        spec_line.append(f'نویز پایه: {e["noise_floor_db"]:.0f} dB')
    if e.get("speech_seconds") is not None:
        spec_line.append(f'زمان گفتار: {fmt_hms(e["speech_seconds"])}')
    d.append(f'<div class="dspecs">{" · ".join(spec_line)}</div>')

    if status == "no_speech":
        d.append('<div class="note">در کل این فایل گفتار قابل‌تشخیصی پیدا نشد؛ بنابراین به‌صورت خودکار برش داده نمی‌شود.</div>')
    if n_notes:
        d.append('<table class="gaps"><thead><tr>'
                 '<th>#</th><th>شروع</th><th>پایان</th><th>مدت سکوت</th>'
                 '<th>بلندی صدا در سکوت</th><th>بازه حذف</th><th>مدت حذف</th>'
                 '</tr></thead><tbody>')
        for j, n in enumerate(notes, 1):
            if n["cut"]:
                cut_range = f'{fmt_clock(n["cut_start"])} – {fmt_clock(n["cut_end"])}'
                cut_len = fmt_hms(n["cut_length"])
            elif n["protected"]:
                cut_range = "محافظت‌شده (صدای بلند)"
                cut_len = "—"
            else:
                cut_range = "—"
                cut_len = "—"
            d.append(
                f'<tr><td class="num">{j}</td>'
                f'<td class="t">{fmt_clock(n["start"])}</td>'
                f'<td class="t">{fmt_clock(n["end"])}</td>'
                f'<td class="t">{fmt_hms(n["length"])}</td>'
                f'<td>{_level_badge(n["peak_db"])}</td>'
                f'<td class="t">{cut_range}</td>'
                f'<td class="t">{cut_len}</td></tr>'
            )
        d.append('</tbody></table>')
    d.append('</div>')
    detail_row = (
        f'<tr class="drow" id="{target}" data-status="{status}" data-search="{search}" hidden>'
        f'<td colspan="7">{"".join(d)}</td></tr>'
    )
    return row, detail_row


def write_html(items, stats, params, errors) -> None:
    min_silence = params["min_silence"]
    label = fmt_gap_label(min_silence)
    esc = lambda s: html.escape(str(s), quote=True)

    rows_html = []
    counts = Counter()
    for idx, it in enumerate(items, 1):
        status = it["plan"]["status"]
        counts[status] += 1
        r, d = _row_html(idx, it, label)
        rows_html.append(r)
        if d:
            rows_html.append(d)
    if not rows_html:
        rows_html.append('<tr><td colspan="7" class="empty">هنوز فایلی اسکن نشده است.</td></tr>')

    total_files = stats["total_files"]
    total_duration = stats["total_duration"]
    cut_s = stats["total_cut"]
    after_s = max(0.0, total_duration - cut_s)
    cut_pct = (100.0 * cut_s / total_duration) if total_duration else 0.0

    err_html = ""
    if errors:
        lis = "".join(
            f'<li><b>{esc(p)}</b><br>{esc((info or {}).get("error", ""))}</li>'
            for p, info in sorted(errors.items())
        )
        err_html = (
            f'<section class="errors"><h3>فایل‌هایی که تحلیل نشدند ({len(errors)})</h3>'
            f'<ul>{lis}</ul></section>'
        )

    protected_note = ""
    if params.get("max_gap_peak_db") is not None:
        protected_note = f" · محافظت از سکوت‌های بلندتر از {params['max_gap_peak_db']:g} dB: فعال"

    doc = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>گزارش بخش‌های خالی جلسات</title>
<style>{CSS}</style>
</head>
<body>
<header class="top"><div class="wrap">
  <h1>گزارش بخش‌های خالی جلسات</h1>
  <p class="sub">تشخیص بخش‌های بدون صحبت با Silero VAD · ساخته‌شده در {esc(stats["generated_at"])}</p>
  <div class="chips">
    <span class="chip">حداقل طول سکوت: {esc(label)}</span>
    <span class="chip">حاشیه نگه‌داری اطراف گفتار: {params["pad"]:g} ثانیه</span>
    <span class="chip">آستانه VAD: {params["vad_threshold"]:g}</span>
    {f'<span class="chip">{esc(protected_note.lstrip(" · "))}</span>' if protected_note else ''}
  </div>
</div></header>
<main class="wrap">
  <section class="cards">
    <div class="card"><div class="k">فایل‌های بررسی‌شده</div><div class="v">{total_files:,}</div><div class="h">از {stats["discovered"]:,} فایل پیدا شده</div></div>
    <div class="card"><div class="k">مدت کل</div><div class="v">{total_duration / 3600:,.1f}<small>ساعت</small></div><div class="h">{fmt_hms(total_duration)}</div></div>
    <div class="card teal"><div class="k">قابل حذف (سکوت ≥ {esc(label)})</div><div class="v">{cut_s / 3600:,.1f}<small>ساعت</small></div><div class="h">{cut_pct:.1f}٪ کل · در {counts.get("ok", 0):,} فایل</div></div>
    <div class="card"><div class="k">مدت باقی‌مانده پس از برش</div><div class="v">{after_s / 3600:,.1f}<small>ساعت</small></div><div class="h">{fmt_hms(after_s)}</div></div>
  </section>

  <section class="toolbar">
    <input id="q" type="search" placeholder="جستجو در نام فایل یا پوشه…" autocomplete="off">
    <div class="seg">
      <button class="active" data-f="all">همه ({total_files})</button>
      <button data-f="ok">دارای سکوت بلند ({counts.get("ok", 0)})</button>
      <button data-f="no_silence">بدون سکوت بلند ({counts.get("no_silence", 0)})</button>
      <button data-f="no_speech">بدون گفتار ({counts.get("no_speech", 0)})</button>
    </div>
  </section>

  <section class="tablewrap">
    <table>
      <thead><tr>
        <th>#</th><th>فایل</th><th>مدت</th><th>سکوت قابل حذف</th><th>درصد</th><th>تعداد</th><th>وضعیت</th>
      </tr></thead>
      <tbody>
        {"".join(rows_html)}
      </tbody>
    </table>
  </section>
  {err_html}
  <p class="note">برای دیدن بازه‌های دقیق هر فایل روی سطر آن کلیک کنید. ستون «سکوت قابل حذف» مقدار برنامه‌ریزی‌شده برای حذف (بعد از کم‌کردن حاشیه نگه‌داری) است.
  برش ویدئو به‌صورت پیش‌فرض بدون بازکدگذاری و روی کی‌فریم‌ها انجام می‌شود؛ بنابراین ممکن است چند ثانیه بیشتر از این مقدار نگه داشته شود تا هیچ بخشی از گفتار حذف نشود.
  فایل‌های برش‌خورده به‌صورت درجا، از این گزارش کنار گذاشته می‌شوند و سابقه‌شان در <span dir="ltr">reports/logs/cut_log.jsonl</span> می‌ماند.</p>
  <footer>
    پارامترهای ساخت این گزارش: حداقل سکوت {min_silence:g} ثانیه · حاشیه {params["pad"]:g} ثانیه · آستانه VAD {params["vad_threshold"]:g}.
    برای ساخت دوباره با پارامترهای دیگر: <span dir="ltr">python silence_tool.py report --min-silence ... --pad ...</span>
  </footer>
</main>
<script>{JS}</script>
</body>
</html>
"""
    (REPORTS_DIR / "report.html").write_text(doc, encoding="utf-8")


def generate_report(min_silence: float, pad: float, max_gap_peak_db=None, vad_threshold: float = 0.5,
                    discovered_count: int | None = None) -> dict:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    items = collect_items(min_silence, pad, max_gap_peak_db)
    errors = read_json(SCAN_ERRORS_FILE, {}) or {}

    total_duration = sum(it["plan"]["duration"] for it in items)
    total_cut = sum(it["plan"]["cut_seconds"] for it in items)
    total_gap_length = sum(
        n["length"] for it in items for n in it["plan"]["notes"]
    )
    counts = Counter(it["plan"]["status"] for it in items)
    stats = {
        "generated_at": now_iso(),
        "total_files": len(items),
        "discovered": len(items) + len(errors),
        "total_duration": round(total_duration, 2),
        "total_cut": round(total_cut, 2),
        "total_gap_length": round(total_gap_length, 2),
        "total_keep": round(max(0.0, total_duration - total_cut), 2),
        "cut_pct": round(100.0 * total_cut / total_duration, 2) if total_duration else 0.0,
        "files_ok": counts.get("ok", 0),
        "files_no_silence": counts.get("no_silence", 0),
        "files_no_speech": counts.get("no_speech", 0),
        "errors": len(errors),
    }
    params = {
        "min_silence": min_silence,
        "pad": pad,
        "max_gap_peak_db": max_gap_peak_db,
        "vad_threshold": vad_threshold,
    }

    # JSON
    files_json = []
    for it in items:
        e = it["entry"]
        files_json.append({
            "path": e["path"], "root": it["root"], "relpath": it["relpath"],
            "duration": e["duration"], "size": e["size"],
            "has_video": e.get("has_video", False), "video_codec": e.get("video_codec", ""),
            "width": e.get("width", 0), "height": e.get("height", 0), "fps": e.get("fps", 0),
            "audio_codec": e.get("audio_codec", ""), "audio_bitrate": e.get("audio_bitrate", 0),
            "noise_floor_db": e.get("noise_floor_db"),
            "speech_seconds": e.get("speech_seconds", 0),
            "status": it["plan"]["status"],
            "notes": it["plan"]["notes"],
            "cuts": it["plan"]["cuts"],
            "cut_seconds": it["plan"]["cut_seconds"],
            "keep_seconds": it["plan"]["keep_seconds"],
            "cut_pct": it["plan"]["cut_pct"],
        })
    write_json(REPORTS_DIR / "report.json", {
        "generated_at": stats["generated_at"], "params": params, "summary": stats,
        "files": files_json, "errors": errors,
    })

    # CSV summary
    with open(REPORTS_DIR / "silence_summary.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "path", "root", "relpath", "duration_s", "duration_hms", "size_mb",
            "has_video", "width", "height", "fps", "video_codec", "audio_codec",
            "audio_bitrate_kbps", "noise_floor_db", "speech_s",
            "cut_s", "cut_hms", "cut_pct", "keep_s", "keep_hms", "gaps_count", "status",
        ])
        for it in items:
            e, p = it["entry"], it["plan"]
            w.writerow([
                e["path"], it["root"], it["relpath"], f"{p['duration']:.2f}", fmt_hms(p["duration"]),
                f"{e['size'] / 1e6:.1f}", int(bool(e.get("has_video"))), e.get("width", 0), e.get("height", 0),
                e.get("fps", 0), e.get("video_codec", ""), e.get("audio_codec", ""),
                round((e.get("audio_bitrate") or 0) / 1000), e.get("noise_floor_db"),
                f"{p['speech_seconds']:.2f}", f"{p['cut_seconds']:.2f}", fmt_hms(p["cut_seconds"]),
                f"{p['cut_pct']:.2f}", f"{p['keep_seconds']:.2f}", fmt_hms(p["keep_seconds"]),
                p["gaps_count"], p["status"],
            ])

    # CSV intervals
    with open(REPORTS_DIR / "silence_intervals.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "path", "relpath", "index", "start_s", "end_s", "start_hms", "end_hms",
            "length_s", "length_hms", "peak_db", "mean_db",
            "cut_start_s", "cut_end_s", "cut_length_s", "cut_length_hms", "cut", "protected",
        ])
        for it in items:
            e, p = it["entry"], it["plan"]
            for j, n in enumerate(p["notes"], 1):
                w.writerow([
                    e["path"], it["relpath"], j, f"{n['start']:.3f}", f"{n['end']:.3f}",
                    fmt_clock(n["start"]), fmt_clock(n["end"]), f"{n['length']:.3f}", fmt_hms(n["length"]),
                    n["peak_db"], n["mean_db"], f"{n['cut_start']:.3f}", f"{n['cut_end']:.3f}",
                    f"{n['cut_length']:.3f}", fmt_hms(n["cut_length"]), int(n["cut"]), int(n["protected"]),
                ])

    write_html(items, stats, params, errors)
    return stats
