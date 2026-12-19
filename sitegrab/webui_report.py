"""The standalone change report page for a browser tab or Mac app sheet."""

from __future__ import annotations

import html
import time

from .webui_assets import STYLE

REPORT_CSS = """
.report-wrap{max-width:1080px}
.report-head{margin-bottom:20px}
.eyebrow{margin:0 0 4px;color:var(--accent);font-size:.78rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase}
.report-head h1{font-size:2.1rem}
.report-range{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);gap:12px;align-items:center;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:var(--surface-2)}
.report-range div{min-width:0}
.report-range span{display:block;color:var(--muted);font-size:.75rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.report-range strong{display:block;font-size:.94rem;overflow-wrap:anywhere;margin-top:2px}
.report-arrow{color:var(--muted);font-size:1.15rem;font-weight:600}
.report-stats{margin:14px 0 0}
.report-section>h2,.report-changed>h2{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:4px}
.report-changed>h2{margin-bottom:12px}
.report-lead{margin:0 0 4px}
.change-list{list-style:none;margin:12px 0 0;padding:0;display:grid;gap:8px}
.change-list li{padding:11px 13px;border:1px solid var(--line);border-radius:12px;background:var(--surface-2)}
.change-list strong{display:block;font-size:.94rem;overflow-wrap:anywhere}
.change-list code{display:block;margin-top:2px;color:var(--muted);font:.78rem/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
.change-list p{margin:6px 0 0;font-size:.86rem;color:var(--muted);overflow-wrap:anywhere}
.change-page{padding:20px 22px}
.change-page-head{margin-bottom:10px}
.change-page-head h3{font-family:var(--font-display);font-size:1.25rem;font-weight:600;margin:0 0 2px;overflow-wrap:anywhere}
.change-page-head code{display:block;color:var(--muted);font:.78rem/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
.diff-table{width:100%;border-collapse:separate;border-spacing:0;table-layout:fixed;margin:10px 0 0;font-size:.88rem;border:1px solid var(--line);border-radius:12px;overflow:hidden}
.diff-table th{width:50%;padding:8px 12px;text-align:left;vertical-align:bottom;background:var(--surface-2);border-bottom:1px solid var(--line);color:var(--muted);font-size:.74rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase}
.diff-table td{width:50%;padding:10px 12px;vertical-align:top}
.diff-table th+th,.diff-table td+td{border-left:1px solid var(--line)}
.diff-table tbody tr+tr td{border-top:1px solid var(--line)}
.diff-old{background:rgba(179,38,30,.07)}
.diff-new{background:rgba(29,92,72,.08)}
html[data-theme="dark"] .diff-old{background:rgba(255,123,114,.10)}
html[data-theme="dark"] .diff-new{background:rgba(143,211,182,.10)}
.diff-text{display:block;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.55}
.empty-side{display:block;color:var(--muted);font-style:italic;line-height:1.55}
.report-foot{margin:0;text-align:center;color:var(--muted);font-size:.8rem;padding-top:6px}
@media (prefers-color-scheme:dark){.diff-old{background:rgba(255,123,114,.10)}.diff-new{background:rgba(143,211,182,.10)}}
@media (max-width:560px){.report-range{grid-template-columns:1fr}.report-arrow{transform:rotate(90deg);justify-self:start}.change-page{padding:16px}.diff-table{font-size:.84rem}.diff-table th,.diff-table td{padding:8px 9px}}
@media print{.wrap{padding:0}.card{box-shadow:none}.report-head{margin-bottom:12px}}
"""


def _esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _text(value):
    return html.escape(str(value if value is not None else ""), quote=False)


def _count(value, singular, plural=None):
    try:
        number = max(0, int(value or 0))
    except (TypeError, ValueError):
        number = 0
    return "%d %s" % (number, singular if number == 1 else (plural or singular + "s"))


def _date_label(meta):
    meta = meta if isinstance(meta, dict) else {}
    try:
        created = float(meta.get("created") or 0)
    except (TypeError, ValueError):
        created = 0
    if created > 0:
        local = time.localtime(created)
        return "%d %s" % (local.tm_mday, time.strftime("%B %Y at %H:%M:%S", local))
    return str(meta.get("date") or "Unknown date")


