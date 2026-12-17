import Foundation

enum StatusPage {
    static func html(title: String, message: String, detail: String = "",
                     linkTitle: String? = nil, linkHref: String? = nil, busy: Bool) -> String {
        let detailHTML = detail.isEmpty ? "" : "<pre>\(escapeHTML(detail))</pre>"
        var linkHTML = ""
        if let linkTitle = linkTitle, let linkHref = linkHref, !linkHref.isEmpty {
            linkHTML = "<a class=\"btn\" href=\"\(escapeHTML(linkHref))\">\(escapeHTML(linkTitle))</a>"
        }
        let busyHTML = busy ? "<div class=\"spinner\" aria-hidden=\"true\"></div>" : ""
        return """
        <!doctype html>
        <html lang="en">
        <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>\(escapeHTML(title))</title>
        <style>
        :root{color-scheme:light dark;--bg:#f5f5f7;--card:#ffffff;--text:#1d1d1f;--muted:#6e6e73;--line:#e3e3e8;--accent:#0071e3;--code:#f5f5f7}
        @media (prefers-color-scheme:dark){:root{--bg:#000000;--card:#1c1c1e;--text:#f5f5f7;--muted:#98989d;--line:#2c2c2e;--accent:#0a84ff;--code:#2c2c2e}}
        *{box-sizing:border-box}
        html,body{margin:0;height:100%}
        body{background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;display:flex;align-items:center;justify-content:center;padding:40px 24px;-webkit-font-smoothing:antialiased}
        .card{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:38px 40px;max-width:620px;width:100%;text-align:center;box-shadow:0 12px 40px rgba(0,0,0,.08)}
        .logo{width:76px;height:76px;margin:0 auto 22px;border-radius:21px;background:linear-gradient(160deg,#4aa8ff,#0062cc);color:#fff;font-size:42px;line-height:74px;font-weight:700;box-shadow:0 8px 22px rgba(0,113,227,.28);user-select:none}
        h1{font-size:24px;letter-spacing:-.3px;margin:0 0 10px}
        p{color:var(--muted);margin:0}
        pre{text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;background:var(--code);border:1px solid var(--line);border-radius:10px;padding:12px;margin:18px 0 0;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--text)}
        .btn{display:inline-block;margin-top:22px;background:var(--accent);color:#fff;text-decoration:none;font-weight:600;padding:10px 18px;border-radius:10px}
        .spinner{width:22px;height:22px;margin:22px auto 0;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite}
        @keyframes spin{to{transform:rotate(360deg)}}
        @media (prefers-reduced-motion:reduce){.spinner{animation:none}}
        </style>
        </head>
        <body><main class="card"><div class="logo">↓</div><h1>\(escapeHTML(title))</h1><p>\(escapeHTML(message))</p>\(detailHTML)\(linkHTML)\(busyHTML)</main></body>
        </html>
        """
    }

    private static func escapeHTML(_ text: String) -> String {
        return text
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }
}
