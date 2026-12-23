"""Build one self-contained HTML page to browse the snapshots and the results. No server, no LLM, no API key.

Usage: python -m viewer.build --snapshots snapshots/recorded --results results/round3 results/holdout_rules \
           --out viewer/out/index.html

It only reads: the snapshot .db files (opened read-only), <results>/<method>.jsonl and <results>/traces/<method>/*.json.
The tables come from rca.eval.per_scenario and the evidence check from rca.eval.evidence, so nothing is scored again.
Every value is escaped while the page is built. The JavaScript only shows and hides parts of the page.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from rca.catalog import scenarios
from rca.config import ROOT
from rca.eval import per_scenario
from rca.eval.evidence import check
from rca.eval.report import wilson
from rca.eval.trace import trace_path
from rca.validity import check_snapshot

NO_DATA = '<span class="nodata">no data</span>'
BANNER = '<p class="banner">Tune split results are not test results</p>'
COLORS = ["#1f4e9c", "#b3451d", "#1d7a46", "#7a2f8f", "#6b5900"]
MAIN_METRICS = ["p95_latency_ms", "error_rate", "request_rate", "cpu_usage", "memory_mb", "db_pool_in_use",
                "queue_length", "cache_hit_rate"]


def esc(x) -> str:
    return escape(str(x), quote=True)


def short(x, limit: int = 300) -> str:
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, separators=(", ", ": "))
    return text if len(text) <= limit else text[:limit] + " …"


def when(ts) -> str:
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def table(head: list[str], rows: list[list[str]]) -> str:
    """Cells are HTML already."""
    top = "".join(f"<th>{esc(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{top}</tr></thead><tbody>{body}</tbody></table>"


# ---------- reading ----------

def read_snapshot(path: Path) -> dict:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        meta = {k: json.loads(v) for k, v in conn.execute("SELECT key, value FROM meta")}
        metrics: dict[str, dict[str, list]] = {}
        for ts, svc, name, value in conn.execute("SELECT ts, service, metric, value FROM metrics ORDER BY ts"):
            if value is not None:
                metrics.setdefault(name, {}).setdefault(svc, []).append((ts, value))
        deploys = list(conn.execute("SELECT ts, service, kind, detail FROM deploys ORDER BY ts"))
        truth = conn.execute("SELECT fault_type, component, accepted_categories, accepted_components FROM truth"
                             ).fetchone()
    finally:
        conn.close()
    verdict = check_snapshot(path)
    return {"meta": meta, "metrics": metrics, "deploys": deploys,
            "truth": truth and {"fault_type": truth[0], "component": truth[1],
                                "accepted_categories": json.loads(truth[2]),
                                "accepted_components": json.loads(truth[3])},
            "validity": "valid" if verdict.valid else "invalid" if verdict.covered else "not covered",
            "validity_reasons": [] if verdict.valid else verdict.reasons}


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_results(folders: list[Path]) -> list[dict]:
    rows = []
    for folder in folders:
        for row in per_scenario.load_rows([folder]):
            rows.append({**row, "_folder": folder})
    return rows


def parse_tables(markdown: str) -> list[list[list[str]]]:
    """The markdown tables of per_scenario.tables as lists of rows (header row first)."""
    blocks, current = [], []
    for line in markdown.splitlines() + [""]:
        if line.startswith("|"):
            if not line.startswith("|---"):
                current.append([c.strip().replace("**", "") for c in line.strip("|").split("|")])
        elif current:
            blocks.append(current)
            current = []
    return blocks


def split_summary(rows: list[dict]) -> dict:
    blocks = parse_tables(per_scenario.tables(rows))
    scored, failures = blocks[0], blocks[1]
    unscored = blocks[2][1:] if len(blocks) > 2 else []
    head = scored[0]
    cells = {r[0]: dict(zip(head[2:], r[2:], strict=True)) for r in scored[1:-1]}
    return {"scored": scored, "cells": cells, "unscored": unscored, "provider_failed": int(failures[-1][2])}


# ---------- pieces of the page ----------

def interval(text: str) -> str:
    k, n = (int(x) for x in text.split("/"))
    if not n:
        return NO_DATA
    low, high = wilson(k, n)
    return f"{100 * k / n:.0f}% ({100 * low:.0f}%–{100 * high:.0f}%)"


def overview(splits: dict[str, dict]) -> str:
    if not splits:
        return f"<p>Results: {NO_DATA}</p>"
    out = []
    for split, s in splits.items():
        out.append(f"<h2>{esc(split)} split</h2>")
        if split == "tune":
            out.append(BANNER)
        invalid = sum(r[2] == "invalid" for r in s["unscored"])
        not_covered = sum(r[2] == "not_covered" for r in s["unscored"])
        out.append(f"<p>Invalid scenarios: <b>{invalid}</b> · Not covered: <b>{not_covered}</b> · "
                   f"provider_failed rows: <b>{s['provider_failed']}</b></p>")
        head, body, pooled = s["scored"][0], s["scored"][1:-1], s["scored"][-1]
        if len(head) == 2:
            out.append(f"<p>Scored runs: {NO_DATA}</p>")
            continue
        rows = [[f'<a href="#s-{esc(r[0])}">{esc(r[0])}</a>', esc(r[1])] +
                [NO_DATA if c == "-" else esc(c) for c in r[2:]] for r in body]
        rows.append(["<b>All scenarios (pooled runs)</b>", ""] + [f"<b>{esc(c)}</b>" for c in pooled[2:]])
        rows.append(["<b>Wilson 95% interval</b>", ""] + [interval(c) for c in pooled[2:]])
        out.append(table(head, rows))
    out.append("<p>Cells are runs correct out of runs scored. The interval is approximate: runs of one scenario are "
               "not independent.</p>")
    return "".join(out)


def scenario_list(ids: list[str], info: dict, methods: list[str], splits: dict[str, dict]) -> str:
    rows = []
    for sid in ids:
        i = info[sid]
        cells = splits.get(i["split"], {}).get("cells", {}).get(sid, {})
        results = []
        for m in methods:
            cause, comp = cells.get(f"{m} cause", "-"), cells.get(f"{m} component", "-")
            if cause != "-":
                results.append(f"cause {esc(cause)}, component {esc(comp)}")
            else:
                statuses = sorted({r.get("status", "ok") for r in i["rows"] if r["method"] == m})
                results.append(esc("not scored: " + ", ".join(statuses)) if statuses else NO_DATA)
        rows.append([f'<a href="#s-{esc(sid)}">{esc(sid)}</a>', esc(i["fault"] or "") or NO_DATA, esc(i["split"]),
                     esc(i["snapshot"]["validity"]) if i["snapshot"] else NO_DATA] + results)
    return table(["Scenario", "Fault family", "Split", "Validity"] + methods, rows)


def chart(name: str, series: dict[str, list], start: float, alert: float) -> str:
    w, h, left, top, bottom = 420, 150, 48, 8, 20
    values = [v for pts in series.values() for _, v in pts]
    low, high = min(0.0, min(values)), max(values)
    high = high if high > low else low + 1
    end = max(alert, max(t for pts in series.values() for t, _ in pts))
    span = (end - start) or 1

    def x(t):
        return left + (w - left - 6) * (t - start) / span

    def y(v):
        return top + (h - top - bottom) * (1 - (v - low) / (high - low))

    lines, legend = [], []
    for n, (svc, pts) in enumerate(sorted(series.items())):
        color = COLORS[n % len(COLORS)]
        path = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in pts)
        lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.5" points="{path}"/>')
        legend.append(f'<span style="color:{color}">■ {esc(svc)}</span>')
    return (f'<figure><figcaption>{esc(name)}</figcaption><svg viewBox="0 0 {w} {h}" width="{w}" role="img" '
            f'aria-label="{esc(name)}">'
            f'<line class="axis" x1="{left}" y1="{h - bottom}" x2="{w - 6}" y2="{h - bottom}"/>'
            f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{h - bottom}"/>'
            f'<text x="{left - 4}" y="{top + 8}" text-anchor="end">{high:.4g}</text>'
            f'<text x="{left - 4}" y="{h - bottom}" text-anchor="end">{low:.4g}</text>'
            f'<text x="{left}" y="{h - 6}">-{alert - start:.0f} s</text>{"".join(lines)}'
            f'<line class="alert" x1="{x(alert):.1f}" y1="{top}" x2="{x(alert):.1f}" y2="{h - bottom}"/>'
            f'<text x="{x(alert):.1f}" y="{h - 6}" text-anchor="end">alert</text></svg>'
            f'<div class="legend">{" ".join(legend)}</div></figure>')


def snapshot_part(snap: dict | None) -> str:
    if not snap:
        return f"<h3>Alert, metrics, deploy events</h3><p>Snapshot: {NO_DATA}</p>"
    meta = snap["meta"]
    out = [f"<h3>Alert</h3><p><b>{esc(meta['alert_text'])}</b><br>{when(meta['alert_ts'])}</p>",
           f"<p>Validity: {esc(snap['validity'])} {esc('; '.join(snap['validity_reasons']))}</p>",
           "<h3>Metrics</h3><p>The dashed line is the alert time.</p><div class='charts'>"]
    out += [chart(m, snap["metrics"][m], meta["window_start"], meta["alert_ts"]) if snap["metrics"].get(m)
            else f"<figure><figcaption>{esc(m)}</figcaption>{NO_DATA}</figure>" for m in MAIN_METRICS]
    out.append("</div><h3>Deploy events</h3>")
    deploys = [[when(ts), esc(svc), esc(kind), esc(detail or "")] for ts, svc, kind, detail in snap["deploys"]]
    out.append(table(["Time", "Service", "Kind", "Detail"], deploys) if deploys else "<p>None in the window.</p>")
    return "".join(out)


def model_of(row: dict) -> str:
    if row["method"] == "rules":
        return "none (fixed rules, no LLM)"
    return ", ".join(row.get("answered_models") or row.get("models") or []) or "unknown (no reply recorded)"


def steps_part(method: str, llm_trace: dict | None, calls: list[dict] | None) -> str:
    out = []
    if method == "agent" and llm_trace:
        by_call = iter(calls or [])
        items = []
        for req in llm_trace.get("requests", []):
            reply = req.get("parsed_reply")
            if not isinstance(reply, dict):
                problem = req.get("error") or req.get("parse_error") or f"HTTP {req.get('http_status')}"
                items.append(f"<li>No usable reply: {esc(short(problem, 200))}</li>")
                continue
            line = f"<div>{esc(reply.get('thought') or '(no thought)')}</div>"
            if reply.get("action") == "call_tool":
                call = next(by_call, None)
                result = esc(short(call["result"])) if call else NO_DATA
                line += (f"<div><code>{esc(reply.get('tool'))}({esc(short(reply.get('args') or {}))})</code></div>"
                         f"<div class='result'>{result}</div>")
            else:
                line += "<div><i>final report</i></div>"
            items.append(f"<li>{line}</li>")
        out.append(f"<ol>{''.join(items)}</ol>")
    elif calls is not None:
        title = "Fixed telemetry queries" if method == "llm_notools" else "Tool calls"
        rows = [[esc(c["call_id"]), f"<code>{esc(c['tool'])}({esc(short(c['args'] or {}))})</code>",
                 esc(short(c["result"]))] for c in calls]
        out.append(f"<details><summary>{title}: {len(rows)}</summary>{table(['Id', 'Call', 'Result'], rows)}</details>")
    else:
        out.append(f"<p>Trace: {NO_DATA}</p>")
    return "".join(out)


def report_part(row: dict, calls: list[dict] | None) -> str:
    report = row.get("report")
    if not report:
        return f"<p>Final report: {NO_DATA} {esc(row.get('error') or '')}</p>"
    by_id = {c["call_id"]: c for c in calls or []}
    rows = []
    for p in report.get("evidence", []):
        if calls is None:
            verdict = NO_DATA
        else:
            ok, why = check(p, by_id)
            verdict = f'<span class="{"ok" if ok else "bad"}">{"passed" if ok else "failed"}</span> ({esc(why)})'
        rows.append([esc(p.get("call_id")), esc(p.get("field")), esc(p.get("op")), esc(p.get("value")), verdict])
    return (f"<p>Final report: <b>{esc(report.get('root_cause_category'))}</b> in "
            f"<b>{esc(report.get('component'))}</b>, confidence {esc(report.get('confidence'))}.<br>"
            f"{esc(report.get('suggested_action') or '')}</p>"
            + table(["Call", "Field", "Op", "Value", "Evidence check"], rows))


def run_part(row: dict) -> str:
    folder, method, sid, run = row["_folder"], row["method"], row["scenario"], row.get("run", 0)
    trace_dir = folder / "traces" / method
    full = read_json(trace_dir / f"{sid}_run{run}.json")
    llm_trace = read_json(trace_path(trace_dir, sid, run)) if method != "rules" else None
    calls = full.get("calls") if full else (llm_trace or {}).get("tool_calls_raw")
    status = row.get("status", "ok")
    score = (f"cause {'correct' if row.get('category_correct') else 'wrong'}, component "
             f"{'correct' if row.get('component_correct') else 'wrong'}, evidence validity "
             f"{row.get('evidence_validity', 0):.0%}")
    if status in per_scenario.NOT_SCORED:
        score = "not scored"
    return (f"<details class='run'><summary>{esc(method)}, run {esc(run)}, {esc(folder.as_posix())}: {esc(status)}"
            f"</summary><p>Model that answered: <b>{esc(model_of(row))}</b></p><p>Score: {esc(score)}</p>"
            f"{steps_part(method, llm_trace, calls)}{report_part(row, calls)}</details>")


def detail(sid: str, i: dict, methods: list[str]) -> str:
    snap = i["snapshot"]
    truth = snap["truth"] if snap else None
    if truth is None:  # no snapshot: an LLM trace also records the truth
        for row in i["rows"]:
            t = read_json(trace_path(row["_folder"] / "traces" / row["method"], sid, row.get("run", 0)))
            truth = truth or (t or {}).get("truth")
    answer = (f"{esc(truth['fault_type'])} in {esc(truth['component'])} (accepted: "
              f"{esc(', '.join(truth['accepted_categories']))}; {esc(', '.join(truth['accepted_components']))})"
              ) if truth else NO_DATA
    runs = []
    for m in methods:
        mine = [r for r in i["rows"] if r["method"] == m]
        runs.append("".join(run_part(r) for r in mine) if mine else f"<p>{esc(m)}: {NO_DATA}</p>")
    return (f"<section class='view' id='s-{esc(sid)}'><h2>{esc(sid)} ({esc(i['split'])})</h2>"
            f"{BANNER if i['split'] == 'tune' else ''}{snapshot_part(snap)}"
            f"<h3>True cause</h3><button type='button' class='reveal'>Reveal true cause</button>"
            f"<p class='truth' hidden>{answer}</p><h3>Runs</h3>{''.join(runs) or NO_DATA}</section>")


CSS = """body{font:15px/1.45 system-ui,sans-serif;color:#1a1a1a;background:#fbfbf9;margin:0 auto;padding:16px;
max-width:1100px}nav a{margin-right:16px}table{border-collapse:collapse;margin:8px 0;display:block;overflow-x:auto}
th,td{border:1px solid #ccc;padding:3px 8px;text-align:left;vertical-align:top}th{background:#eee}
.banner{background:#fff1b8;border:1px solid #a8860b;padding:6px 10px;font-weight:600}.nodata{color:#666;
font-style:italic}.charts{display:flex;flex-wrap:wrap;gap:12px}figure{margin:0;border:1px solid #ddd;padding:6px;
background:#fff}svg text{font-size:10px;fill:#333}.axis{stroke:#999}.alert{stroke:#c00;stroke-dasharray:4 3}
.legend{font-size:12px}.result{color:#444;font-family:monospace;font-size:12px;overflow-wrap:anywhere}
code{overflow-wrap:anywhere}li{margin-bottom:8px}.run{border:1px solid #ccc;padding:6px 10px;margin:8px 0;
background:#fff}summary{cursor:pointer;font-weight:600}.ok{color:#1d6b35}.bad{color:#a11}"""

JS = """function show(){var id=location.hash.slice(1)||'overview';var views=document.querySelectorAll('.view');
var found=document.getElementById(id)?id:'overview';
views.forEach(function(v){v.hidden=v.id!==found});window.scrollTo(0,0)}
window.addEventListener('hashchange',show);show();
document.querySelectorAll('.reveal').forEach(function(b){b.addEventListener('click',function(){
var p=b.nextElementSibling;p.hidden=!p.hidden;b.textContent=p.hidden?'Reveal true cause':'Hide true cause'})});"""


def build(snapshot_dirs: list[Path], result_dirs: list[Path]) -> tuple[str, dict]:
    """The page, and a note of what was found and what is missing."""
    snapshots = {}
    for folder in snapshot_dirs:
        for path in sorted(folder.glob("*.db")):
            snap = read_snapshot(path)
            snapshots[snap["meta"]["scenario_id"]] = snap
    rows = read_results(result_dirs)
    configured = {s["id"]: s for s in scenarios()["scenarios"]}
    methods = [m for m in per_scenario.METHODS if any(r["method"] == m for r in rows)]
    ids = sorted(set(snapshots) | {r["scenario"] for r in rows})
    info = {}
    for sid in ids:
        snap = snapshots.get(sid)
        mine = [r for r in rows if r["scenario"] == sid]
        split = snap["meta"].get("split") if snap else configured.get(sid, {}).get("split")
        fault = ((snap or {}).get("truth") or {}).get("fault_type") or next(
            (r.get("fault_type") for r in mine), configured.get(sid, {}).get("fault"))
        info[sid] = {"snapshot": snap, "rows": mine, "split": split or "unknown", "fault": fault}
    splits = {}
    for split in sorted({i["split"] for i in info.values()}):
        in_split = [r for r in rows if info[r["scenario"]]["split"] == split]
        if in_split:
            splits[split] = split_summary(in_split)
    found = {f.as_posix(): [f"{m}.jsonl" for m in per_scenario.METHODS if (f / f"{m}.jsonl").exists()]
             for f in result_dirs}
    notes = {"found": found, "no_snapshot": [s for s in ids if not info[s]["snapshot"]],
             "no_result": {m: [s for s in ids if not any(r["method"] == m for r in info[s]["rows"])]
                           for m in per_scenario.METHODS}}
    sources = "".join(f"<li>{esc(f)}: {esc(', '.join(names)) if names else NO_DATA}</li>"
                      for f, names in found.items()) or f"<li>{NO_DATA}</li>"
    page = ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'\"><meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>RCA results viewer</title><style>{CSS}</style></head><body>"
            "<h1>Root-cause analysis results</h1>"
            "<nav><a href='#overview'>Overview</a><a href='#list'>Scenarios</a></nav>"
            f"<section class='view' id='overview'>{overview(splits)}<h3>Result files read</h3><ul>{sources}</ul>"
            f"</section><section class='view' id='list'><h2>Scenarios</h2>"
            f"{BANNER if any(i['split'] == 'tune' for i in info.values()) else ''}"
            f"{scenario_list(ids, info, methods, splits)}</section>"
            + "".join(detail(sid, info[sid], methods) for sid in ids)
            + f"<script>{JS}</script></body></html>")
    return page, notes


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshots", nargs="+", default=[str(ROOT / "snapshots" / "recorded")])
    ap.add_argument("--results", nargs="*", default=[])
    ap.add_argument("--out", default=str(ROOT / "viewer" / "out" / "index.html"))
    a = ap.parse_args()
    page, notes = build([Path(p) for p in a.snapshots], [Path(p) for p in a.results])
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    for folder, names in notes["found"].items():
        print(f"{folder}: {', '.join(names) or 'no data'}")
    print(f"scenarios without a snapshot: {', '.join(notes['no_snapshot']) or 'none'}")
    for method, ids in notes["no_result"].items():
        print(f"no {method} result ({len(ids)}): {', '.join(ids) or 'none'}")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
