"""#52: the local server answers only requests for localhost, and serve_report.sh never leaves
an unprotected one (python3 -m http.server, as video-lens 5.6 started it) in charge.

Every server here listens on a free port, never on 8765.
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_e2e import (GALLERY_SCRIPT_DIR, REPO_ROOT, SCRIPT_DIR, _free_port, _hide_lsof, _render_sample,  # noqa: E402
                      _serve, _stop_served, _stray_server)

SERVER = SCRIPT_DIR / "library_server.py"
needs_lsof = pytest.mark.skipif(not shutil.which("lsof"), reason="takeover needs lsof to name the holder")


def ask(port, path="/", host="", method="GET", **headers):
    """(status, headers, body). `host` None sends no Host header, a tuple sends several."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        hosts = () if host is None else host if isinstance(host, tuple) else (host or f"localhost:{port}",)
        for h in hosts:
            conn.putheader("Host", h)
        for name, value in headers.items():
            conn.putheader(name.replace("_", "-"), value)
        conn.endheaders()
        r = conn.getresponse()
        return r.status, r.headers, r.read()
    finally:
        conn.close()


def rebindable(port, path):
    return ask(port, path, host="evil.example")[0] != 403


@pytest.fixture
def served(tmp_path):
    """Serve files with serve_report.sh; stops its server afterwards."""
    port = _free_port()
    library = tmp_path / "my library"
    (library / "reports").mkdir(parents=True)
    report = library / "reports" / "2026-01-01-video-lens_x.html"
    _render_sample(report)
    yield port, library, report
    _stop_served(tmp_path)


@pytest.fixture
def plain(tmp_path, served):
    """What video-lens 5.6 ran: python3 -m http.server, unknown to the PID file."""
    procs = []

    def start(directory):
        procs.append(_stray_server(directory, served[0]))
        return procs[-1]
    yield start
    for p in procs:
        p.kill()
        p.wait()


# ── a library reached through a link ─────────────────────────────────────────

@pytest.mark.parametrize("as_seen", ["resolved", "linked"])
def test_a_linked_library_opens_its_reports(tmp_path, served, as_seen):
    """VIDEO_LENS_DIR may be a link: the renderer then prints the resolved path of the report."""
    port, library, report = served
    link = tmp_path / "linked [1] library"
    link.symlink_to(library)
    path = report.resolve() if as_seen == "resolved" else link / "reports" / report.name
    r = subprocess.run(["bash", str(SCRIPT_DIR / "serve_report.sh"), str(path), str(link)],
                       capture_output=True, text=True, timeout=15,
                       env={**os.environ, "NO_BROWSER": "1", "XDG_CACHE_HOME": str(tmp_path / "cache"),
                            "VIDEO_LENS_PORT": str(port)})
    assert r.returncode == 0, r.stderr
    assert ask(port, f"/reports/{report.name}")[0] == 200


# ── the Host check ───────────────────────────────────────────────────────────

def test_only_this_machines_names_are_answered(tmp_path, served):
    port, _, report = served
    assert _serve(report, port, tmp_path).returncode == 0
    path = f"/reports/{report.name}"
    for host in (f"localhost:{port}", f"127.0.0.1:{port}", "localhost", "127.0.0.1", f"LocalHost:{port}"):
        assert ask(port, path, host)[0] == 200, host
    for host in ("evil.example", f"evil.example:{port}", f"localhost:{port + 1}", "localhost.evil.example",
                 f"localhost@evil.example:{port}", "0.0.0.0", "", None, (f"localhost:{port}", "evil.example")):
        host = ("",) if host == "" else host
        for method in ("GET", "HEAD", "POST"):
            status, _, body = ask(port, path, host, method)
            assert status == 403 and b"E2E test" not in body, (host, method)


def test_otherwise_it_answers_as_http_server_does(tmp_path, served):
    port, library, report = served
    for name in ("manifest.json", "a.css", "a.js", "a.svg", "a.png", "a.woff2", "a.txt", "a.unknown"):
        (library / name).write_text("{}", encoding="utf-8")
    assert _serve(report, port, tmp_path).returncode == 0
    plain_port = _free_port()
    stock = _stray_server(library, plain_port)
    try:
        modified = ask(port, "/manifest.json")[1]["Last-Modified"]
        requests = [("GET", "/", {}), ("GET", "/reports", {}), ("GET", "/nope", {}), ("GET", "/../../etc/hosts", {}),
                    ("POST", "/", {}), ("GET", "/manifest.json?x=1", {}),
                    ("GET", "/manifest.json", {"If_Modified_Since": modified}),
                    *((m, f"/{p.name}", {}) for m in ("GET", "HEAD") for p in library.iterdir())]
        for method, path, headers in requests:
            ours, theirs = (ask(p, path, method=method, **headers) for p in (port, plain_port))
            assert ours[0] == theirs[0] and ours[2] == theirs[2], (method, path)
            for name in ("Content-Type", "Content-Length", "Last-Modified", "Location"):
                assert ours[1][name] == theirs[1][name], (method, path, name)
        assert ask(port, "/manifest.json", If_Modified_Since=modified)[0] == 304
    finally:
        stock.kill()
        stock.wait()


