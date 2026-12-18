"""Checks for saved sites with several matching server profiles."""

from __future__ import annotations

import json
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from sitegrab import servers as servers_module
from sitegrab import site_profiles as site_profiles_module
from sitegrab import webui as webui_module
from tests.support import Results, attempt, profile_fields, site_item


def _make_saved_site(root, name, url, pages):
    """Make a saved site folder with a marker and a start page."""
    site = root / name
    site.mkdir(parents=True)
    for filename, text in pages:
        (site / filename).write_text("<h1>%s</h1>\n" % text, encoding="utf-8")
    (site / ".sitegrab").write_text(json.dumps({
        "url": url, "start": pages[0][0], "paths": {},
    }), encoding="utf-8")
    return site


def _other_folder(multi):
    """A folder outside the saved site, for a profile move check."""
    folder = multi.site.parent / "settings-multi-other"
    folder.mkdir()
    (folder / "index.html").write_text("<h1>Other</h1>\n", encoding="utf-8")
    return folder


class AmbiguousProfileSite:
    """A saved site with two server profiles that use its folder."""

    def __init__(self, tmp):
        base = Path(tempfile.mkdtemp(prefix="sitegrab-ambiguous-",
                                     dir=str(tmp)))
        root = base / "settings-multi-root"
        self.site = _make_saved_site(
            root, "multi-site", "https://multi.example/",
            (("index.html", "Multi home"), ("other.html", "Multi other"),
             ("third.html", "Multi third")))
        self._app = webui_module.App(str(root))
        self._manager = servers_module.ServerManager(str(base / "profiles"))
        self._first = self._manager.save(
            profile_fields(self.site, "Multi index", "index.html"))
        self._second = self._manager.save(
            profile_fields(self.site, "Multi other", "other.html"))
        self._app.servers = self._manager
        self.first_file = self._first["file"]
        self.second_file = self._second["file"]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._app.close_viewers()

    @contextmanager
    def _capture_starts(self):
        calls = []
        real_start = self._manager.start
        self._manager.start = (
            lambda file_name, relay=None:
            calls.append((file_name, relay))
            or {"file": file_name, "relay": relay})
        try:
            yield calls
        finally:
            self._manager.start = real_start

    @contextmanager
    def _pause_policy(self, entered, release):
        real_policy = self._app._site_profile_policy

        def wait_policy(site_dir):
            entered.set()
            release.wait(5)
            return real_policy(site_dir)

        self._app._site_profile_policy = wait_policy
        try:
            yield
        finally:
            release.set()
            self._app._site_profile_policy = real_policy

    def first_values(self, **overrides):
        return servers_module.profile_values(self._first, **overrides)

    def call(self, method, **payload):
        return getattr(self._app, method)(payload)

    def error(self, method, **payload):
        return attempt(lambda: self.call(method, **payload))

    def select(self, file_name):
        return self.call("select_site_server", site="multi-site",
                         file=file_name)

    def set_start(self, start):
        return self.call("set_site_start", name="multi-site", start=start)

    def marker(self):
        return json.loads((self.site / ".sitegrab").read_text(encoding="utf-8"))

    def write_marker(self, marker):
        (self.site / ".sitegrab").write_text(json.dumps(marker),
                                            encoding="utf-8")

    def snapshot(self):
        profiles = self._manager.profiles()
        return {
            "profiles": {item.get("file"): (item.get("folder"),
                                            item.get("start"))
                         for item in profiles},
            "starts": {item.get("file"): item.get("start")
                       for item in profiles},
            "recent": site_item(self._app, "multi-site"),
            "marker": self.marker(),
        }


