"""Checks for the Chrome render default and basic-mode fallback."""

from __future__ import annotations

from sitegrab import engine as engine_module
from sitegrab import webui as webui_module


def run(tmp, check):
    failures = []
    captured = {}
    real_crawler = webui_module.Crawler
    real_find_browser = webui_module.render.find_browser

    class FakeCrawler:
        def __init__(self, target, options, on_event=None):
            self.target = target
            self.options = options
            captured["render_js"] = options.render_js
            captured["render_scroll"] = options.render_scroll

        def run(self):
            return engine_module.Result(
                site_dir="", start_file="", site_key="example.com",
                pages=1, files=1, bytes=10, seconds=0.1,
                render_mode="chrome" if self.options.render_js else "basic",
            )

        def discover_pages(self):
            return {"url": self.target, "pages": [
                {"url": self.target, "path": "/", "section": "/"},
            ], "total": 1, "limited": False, "note": "", "stopped": False}

    def log_text(app):
        return " ".join(str(item.get("message", "")) for item in app.log)

    webui_module.Crawler = FakeCrawler
    webui_module.render.find_browser = lambda explicit="": "/chrome"
    try:
        default_app = webui_module.App(str(tmp / "render-default"))
        default_app.start_job({"url": "https://example.com/"})
        default_app.thread.join(timeout=10)
        default_on = captured.get("render_js")
        default_scroll = captured.get("render_scroll")
        default_result = default_app.result or {}
        default_logs = log_text(default_app)
        scroll_app = webui_module.App(str(tmp / "render-scroll"))
        scroll_app.start_job({"url": "https://example.com/",
                              "render_scroll": True})
        scroll_app.thread.join(timeout=10)
        scroll_on = captured.get("render_js")
        scroll_flag = captured.get("render_scroll")
        off_app = webui_module.App(str(tmp / "render-off"))
        off_app.start_job({"url": "https://example.com/",
                           "render_js": False, "render_scroll": True})
        off_app.thread.join(timeout=10)
        off_on = captured.get("render_js")
        off_scroll = captured.get("render_scroll")
        off_result = off_app.result or {}
        off_logs = log_text(off_app)
        webui_module.render.find_browser = lambda explicit="": ""
        discover_app = webui_module.App(str(tmp / "render-discover-fallback"))
        discover_app.start_discover({"url": "https://example.com/",
                                     "render_scroll": True})
        discover_app.thread.join(timeout=10)
        discover_on = captured.get("render_js")
        discover_scroll = captured.get("render_scroll")
        discover_logs = log_text(discover_app)
        discover_result = discover_app.discovery or {}
        queue_app = webui_module.App(str(tmp / "render-queue-fallback"))
        queue_app.add_to_queue({"url": "https://example.com/",
                                "render_js": True, "render_scroll": True})
        queue_app.thread.join(timeout=10)
        queue_logs = log_text(queue_app)
        queue_result = queue_app.result or {}
        resume_app = webui_module.App(str(tmp / "render-resume-fallback"))
        resume_app.paused = {
            "url": "https://example.com/",
            "payload": {"url": "https://example.com/", "render_js": True,
                        "render_scroll": True},
            "action": "download", "counts": {}, "result": None,
            "started": None, "finished": None,
        }
        resume_app.resume_job()
        resume_app.thread.join(timeout=10)
        resume_logs = log_text(resume_app)
        resume_result = resume_app.result or {}
        fallback_app = webui_module.App(str(tmp / "render-fallback"))
        fallback_app.start_job({"url": "https://example.com/",
                                "render_scroll": True})
        fallback_app.thread.join(timeout=10)
        fallback_on = captured.get("render_js")
        fallback_scroll = captured.get("render_scroll")
        fallback_logs = log_text(fallback_app)
        fallback_result = fallback_app.result or {}
    finally:
        webui_module.Crawler = real_crawler
        webui_module.render.find_browser = real_find_browser
    if not check("Chrome render is on by default in the app",
                 default_on is True, repr(default_on)):
        failures.append("render default on")
    if not check("scroll option is off by default in the app",
                 default_scroll is False, repr(default_scroll)):
        failures.append("scroll default off")
    if not check("scroll option passes to the crawler with Chrome render",
                 scroll_on is True and scroll_flag is True,
                 "render=%r scroll=%r" % (scroll_on, scroll_flag)):
        failures.append("scroll option handoff")
    if not check("Chrome render tick can be cleared",
                 off_on is False and off_scroll is False,
                 "render=%r scroll=%r" % (off_on, off_scroll)):
        failures.append("render explicit off")
    if not check("discovery warning says the download will use basic mode",
                 discover_on is False and discover_scroll is False
                 and "Chrome is unavailable; the download will use basic mode." in discover_logs
                 and "Chrome is unavailable; the download will use basic mode." in str(discover_result.get("note") or "")
                 and "saved without Chrome" not in discover_logs
                 and "were saved without Chrome" not in discover_logs
                 and discover_result.get("total") == 1,
                 repr((discover_logs[-200:], discover_result.get("total")))):
        failures.append("render discovery warning")
    if not check("queued and resumed downloads report basic mode",
                 queue_result.get("render_mode_label") == "Basic mode"
                 and "Chrome is unavailable; the download will use basic mode." in queue_logs
                 and "Mode used: Basic mode." in queue_logs
                 and resume_result.get("render_mode_label") == "Basic mode"
                 and "Chrome is unavailable; the download will use basic mode." in resume_logs
                 and "Mode used: Basic mode." in resume_logs,
                 repr((queue_result.get("render_mode_label"),
                       resume_result.get("render_mode_label")))):
        failures.append("render queue resume mode")
    if not check("download result reports the mode that was used",
                 default_result.get("render_mode") == "chrome"
                 and default_result.get("render_mode_label") == "Chrome render"
                 and "Mode used: Chrome render." in default_logs
                 and off_result.get("render_mode") == "basic"
                 and off_result.get("render_mode_label") == "Basic mode"
                 and "Mode used: Basic mode." in off_logs,
                 repr((default_result.get("render_mode_label"),
                       off_result.get("render_mode_label")))):
        failures.append("render mode report")
    if not check("missing Chrome falls back to basic mode",
                 fallback_on is False and fallback_scroll is False
                 and fallback_result.get("render_mode") == "basic"
                 and fallback_result.get("render_mode_label") == "Basic mode"
                 and "Chrome is unavailable; the download will use basic mode." in fallback_logs
                 and "Mode used: Basic mode." in fallback_logs
                 and "saved without Chrome" not in fallback_logs,
                 repr((fallback_logs[-200:], fallback_result.get("render_mode")))):
        failures.append("render missing chrome")

    return failures