def test_it_binds_nothing_but_loopback(tmp_path):
    r = subprocess.run([sys.executable, str(SERVER), "http.server", str(_free_port()), "--bind", "0.0.0.0",
                        "--directory", str(tmp_path)], capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "--bind" in r.stderr


# ── reports, gallery and Recommendations load through it ─────────────────────

def test_report_gallery_and_recs_load(tmp_path, served, monkeypatch):
    port, library, report = served
    subprocess.run([sys.executable, str(GALLERY_SCRIPT_DIR / "build_index.py"), "--dir", str(library)],
                   check=True, capture_output=True, timeout=30)
    recs_page = library / "recs" / "2026-01-01-made-up.html"
    recs_page.parent.mkdir()
    recs_page.write_text("<html><!--" + "x" * 5000 + "--></html>", encoding="utf-8")

    assert _serve(report, port, tmp_path).returncode == 0
    assert ask(port, f"/reports/{report.name}")[2] == report.read_bytes()
    r = _serve(library / "index.html", port, tmp_path)      # the gallery skill's call, over our own server
    assert r.returncode == 0, r.stderr
    assert ask(port, "/index.html")[2] == (library / "index.html").read_bytes()
    status, headers, body = ask(port, "/manifest.json")
    assert (status, headers["Content-Type"], json.loads(body)["count"]) == (200, "application/json", 1)

    monkeypatch.syspath_prepend(str(REPO_ROOT / "skills" / "video-lens-recs" / "scripts"))
    import page
    for name, value in {"VIDEO_LENS_DIR": library, "VIDEO_LENS_PORT": port, "NO_BROWSER": 1,
                        "XDG_CACHE_HOME": tmp_path / "cache"}.items():
        monkeypatch.setenv(name, str(value))
    lines, url = page.serve(recs_page)
    assert lines == [f"HTML_REPORT: {recs_page}"]
    assert url == f"http://localhost:{port}/recs/{recs_page.name}"
    assert ask(port, f"/recs/{recs_page.name}")[2] == recs_page.read_bytes()
    assert not rebindable(port, "/manifest.json")


# ── taking over what 5.6 left running ────────────────────────────────────────

@needs_lsof
def test_a_plain_server_for_this_folder_is_replaced(tmp_path, served, plain):
    """It already returns this report, but reusing it would leave the library open."""
    port, library, report = served
    old = plain(library)
    path = f"/reports/{report.name}"
    assert rebindable(port, path)
    r = _serve(report, port, tmp_path)
    assert r.returncode == 0, r.stderr
    assert old.wait(timeout=5) is not None
    assert ask(port, path)[0] == 200 and not rebindable(port, path)


@pytest.mark.parametrize("hide_lsof", [False, True], ids=["lsof", "no-lsof"])
def test_a_plain_server_from_the_pid_file_is_replaced(tmp_path, served, plain, hide_lsof):
    port, library, report = served
    old = plain(library)
    pid_file = tmp_path / "cache" / "video-lens" / "server.pid"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text(f"{old.pid}\n")
    r = _serve(report, port, tmp_path, path_prefix=_hide_lsof(tmp_path) if hide_lsof else None)
    assert r.returncode == 0, r.stderr
    assert old.wait(timeout=5) is not None
    assert not rebindable(port, f"/reports/{report.name}")


def test_a_plain_server_without_a_name_is_refused(tmp_path, served, plain):
    """Without lsof nothing can stop it, and reusing it would leave the library open."""
    port, library, report = served
    old = plain(library)
    r = _serve(report, port, tmp_path, path_prefix=_hide_lsof(tmp_path))
    assert r.returncode == 1 and "HTML_REPORT:" not in r.stdout
    assert "ERROR:SERVE_PORT_BUSY" in r.stderr and "other web sites" in r.stderr
    assert old.poll() is None


@needs_lsof
def test_a_plain_server_for_a_longer_folder_name_is_left_alone(tmp_path, served, plain):
    port, library, report = served
    other = library.with_name("my library copy")
    other.mkdir()
    old = plain(other)
    r = _serve(report, port, tmp_path)
    assert r.returncode == 1 and "ERROR:SERVE_PORT_BUSY" in r.stderr
    assert old.poll() is None


def test_serve_report_of_5_6_recognises_the_new_server(tmp_path, served):
    """Mixed installs: these are the two tests of the released script, on the real command line."""
    port, library, report = served
    assert _serve(report, port, tmp_path).returncode == 0
    pid = (tmp_path / "cache" / "video-lens" / "server.pid").read_text().strip()
    args = subprocess.run(["ps", "-p", pid, "-o", "args="], capture_output=True, text=True).stdout.strip()
    old_checks = 'grep -q "http.server.*$2" <<< "$1" && [[ "$1" == *http.server* && " $1 " == *" $3 "* ]]'
    assert subprocess.run(["bash", "-c", old_checks, "bash", args, str(port), str(library)]).returncode == 0, args