def _theme_value(theme):
    return theme if theme in ("light", "dark") else ""


def _theme_meta(theme):
    if theme == "light":
        return '<meta name="theme-color" content="#f1f0ea">'
    if theme == "dark":
        return '<meta name="theme-color" content="#111815">'
    return ('<meta name="theme-color" content="#f1f0ea" media="(prefers-color-scheme: light)">\n'
            '<meta name="theme-color" content="#111815" media="(prefers-color-scheme: dark)">')


def _shell(theme, title, body):
    attr = (' data-theme="%s"' % theme) if theme else ""
    return (
        "<!doctype html>\n"
        '<html lang="en"%s>\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        "%s\n"
        "<title>%s</title>\n"
        "<style>\n%s\n%s\n</style>\n"
        "</head>\n<body>\n"
        '<div class="wrap report-wrap">\n%s\n</div>\n'
        "</body>\n</html>\n"
    ) % (attr, _theme_meta(theme), _esc(title), STYLE, REPORT_CSS, body)


def _page_list(items):
    rows = []
    for item in items:
        excerpt = str(item.get("excerpt") or "")
        rows.append(
            '<li><strong>%s</strong><code>%s</code>%s</li>'
            % (_esc(item.get("title") or item.get("path")),
               _esc(item.get("path")),
               ('<p>%s</p>' % _text(excerpt)) if excerpt else '')
        )
    return "".join(rows)


