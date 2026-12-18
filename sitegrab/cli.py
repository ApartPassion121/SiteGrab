"""Command line interface for SiteGrab."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import zipfile

from . import __app_name__, __version__
from .engine import Crawler, Options, human_size, missing_message, skip_report


def default_out_root():
    return os.path.join(os.path.expanduser("~"), "Downloads", "SiteGrab")


class ProgressPrinter:
    def __init__(self, quiet=False):
        self.quiet = quiet
        self.tty = sys.stdout.isatty()
        self.counts = {"pages": 0, "files": 0, "bytes": 0, "errors": 0}
        self.current = ""

    def __call__(self, event):
        if self.quiet:
            return
        kind = event.get("type")
        if kind == "log":
            level = event.get("level", "info")
            message = event.get("message", "")
            if level == "file":
                self.current = message
                if not self.tty:
                    print("  " + message, flush=True)
            elif level == "skip":
                return
            elif level == "info":
                self._clear()
                print(message, flush=True)
            elif level in ("warn", "error"):
                self._clear()
                print(("! " if level == "warn" else "! error: ") + message, flush=True)
        elif kind == "progress":
            self.counts = event
            if self.tty:
                self._draw()

    def _draw(self):
        width = max(50, shutil.get_terminal_size((100, 24)).columns)
        counters = self.counts
        line = "  %d pages · %d files · %s · %d errors" % (
            counters.get("pages", 0),
            counters.get("files", 0),
            human_size(counters.get("bytes", 0)),
            counters.get("errors", 0),
        )
        if self.current:
            line += "  " + self.current
        if len(line) > width - 1:
            line = line[:width - 2] + "…"
        sys.stdout.write("\r" + line.ljust(width - 1))
        sys.stdout.flush()

    def done(self):
        self._clear()

    def _clear(self):
        if self.tty:
            width = max(50, shutil.get_terminal_size((100, 24)).columns)
            sys.stdout.write("\r" + " " * (width - 1) + "\r")
            sys.stdout.flush()


def zip_site(site_dir, base):
    """Zip a saved site without macOS metadata files."""
    archive = base + ".zip"
    root = os.path.realpath(site_dir)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for folder, dirs, files in os.walk(site_dir):
            dirs[:] = [name for name in dirs
                       if name not in ("__MACOSX", ".DS_Store")]
            for name in files:
                if name in ("__MACOSX", ".DS_Store"):
                    continue
                full = os.path.join(folder, name)
                try:
                    if os.path.commonpath([root, os.path.realpath(full)]) != root:
                        continue
                except ValueError:
                    continue
                rel = os.path.relpath(full, site_dir).replace(os.sep, "/")
                bundle.write(full, rel)
    return archive


def build_parser():
    parser = argparse.ArgumentParser(
        prog="sitegrab",
        description="Save a website to disk and read it later. Free.",
        epilog=("Examples:\n"
                "  sitegrab https://example.com --depth 3\n"
                "  sitegrab serve ./saved-site"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", nargs="?", help="website address to download")
    parser.add_argument("-o", "--out", default=None,
                        help="folder for saved sites (default: ~/Downloads/SiteGrab)")
    parser.add_argument("-d", "--depth", type=int, default=5,
                        help="links to follow (default: 5, 0 = one page and its "
                             "script or manifest pages)")
    parser.add_argument("-p", "--pages", type=int, default=500,
                        help="maximum number of pages (default: 500)")
    parser.add_argument("--max-files", type=int, default=5000,
                        help="maximum number of files (default: 5000)")
    parser.add_argument("-t", "--threads", type=int, default=8,
                        help="parallel downloads (default: 8)")
    parser.add_argument("-w", "--wait", type=float, default=0.0, metavar="SECS",
                        help="pause between requests, in seconds (default: 0)")
    parser.add_argument("-e", "--external", action="store_true",
                        help="also download images, styles and scripts from other sites")
    parser.add_argument("-i", "--include", action="append", default=[], metavar="REGEX",
                        help="only follow page links that match this pattern (repeatable)")
    parser.add_argument("-x", "--exclude", action="append", default=[], metavar="REGEX",
                        help="skip page links that match this pattern (repeatable)")
    parser.add_argument("--overwrite", action="store_true",
                        help="download again even if a file exists")
    parser.add_argument("--ignore-robots", "--no-robots", dest="ignore_robots",
                        action="store_true",
                        help="ignore robots.txt (only with permission from the "
                             "site owner)")
    parser.add_argument("--no-sitemap", action="store_true",
                        help="do not read sitemaps for more pages")
    parser.add_argument("--timeout", type=float, default=20.0,
                        help="seconds to wait for a server (default: 20)")
    parser.add_argument("--max-file-mb", type=int, default=200,
                        help="skip files larger than this (default: 200)")
    parser.add_argument("--user-agent", default=None,
                        help="name sent to web servers (default: Chrome on macOS)")
    parser.add_argument("--render-js", action="store_true",
                        help="open each page in headless Chrome first (slow; runs "
                             "page scripts and saves the files they load)")
    parser.add_argument("--render-timeout", type=float, default=30.0, metavar="SECS",
                        help="longest wait for one rendered page (default: 30)")
    parser.add_argument("--render-wait", type=float, default=1.0, metavar="SECS",
                        help="quiet time after a page loads (default: 1)")
    parser.add_argument("--render-scroll", action="store_true",
                        help="scroll each rendered page to load content that "
                             "appears on scroll (use with --render-js)")
    parser.add_argument("--interactive", action="store_true",
                        help="save tests from Java exercise forms for the local runner")
    parser.add_argument("--cookies", "--storage-state", dest="cookies_file",
                        default=None, metavar="FILE",
                        help="JSON cookie or browser storage-state file "
                             "(use with --render-js)")
    parser.add_argument("--browser", default=None, metavar="PATH",
                        help="Chrome program to use with --render-js")
    parser.add_argument("--zip", action="store_true",
                        help="make a zip file after the download")
    parser.add_argument("--open", action="store_true", dest="open_after",
                        help="serve and open the start page after the download")
    parser.add_argument("--gui", action="store_true",
                        help="start the local web interface")
    parser.add_argument("--serve", metavar="PATH", default=None,
                        help="old form: serve a saved site and open it "
                             "(use `sitegrab serve`)")
    parser.add_argument("--port", type=int, default=8765,
                        help="port for the web interface or old --serve "
                             "(default: 8765)")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the browser with --gui")
    parser.add_argument("-q", "--quiet", action="store_true", help="show less")
    parser.add_argument("--version", action="version",
                        version="%s %s" % (__app_name__, __version__))
    return parser


def build_serve_parser():
    parser = argparse.ArgumentParser(
        prog="sitegrab serve",
        description="Serve a saved site on localhost from this Mac.",
    )
    parser.add_argument("path", help="saved site folder or file")
    parser.add_argument("--port", type=int, default=8080,
                        help="port on localhost (default: 8080; 0 finds a free port)")
    parser.add_argument("--open", action="store_true",
                        help="open the saved start page in the browser")
    parser.add_argument("--isolate", action="store_true",
                        help="add cross-origin isolation headers for threaded "
                             "Wasm and SharedArrayBuffer (may block other sites' files)")
    parser.add_argument("--relay", action="store_true",
                        help="fetch files that are not saved from the saved site "
                             "itself (needs internet; keeps the replies)")
    parser.add_argument("--version", action="version",
                        version="%s %s" % (__app_name__, __version__))
    return parser


def serve_main(argv):
    parser = build_serve_parser()
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be 0 to 65535")
    from .serve import serve_cli
    return serve_cli(args.path, port=args.port,
                     open_browser=args.open, host="localhost",
                     exact_port=True, isolate=args.isolate,
                     relay=args.relay)


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["serve"]:
        return serve_main(arguments[1:])
    parser = build_parser()
    args = parser.parse_args(arguments)
    out_root = os.path.abspath(os.path.expanduser(args.out or default_out_root()))

    if args.serve:
        from .serve import serve_cli
        return serve_cli(args.serve, port=args.port,
                         open_browser=not args.no_browser)

    if args.gui:
        if args.depth < 0:
            parser.error("--depth must be 0 or more")
        from .webui import run_gui
        return run_gui(out_root, port=args.port,
                       open_browser=not args.no_browser,
                       prefill=args.url or "",
                       use_preferences=(args.out is None))

    if not args.url:
        parser.print_help()
        return 2
    if args.depth < 0:
        parser.error("--depth must be 0 or more")
    if args.pages < 1:
        parser.error("--pages must be 1 or more")
    if args.threads < 1:
        parser.error("--threads must be 1 or more")
    if args.max_file_mb < 1:
        parser.error("--max-file-mb must be 1 or more")
    if args.cookies_file and not args.render_js:
        parser.error("--cookies works only with --render-js")
    if args.render_scroll and not args.render_js:
        parser.error("--render-scroll works only with --render-js")

    options = Options(
        out_root=out_root,
        depth=args.depth,
        max_pages=args.pages,
        max_files=args.max_files,
        max_file_mb=args.max_file_mb,
        threads=min(args.threads, 32),
        delay=max(0.0, args.wait),
        external=args.external,
        overwrite=args.overwrite,
        include=tuple(args.include),
        exclude=tuple(args.exclude),
        robots=not args.ignore_robots,
        sitemap=not args.no_sitemap,
        timeout=max(1.0, args.timeout),
        render_js=args.render_js,
        render_scroll=args.render_scroll,
        render_timeout=max(5.0, args.render_timeout),
        render_wait=max(0.2, args.render_wait),
        cookies_file=args.cookies_file or "",
        browser=args.browser or "",
        interactive=args.interactive,
    )
    if args.user_agent:
        options.user_agent = args.user_agent

    try:
        crawler = Crawler(args.url, options, on_event=ProgressPrinter(args.quiet))
    except ValueError as exc:
        print("SiteGrab: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # bad regular expression and similar
        print("SiteGrab: %s" % exc, file=sys.stderr)
        return 2

    if not args.quiet:
        print("%s %s" % (__app_name__, __version__))
        print("From:  %s" % crawler.start_url)
        print("To:    %s" % crawler.site_dir)
        print("Depth: %d · pages: %d · workers: %d"
              % (options.depth, options.max_pages, options.threads))
        if options.render_js:
            print("Mode:  pages render in Chrome"
                  + (" and scroll" if options.render_scroll else ""))
        print()

    printer = crawler.on_event
    try:
        result = crawler.run()
    except KeyboardInterrupt:
        crawler.stop()
        result = None
    except (OSError, RuntimeError) as exc:
        print("SiteGrab: %s" % exc, file=sys.stderr)
        return 1
    finally:
        if isinstance(printer, ProgressPrinter):
            printer.done()

    if result is None:
        print("Stopped.")
        return 130

    if not args.quiet:
        print("Done in %.1f s" % result.seconds)
    if result.already_saved:
        print("Up to date: checked %d files and none changed." % result.unchanged)
        print("Some features may still need the original website.")
    elif result.pages:
        print("Download complete. Some features may still need the original website.")
        print("Saved %d %s, including %d %s (%s)"
              % (result.files, "file" if result.files == 1 else "files",
                 result.pages, "page" if result.pages == 1 else "pages",
                 human_size(result.bytes)))
    else:
        if result.files:
            print("Download complete. Some features may still need the original website.")
        print("Saved %d %s (%s)"
              % (result.files, "file" if result.files == 1 else "files",
                 human_size(result.bytes)))
    print(skip_report(result.skip_reasons))
    if result.skipped_messages:
        print("Skipped files:")
        for message in result.skipped_messages[:5]:
            print("  " + message)
        skipped_total = int(result.to_dict().get("skipped_total") or 0)
        remaining = skipped_total - min(5, len(result.skipped_messages))
        if remaining > 0:
            print("  ... and %d more." % remaining)
    mode_label = result.to_dict().get("render_mode_label")
    if mode_label:
        print("Mode used: %s." % mode_label)
    print("Folder: %s" % result.site_dir)
    if result.start_file:
        print("Start:  %s" % result.start_file)
    if result.errors:
        print("%d %s failed." % (result.errors, "link" if result.errors == 1 else "links"))
        for message in result.error_messages[:5]:
            print("  " + message)
        remaining = result.errors - min(5, len(result.error_messages))
        if remaining > 0:
            print("  ... and %d more. See the log." % remaining)
    if result.missing:
        print(missing_message(result.missing))
    if result.files or result.already_saved:
        check = result.live_check or {}
        reason = str(check.get("reason") or "").strip()
        if reason:
            print("Folder check: " + reason)
        live = list(check.get("live_requests") or [])
        if live:
            print("Possible live requests found by the folder check:")
            for item in live[:5]:
                print("  " + item)
            if len(live) > 5:
                print("  ... and %d more." % (len(live) - 5))
        else:
            print("The folder check found no live requests in the saved files.")
        print(check.get("hint") or "The folder check is a hint.")

    if args.zip and (result.files or result.already_saved):
        base = os.path.join(os.path.dirname(result.site_dir), result.site_key)
        try:
            archive = zip_site(result.site_dir, base)
            print("Zip:    %s" % archive)
        except OSError as exc:
            print("SiteGrab: could not make the zip file: %s" % exc, file=sys.stderr)

    if args.open_after and result.start_file:
        from .serve import serve_cli
        return serve_cli(result.site_dir, port=args.port, open_browser=True)

    if result.missing or (result.files == 0 and not result.already_saved):
        return 1
    return 0
