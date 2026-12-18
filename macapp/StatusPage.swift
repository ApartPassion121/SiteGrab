import Foundation

enum StatusPage {
    static func html(title: String, message: String, detail: String = "",
                     linkTitle: String? = nil, linkHref: String? = nil, busy: Bool) -> String {
        let detailHTML = detail.isEmpty ? "" : "<pre tabindex=\"0\" role=\"region\" aria-label=\"Details\">\(escapeHTML(detail))</pre>"
        var linkHTML = ""
        if let linkTitle = linkTitle, let linkHref = linkHref, !linkHref.isEmpty {
            linkHTML = "<a class=\"btn\" href=\"\(escapeHTML(linkHref))\">\(escapeHTML(linkTitle))</a>"
        }
        let busyHTML = busy ? """
        <div class="progress" role="status" aria-live="polite">
          <div class="spinner" aria-hidden="true"></div>
          <span class="progress-text">Working…</span>
        </div>
        """ : ""
        return """
        <!doctype html>
        <html lang="en">
        <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="color-scheme" content="light dark">
        <meta name="theme-color" content="#f1f0ea" media="(prefers-color-scheme: light)">
        <meta name="theme-color" content="#111815" media="(prefers-color-scheme: dark)">
        <title>\(escapeHTML(title))</title>
        <style>
        :root{color-scheme:light;--bg:#f1f0ea;--card:#fcfbf7;--surface-2:#f4f2eb;--text:#1c2822;--muted:#5e6b63;--line:#d7dcd3;--accent:#1d5c48;--primary-bg:#1d5c48;--primary-hover:#164838;--on-accent:#fffdf7;--wash:rgba(29,92,72,.08);--shadow:0 1px 2px rgba(28,40,34,.05),0 20px 50px -28px rgba(28,40,34,.28);--font-display:"New York","Iowan Old Style","Palatino Linotype",Georgia,serif}
        @media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#111815;--card:#18221d;--surface-2:#131c17;--text:#f0f1e9;--muted:#a3afa7;--line:#2c3a32;--accent:#8fd3b6;--primary-bg:#9ad7bc;--primary-hover:#b4e6d0;--on-accent:#12251c;--wash:rgba(143,211,182,.08);--shadow:0 1px 2px rgba(0,0,0,.4),0 20px 50px -28px rgba(0,0,0,.65)}}
        *{box-sizing:border-box}
        html,body{margin:0;min-height:100%}
        body{min-height:100vh;background:radial-gradient(900px 500px at 85% -10%,var(--wash),transparent 65%),var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;display:flex;align-items:center;justify-content:center;padding:40px 24px;-webkit-font-smoothing:antialiased}
        .card{width:100%;max-width:600px;background:var(--card);border:1px solid var(--line);border-radius:20px;padding:32px 34px 34px;box-shadow:var(--shadow);text-align:left}
        .brand{display:flex;align-items:center;gap:12px;margin-bottom:26px}
        .logo{width:44px;height:44px;border-radius:13px 13px 13px 4px;background:linear-gradient(160deg,#2d7a60,#174736);color:#fffdf7;font:700 23px/42px -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;text-align:center;box-shadow:0 8px 20px -8px rgba(23,71,54,.55);user-select:none;flex-shrink:0}
        .brand span{font-weight:600;font-size:15px;color:var(--muted);letter-spacing:.01em}
        h1{font-family:var(--font-display);font-weight:600;font-size:30px;line-height:1.15;letter-spacing:-.02em;margin:0 0 10px;text-wrap:balance}
        p{color:var(--muted);margin:0;max-width:52ch;font-size:15px;line-height:1.55;text-wrap:pretty}
        pre{text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;background:var(--surface-2);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:18px 0 0;font:12px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--text)}
        .btn{display:inline-flex;align-items:center;justify-content:center;min-height:42px;margin-top:22px;background:var(--primary-bg);color:var(--on-accent);text-decoration:none;font-weight:600;padding:9px 18px;border-radius:10px;transition:background-color 160ms ease,transform 140ms cubic-bezier(.23,1,.32,1)}
        .btn:hover{background:var(--primary-hover)}
        .btn:active{transform:scale(.97)}
        .btn:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
        .progress{display:flex;align-items:center;gap:10px;margin-top:22px}
        .spinner{width:20px;height:20px;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite;flex-shrink:0}
        .progress-text{font-size:13px;color:var(--muted)}
        @keyframes spin{to{transform:rotate(360deg)}}
        @media (prefers-reduced-motion:reduce){.spinner{animation:none}.btn{transition:none}.btn:active{transform:none}}
        @media (forced-colors:active){.btn{border:1px solid ButtonText}}
        </style>
        </head>
        <body><main class="card"><div class="brand"><div class="logo" aria-hidden="true">↓</div><span>SiteGrab</span></div><h1>\(escapeHTML(title))</h1><p>\(escapeHTML(message))</p>\(detailHTML)\(linkHTML)\(busyHTML)</main></body>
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