def _report_html(site_name, report):
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    added = report.get("added") if isinstance(report.get("added"), list) else []
    removed = report.get("removed") if isinstance(report.get("removed"), list) else []
    changed = report.get("changed") if isinstance(report.get("changed"), list) else []
    old_meta = report.get("from") if isinstance(report.get("from"), dict) else {}
    new_meta = report.get("to") if isinstance(report.get("to"), dict) else {}
    parts = ['<a class="skip-link" href="#main">Skip to report</a>']
    parts.append(
        '<header class="head report-head">'
        '<div class="brand">'
        '<div class="logo" aria-hidden="true">↓</div>'
        '<div><p class="eyebrow">SiteGrab · Change report</p>'
        '<h1>Change report</h1>'
        '<p class="tagline">%s</p></div>'
        '</div></header>'
        '<main id="main" tabindex="-1">' % _esc(site_name)
    )
    parts.append(
        '<section class="card report-summary" aria-label="Report summary">'
        '<div class="report-range">'
        '<div><span>From</span><strong>%s</strong></div>'
        '<div class="report-arrow" aria-hidden="true">→</div>'
        '<div><span>To</span><strong>%s</strong></div>'
        '</div>'
        '<div class="stats report-stats">'
        '<div><b>%d</b><span>pages added</span></div>'
        '<div><b>%d</b><span>pages removed</span></div>'
        '<div><b>%d</b><span>pages changed</span></div>'
        '<div><b>%d</b><span>pages unchanged</span></div>'
        '</div>'
        '<p class="hint">SiteGrab compares page text that the HTML does not mark as hidden. Pictures, styles and scripts are not compared. Ads, dates and rotating banners can show changes.</p>'
        % (_esc(_date_label(old_meta)), _esc(_date_label(new_meta)),
           int(summary.get("added") or 0), int(summary.get("removed") or 0),
           int(summary.get("changed") or 0), int(summary.get("unchanged") or 0))
    )
    if report.get("truncated"):
        parts.append(
            '<p class="hint">Some page text was too long to keep in full. '
            'This report compares the saved part of that text.</p>'
        )
    parts.append('</section>')

    changed_total = int(summary.get("changed") or 0)
    if not added and not removed and not changed:
        parts.append(
            '<section class="card" role="status">'
            '<h2>No text changes</h2>'
            '<p class="lead">These two saved dates have the same page text.</p>'
            '</section>'
        )
    if added:
        parts.append(
            '<section class="card report-section" aria-labelledby="added-title">'
            '<h2 id="added-title">Pages added <span class="badge">%s</span></h2>'
            '<p class="lead">These pages are in the newer saved date only.</p>'
            '<ul class="change-list">%s</ul></section>'
            % (_count(len(added), "page"), _page_list(added))
        )
    if removed:
        parts.append(
            '<section class="card report-section" aria-labelledby="removed-title">'
            '<h2 id="removed-title">Pages removed <span class="badge">%s</span></h2>'
            '<p class="lead">These pages are in the older saved date only.</p>'
            '<ul class="change-list">%s</ul></section>'
            % (_count(len(removed), "page"), _page_list(removed))
        )
    if changed:
        articles = []
        for page in changed:
            path = str(page.get("path") or "")
            title = str(page.get("title") or path)
            block_html = []
            if page.get("title_changed"):
                block_html.append(
                    '<table class="diff-table" aria-label="Title change for %s">'
                    '<thead><tr><th scope="col">Old title</th><th scope="col">New title</th></tr></thead>'
                    '<tbody><tr>'
                    '<td class="diff-old"><span class="diff-text">%s</span></td>'
                    '<td class="diff-new"><span class="diff-text">%s</span></td>'
                    '</tr></tbody></table>'
                    % (_esc(title),
                       _text(page.get("old_title") or "(no old title)"),
                       _text(page.get("new_title") or "(no new title)"))
                )
            blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []
            if blocks:
                rows = []
                for block in blocks:
                    old_value = str(block.get("old") or "")
                    new_value = str(block.get("new") or "")
                    old_cell = ('<span class="diff-text">%s</span>' % _text(old_value)
                                if old_value else
                                '<span class="empty-side">No old text</span>')
                    new_cell = ('<span class="diff-text">%s</span>' % _text(new_value)
                                if new_value else
                                '<span class="empty-side">No new text</span>')
                    rows.append(
                        '<tr><td class="diff-old">%s</td><td class="diff-new">%s</td></tr>'
                        % (old_cell, new_cell)
                    )
                block_html.append(
                    '<table class="diff-table" aria-label="Old and new text for %s">'
                    '<thead><tr><th scope="col">Old text</th><th scope="col">New text</th></tr></thead>'
                    '<tbody>%s</tbody></table>'
                    % (_esc(path), "".join(rows))
                )
            omitted = int(page.get("omitted_blocks") or 0)
            if omitted > 0:
                block_html.append(
                    '<p class="hint">%s more on this page are not shown.</p>'
                    % _count(omitted, "text change")
                )
            articles.append(
                '<article class="card change-page">'
                '<header class="change-page-head"><h3>%s</h3><code>%s</code></header>%s'
                '</article>'
                % (_esc(title), _esc(path), "".join(block_html))
            )
        parts.append(
            '<section class="report-changed" aria-labelledby="changed-title">'
            '<h2 id="changed-title">Changed pages <span class="badge">%s</span></h2>'
            '%s</section>'
            % (_count(changed_total, "page"), "".join(articles))
        )
    parts.append(
        '<p class="report-foot">SiteGrab keeps compressed text snapshots for this site. '
        'Close this report when you finish reading.</p>'
        '</main>'
    )
    return "".join(parts)


def _error_html(message):
    return (
        '<a class="skip-link" href="#main">Skip to report</a>'
        '<header class="head report-head">'
        '<div class="brand"><div class="logo" aria-hidden="true">↓</div>'
        '<div><p class="eyebrow">SiteGrab · Change report</p>'
        '<h1>Change report</h1></div></div></header>'
        '<main id="main" tabindex="-1">'
        '<section class="card" role="alert"><h2>This report cannot be shown</h2>'
        '<p class="lead">%s</p>'
        '<p class="hint">Open Saved sites in SiteGrab, then choose two saved dates and press Open report again.</p>'
        '</section><p class="report-foot">SiteGrab</p></main>'
        % _esc(message)
    )


def page(site_name, report=None, error="", theme="system"):
    """Return one complete report page as safe HTML."""
    theme = _theme_value(theme)
    if error or not isinstance(report, dict):
        title = "Change report · %s" % (site_name or "SiteGrab")
        body = _error_html(error or "The report is not available.")
    else:
        title = "Change report · %s" % (site_name or "SiteGrab")
        body = _report_html(site_name or "Saved site", report)
    return _shell(theme, title, body)