def _check_blocked_changes(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        other = _other_folder(multi)
        before = multi.snapshot()
        errors = (
            multi.error("set_site_start", name="multi-site",
                        start="third.html"),
            multi.error("set_site_connection", name="multi-site",
                        connection="relay"),
            multi.error("save_server", site="multi-site",
                        **multi.first_values(start="third.html")),
            multi.error("save_server",
                        **profile_fields(multi.site, "Multi new"),
                        site="multi-site"),
            multi.error("save_server", site="multi-site",
                        **multi.first_values(folder=str(other),
                                             start="third.html")),
        )
        after = multi.snapshot()
        results.expect(
            "Several profiles need a selection before start page or connection changes",
            all("Choose one under Advanced" in error for error in errors[:4])
            and after["profiles"] == before["profiles"]
            and after["marker"] == before["marker"]
            and all(start != "third.html"
                    for _folder, start in after["profiles"].values()),
            repr((errors, before, after))[:320])
        results.expect(
            "A matching profile cannot move without a selection",
            "Choose one under Advanced" in errors[4]
            and after["profiles"] == before["profiles"],
            repr((errors[4], before["profiles"], after["profiles"]))[:280])


def _check_relay_choice(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        marker_before = multi.marker()
        outside = multi.site.parent.parent
        plain_folder = outside / "plain-outside"
        plain_folder.mkdir()
        (plain_folder / "page.txt").write_text("Plain\n", encoding="utf-8")
        plain_file = (multi.call(
            "save_server",
            **profile_fields(plain_folder, "Plain outside", start="page.txt")
        ).get("saved") or {}).get("file") or ""
        live_folder = outside / "live-outside"
        live_folder.mkdir()
        live_file = (multi.call(
            "save_server",
            **profile_fields(live_folder, "Live outside",
                             template="live-only", mode="open", start="",
                             target="https://live-outside.example/")
        ).get("saved") or {}).get("file") or ""
        try:
            with multi._capture_starts() as calls:
                multi.call("start_server", file=multi.first_file)
                site_profiles_module.set_site_connection(str(multi.site),
                                                         "relay")
                multi.call("start_server", file=multi.first_file)
                site_profiles_module.set_site_connection(str(multi.site),
                                                         "saved")
                multi.call("start_server", file=multi.second_file)
                site_profiles_module.set_site_server_file(
                    str(multi.site), multi.first_file)
                site_profiles_module.set_site_connection(str(multi.site),
                                                         "relay")
                multi.call("start_server", file=multi.first_file)
                multi.call("start_server", file=multi.second_file)
                multi.call("start_server", file=plain_file)
                multi.call("start_server", file=live_file)
        finally:
            multi.write_marker(marker_before)
        results.expect(
            "A profile start honors the site connection choice with ambiguous profiles",
            calls == [(multi.first_file, False),
                      (multi.first_file, True),
                      (multi.second_file, False),
                      (multi.first_file, True),
                      (multi.second_file, None),
                      (plain_file, None),
                      (live_file, None)]
            and multi.marker() == marker_before,
            repr((calls, multi.marker()))[:280])


def _check_selection_choice(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        initial = multi.snapshot()
        refused = attempt(lambda: multi.call(
            "open_target", target="site-path", path=str(multi.site), start=""))
        choice = multi.select(multi.first_file)
        urls = []
        real_open = servers_module.open_url
        servers_module.open_url = lambda url: urls.append(url) or True
        try:
            opened = multi.call(
                "open_target", target="site-path", path=str(multi.site),
                start="")
        finally:
            servers_module.open_url = real_open
        selected = multi.snapshot()["recent"]
        results.expect(
            "Several existing profiles let the user choose one",
            not initial["recent"].get("server_file")
            and initial["recent"].get("server_ambiguous") is True
            and initial["recent"].get("server_choices") == 2
            and "Several server profiles" in refused
            and choice.get("site", {}).get("server_file") == multi.first_file
            and selected.get("server_file") == multi.first_file
            and selected.get("server_ambiguous") is False
            and opened.get("server") == multi.first_file
            and bool(urls)
            and urls[-1].endswith("/index.html"),
            repr((initial["recent"], refused, choice.get("site"),
                  selected, opened, urls))[:240])


def _check_selected_start(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        multi.select(multi.first_file)
        saved = multi.set_start("third.html")
        starts = multi.snapshot()["starts"]
        results.expect(
            "A selected profile accepts start page changes",
            saved.get("site", {}).get("start") == "third.html"
            and starts.get(multi.first_file) == "third.html"
            and starts.get(multi.second_file) == "other.html",
            repr((saved.get("site"), starts))[:240])


def _check_stale_selection(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        multi.select(multi.first_file)
        multi.set_start("third.html")
        marker = multi.marker()
        marker["server"] = "missing.server"
        multi.write_marker(marker)
        before = multi.snapshot()
        error = attempt(lambda: multi.set_start("index.html"))
        after = multi.snapshot()
        results.expect(
            "A stale server choice still requires a profile selection",
            "Choose one under Advanced" in error
            and after["recent"].get("server_ambiguous") is True
            and after["starts"] == before["starts"]
            and after["marker"].get("server") == "missing.server"
            and after["marker"].get("preferred_start") == "third.html",
            repr((error, before["recent"], before["starts"], after["starts"],
                  after["marker"]))[:280])


def _check_standalone_policy(tmp, results):
    base = tmp / "standalone-profile-policy"
    site_dir = _make_saved_site(
        base, "site", "https://standalone.example/",
        (("index.html", "Home"), ("other.html", "Other")))
    manager = servers_module.ServerManager(str(base / "profiles"))
    first = manager.save(profile_fields(site_dir, "First"))
    second = manager.save(profile_fields(site_dir, "Second", "other.html"))
    policy = site_profiles_module.SiteProfilePolicy(str(site_dir), manager)
    errors = (
        attempt(lambda: policy.require_change("start page")),
        attempt(policy.require_open),
        attempt(lambda: policy.block_save({"folder": str(site_dir)})),
    )
    site_profiles_module.set_site_server_file(site_dir, first["file"])
    selected = site_profiles_module.SiteProfilePolicy(site_dir, manager)
    first_default = site_profiles_module.server_start_connection(
        first["file"], first)
    relay_default = site_profiles_module.server_start_connection(
        first["file"], dict(first, mode="relay"))
    site_profiles_module.set_site_connection(site_dir, "relay")
    first_choice = site_profiles_module.server_start_connection(
        first["file"], first)
    second_choice = site_profiles_module.server_start_connection(
        second["file"], second)
    results.expect(
        "The site profile policy works without the web interface",
        policy.ambiguous is True and policy.chosen is None
        and "Choose one under Advanced" in errors[0]
        and "Several server profiles" in errors[1]
        and "Choose one under Advanced" in errors[2]
        and selected.ambiguous is False
        and (selected.chosen or {}).get("file") == first["file"]
        and first_default is False and relay_default is True
        and first_choice is True and second_choice is None,
        repr((policy.ambiguous, errors, selected.chosen, first_default,
              relay_default, first_choice, second_choice))[:280])


def _check_site_state_lock(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        entered = threading.Event()
        release = threading.Event()
        second_attempted = threading.Event()
        second_done = threading.Event()
        first_errors = []
        second_errors = []

        def first():
            first_errors.append(
                attempt(lambda: multi.set_start("third.html")))

        def second():
            second_attempted.set()
            try:
                multi.select(multi.first_file)
            except Exception as exc:
                second_errors.append(str(exc))
            second_done.set()

        first_thread = threading.Thread(target=first, daemon=True)
        second_thread = threading.Thread(target=second, daemon=True)
        with multi._pause_policy(entered, release):
            try:
                first_thread.start()
                entered.wait(5)
                second_thread.start()
                second_attempted.wait(5)
                completed_early = second_done.wait(0.3)
                release.set()
                first_thread.join(5)
                second_thread.join(5)
            finally:
                release.set()
        selected = multi.snapshot()["recent"]
        results.expect(
            "Concurrent site changes wait for the site state lock",
            not completed_early
            and not first_thread.is_alive() and not second_thread.is_alive()
            and not second_errors
            and "Choose one under Advanced" in first_errors[0]
            and selected.get("server_file") == multi.first_file,
            repr((completed_early, first_errors, second_errors,
                  selected.get("server_file")))[:280])


def _check_concurrent_marker_updates(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        multi.select(multi.first_file)
        read_marker = threading.Event()
        release = threading.Event()
        second_attempted = threading.Event()
        real_site_marker = site_profiles_module.site_marker
        calls = []
        first_thread = None

        def paused_site_marker(site_dir):
            marker = real_site_marker(site_dir)
            if threading.current_thread() is first_thread:
                calls.append(site_dir)
                if len(calls) == 2:
                    read_marker.set()
                    release.wait(5)
            return marker

        site_profiles_module.site_marker = paused_site_marker
        errors = []

        def first():
            error = attempt(lambda: multi.set_start("third.html"))
            if error:
                errors.append(error)

        def second():
            second_attempted.set()
            try:
                multi.call("set_site_connection", name="multi-site",
                           connection="relay")
            except Exception as exc:
                errors.append(str(exc))

        first_thread = threading.Thread(target=first, daemon=True)
        second_thread = threading.Thread(target=second, daemon=True)
        try:
            first_thread.start()
            read_marker.wait(5)
            second_thread.start()
            second_attempted.wait(5)
            second_thread.join(0.3)
            blocked_second = second_thread.is_alive()
            release.set()
            first_thread.join(5)
            second_thread.join(5)
        finally:
            release.set()
            site_profiles_module.site_marker = real_site_marker
        final_marker = multi.marker()
        starts = multi.snapshot()["starts"]
        results.expect(
            "Concurrent marker changes keep both settings",
            blocked_second and not errors
            and not first_thread.is_alive() and not second_thread.is_alive()
            and final_marker.get("connection") == "relay"
            and final_marker.get("preferred_start") == "third.html"
            and starts.get(multi.first_file) == "third.html",
            repr((blocked_second, errors, final_marker, starts))[:280])


def _check_save_site_resolution(tmp, results):
    with AmbiguousProfileSite(tmp) as multi:
        other = _other_folder(multi)
        _make_saved_site(
            multi.site.parent, "other-site", "https://other.example/",
            (("index.html", "Other site"),))
        before = multi.snapshot()
        errors = (
            multi.error("save_server",
                        **multi.first_values(start="third.html")),
            multi.error("save_server", site="other-site",
                        **multi.first_values(start="third.html")),
            multi.error("save_server",
                        **profile_fields(multi.site, "Multi new")),
            multi.error("save_server",
                        **multi.first_values(folder=str(other),
                                             start="third.html")),
        )
        after = multi.snapshot()
        results.expect(
            "A server save finds the saved site without a site field",
            all("Choose one under Advanced" in error for error in errors)
            and after["profiles"] == before["profiles"]
            and after["marker"] == before["marker"],
            repr((errors, before["profiles"], after["profiles"],
                  after["marker"]))[:320])


def _check_saved_site_folder(tmp, results):
    base = tmp / "saved-site-folder-check"
    site = _make_saved_site(
        base, "site", "https://folder.example/",
        (("index.html", "Home"),))
    missing = base / "missing"
    plain = base / "plain"
    plain.mkdir()
    (plain / "note.txt").write_text("Plain\n", encoding="utf-8")
    link = base / "site-link"
    link.symlink_to(site)
    results.match(
        "Saved site folder checks handle whitespace and symlinks",
        (site_profiles_module.saved_site_folder(site),
         site_profiles_module.saved_site_folder("  %s  " % site),
         site_profiles_module.saved_site_folder(link),
         site_profiles_module.saved_site_folder(missing),
         site_profiles_module.saved_site_folder(plain),
         site_profiles_module.saved_site_folder("")),
        (str(site), str(site), str(link), "", "", ""),
        "saved site folder validation")


def _check_download_marker_settings(tmp, results):
    base = tmp / "download-marker-settings"
    site = _make_saved_site(
        base, "site", "https://download.example/",
        (("index.html", "Home"), ("next.html", "Next")))
    manager = servers_module.ServerManager(str(base / "profiles"))
    profile = manager.save(profile_fields(site, "Site server"))
    site_profiles_module.set_site_server_file(site, profile["file"])
    site_profiles_module.set_site_connection(site, "relay")
    merged = site_profiles_module.write_download_marker(site, {
        "url": "https://download.example/", "start": "next.html",
        "date": "2026-01-01 00:00", "paths": {},
    })
    on_disk = json.loads((site / ".sitegrab").read_text(encoding="utf-8"))
    results.expect(
        "A download marker keeps the saved site settings",
        merged == on_disk
        and on_disk.get("server") == profile["file"]
        and on_disk.get("connection") == "relay"
        and on_disk.get("start") == "next.html"
        and on_disk.get("url") == "https://download.example/",
        repr((merged, on_disk))[:280])


def run(tmp, check):
    results = Results(check)
    for scenario in (_check_blocked_changes, _check_relay_choice,
                     _check_selection_choice, _check_selected_start,
                     _check_stale_selection, _check_standalone_policy,
                     _check_site_state_lock, _check_concurrent_marker_updates,
                     _check_save_site_resolution, _check_saved_site_folder,
                     _check_download_marker_settings):
        scenario(tmp, results)
    return results.failures
