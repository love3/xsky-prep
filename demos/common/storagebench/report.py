"""Report generation: console table, markdown, and a small self-contained HTML.

A test platform must turn raw numbers into a readable report (the JD asks for
"output test reports"). Keep it dependency-free.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.3f}".rstrip("0").rstrip(".") if v else "0"
    return str(v)


def console_table(rows: list[dict], title: str = "") -> str:
    if not rows:
        return f"{title}\n(no rows)"
    cols = list(rows[0].keys())
    widths = {c: max(len(c), *(len(_fmt(r.get(c, ""))) for r in rows)) for c in cols}
    line = "  ".join(c.ljust(widths[c]) for c in cols)
    sep = "  ".join("-" * widths[c] for c in cols)
    body = "\n".join("  ".join(_fmt(r.get(c, "")).ljust(widths[c]) for c in cols) for r in rows)
    head = f"\n=== {title} ===\n" if title else "\n"
    return f"{head}{line}\n{sep}\n{body}"


def to_markdown(rows: list[dict], title: str = "") -> str:
    if not rows:
        return f"## {title}\n\n(no rows)\n"
    cols = list(rows[0].keys())
    head = f"## {title}\n\n" if title else ""
    md = head + "| " + " | ".join(cols) + " |\n"
    md += "| " + " | ".join("---" for _ in cols) + " |\n"
    for r in rows:
        md += "| " + " | ".join(_fmt(r.get(c, "")) for c in cols) + " |\n"
    return md


def write_report(out_dir: str, name: str, sections: dict[str, list[dict]],
                 meta: dict | None = None) -> dict:
    """Write <name>.md, <name>.html, <name>.json into out_dir. Returns paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    meta = meta or {}

    md = [f"# {name}", "", f"_Generated {ts}_", ""]
    if meta:
        md.append("**Run metadata:** " + ", ".join(f"`{k}={v}`" for k, v in meta.items()))
        md.append("")
    for sect, rows in sections.items():
        md.append(to_markdown(rows, sect))
        md.append("")
    md_text = "\n".join(md)
    (out / f"{name}.md").write_text(md_text)

    (out / f"{name}.json").write_text(json.dumps(
        {"name": name, "generated": ts, "meta": meta, "sections": sections},
        indent=2, default=str))

    (out / f"{name}.html").write_text(_html(name, ts, meta, sections))
    return {"md": str(out / f"{name}.md"), "html": str(out / f"{name}.html"),
            "json": str(out / f"{name}.json")}


def _html(name, ts, meta, sections) -> str:
    def table(rows):
        if not rows:
            return "<p>(no rows)</p>"
        cols = list(rows[0].keys())
        th = "".join(f"<th>{c}</th>" for c in cols)
        trs = "".join("<tr>" + "".join(f"<td>{_fmt(r.get(c, ''))}</td>" for c in cols) + "</tr>"
                      for r in rows)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>"
    body = "".join(f"<h2>{s}</h2>{table(rows)}" for s, rows in sections.items())
    metah = ", ".join(f"<code>{k}={v}</code>" for k, v in (meta or {}).items())
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{name}</title>
<style>body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;background:#0f172a;color:#e2e8f0;max-width:1100px;margin:24px auto;padding:0 16px}}
h1{{color:#38bdf8}}h2{{color:#7dd3fc;margin-top:28px}}table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border:1px solid #334155;padding:6px 10px;text-align:right}}th{{background:#1e293b;color:#94a3b8}}
td:first-child,th:first-child{{text-align:left}}code{{background:#1e293b;padding:2px 6px;border-radius:4px}}</style></head>
<body><h1>{name}</h1><p><em>Generated {ts}</em></p><p>{metah}</p>{body}</body></html>"""
