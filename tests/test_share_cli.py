"""033 §6 (P3): share_report.py against the fake share service.

Every test runs with HOME, XDG_CONFIG_HOME and XDG_DATA_HOME in a temp dir, a report
rendered from the golden payload into <HOME>/Downloads/video-lens/reports/, and
VIDEO_LENS_SHARE_URL pointing at tests/fake_share_service.py. All stdout and stderr is
collected, and at teardown no manage key from the registry may appear in it.
"""
import json
import os
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "skills" / "video-lens" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_report as rr  # noqa: E402
import share_report as sr  # noqa: E402
from fake_share_service import CONTRACT, FakeShareService  # noqa: E402

TERMS = CONTRACT["terms"]
GOLDEN = REPO_ROOT / "tests" / "golden"


@pytest.fixture(scope="module")
def service():
    with FakeShareService() as fake:
        yield fake


@pytest.fixture
def fake(service):
    with service.state.lock:
        service.state.reset()
    return service


class Env:
    def __init__(self, home: Path, fake, capsys):
        self.home = home
        self.fake = fake
        self.capsys = capsys
        self.outputs: list[str] = []
        self.reports = home / "Downloads" / "video-lens" / "reports"
        self.reports.mkdir(parents=True)

    def run(self, *argv):
        code = sr.main([str(a) for a in argv])
        cap = self.capsys.readouterr()
        self.outputs += [cap.out, cap.err]
        return code, cap.out, cap.err

    def report(self, name="2026-01-01-video-lens-bjdBVZa66oU.html", **overrides) -> Path:
        payload = json.loads((GOLDEN / "share_payload.json").read_text(encoding="utf-8"))
        payload.update(overrides)
        path = self.reports / name
        rr.render_from_payload(payload, str(path))
        return path

    def config(self) -> dict:
        return json.loads(sr.config_path().read_text(encoding="utf-8"))

    def registry(self) -> list:
        return json.loads(sr.registry_path().read_text(encoding="utf-8"))["shares"]

    def accept(self):
        assert self.run("terms", "--accept")[0] == 0

    def api_log(self) -> list:
        with self.fake.state.lock:
            return [f"{e['method']} {e['path']} {e['status']}" for e in self.fake.state.log]

    def fault(self, **spec):
        with self.fake.state.lock:
            self.fake.state.faults.append({"times": 1, "match": "", **spec})


@pytest.fixture
def env(tmp_path, monkeypatch, fake, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("VIDEO_LENS_SHARE_URL", fake.url)
    monkeypatch.setattr(rr, "METADATA_DIR", tmp_path / "metadata")
    monkeypatch.setattr(sr.time, "sleep", lambda _s: None)
    e = Env(home, fake, capsys)
    yield e
    keys = [s.get("manageKey") for s in (e.registry() if sr.registry_path().exists() else [])]
    with fake.state.lock:
        keys += [k for k in getattr(fake, "_issued", [])]
    text = "".join(e.outputs)
    for key in filter(None, keys):
        assert key not in text, "a manage key reached the output"


@pytest.fixture(autouse=True)
def record_issued_keys(monkeypatch, fake):
    """Keep every manage key the fake hands out, so deleted shares are checked too."""
    fake._issued = []
    real = sr._once

    def spy(method, url, data, headers, timeout):
        resp = real(method, url, data, headers, timeout)
        if isinstance(resp.body.get("manageKey"), str):
            fake._issued.append(resp.body["manageKey"])
        return resp

    monkeypatch.setattr(sr, "_once", spy)


def lines(text: str, prefix: str) -> list[str]:
    return [line[len(prefix):].strip() for line in text.splitlines() if line.startswith(prefix)]


# ── share, re-share, --new-link ──────────────────────────────────────────────

def test_share_creates_a_link(env):
    env.accept()
    path = env.report()
    code, out, err = env.run("report", path)
    assert code == 0, err
    (url,), (share_id,) = lines(out, "SHARE_URL:"), lines(out, "SHARE_ID:")
    assert url == f"{env.fake.url}/s/{share_id}/"
    assert share_id in env.fake.state.shares
    (entry,) = env.registry()
    assert entry["id"] == share_id and entry["url"] == url
    assert entry["source"] == os.path.realpath(path)
    assert entry["payload_sha"] == env.fake.state.shares[share_id]["sha"]
    assert {"manageKey", "created", "updated"} <= set(entry)
    assert stat.S_IMODE(sr.registry_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(sr.config_path().stat().st_mode) == 0o600


def test_share_sends_install_header_and_user_agent(env, monkeypatch):
    env.accept()
    seen = []
    real = sr._once
    monkeypatch.setattr(sr, "_once", lambda m, u, d, h, t: (seen.append((m, h, d)), real(m, u, d, h, t))[1])
    env.run("report", env.report())
    method, headers, data = seen[-1]
    install = env.config()["install"]
    assert method == "POST"
    assert headers["X-VL-Install"] == install
    assert "install" not in json.loads(data)
    assert json.loads(data)["terms"] == TERMS
    assert headers["User-Agent"] == f"video-lens-share/{sr.skill_version()}"
    assert sr.skill_version() not in ("", "0")


def test_reshare_keeps_the_id_and_updates(env):
    env.accept()
    path = env.report()
    _, out1, _ = env.run("report", path)
    first = lines(out1, "SHARE_ID:")[0]
    old_sha = env.fake.state.shares[first]["sha"]

    code, out2, err = env.run("report", path)          # unchanged: PUT, same ID
    assert code == 0, err
    assert lines(out2, "SHARE_ID:") == [first]

    env.report(TAKEAWAY="A different takeaway.")        # same file, new content
    code, out3, err = env.run("report", path)
    assert code == 0, err
    assert lines(out3, "SHARE_ID:") == [first]
    assert env.fake.state.shares[first]["sha"] != old_sha
    assert env.registry()[0]["payload_sha"] == env.fake.state.shares[first]["sha"]
    assert len(env.fake.state.shares) == 1 and len(env.registry()) == 1
    assert [x.split()[0] for x in env.api_log() if "/shares" in x] == ["POST", "PUT", "PUT"]


def test_new_link_creates_a_fresh_share_and_deletes_the_old(env):
    env.accept()
    path = env.report()
    _, out1, _ = env.run("report", path)
    old = lines(out1, "SHARE_ID:")[0]
    code, out2, err = env.run("report", path, "--new-link")
    assert code == 0, err
    new = lines(out2, "SHARE_ID:")[0]
    assert new != old
    assert set(env.fake.state.shares) == {new}
    assert [s["id"] for s in env.registry()] == [new]


def test_new_link_keeps_the_old_key_when_the_old_link_cannot_be_deleted(env):
    env.accept()
    path = env.report()
    old = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    env.fault(status=500, error="internal", times=20, match="DELETE")
    code, out, err = env.run("report", path, "--new-link")
    assert code == 0 and f"the old link {old} could not be deleted" in err
    new = lines(out, "SHARE_ID:")[0]
    assert {s["id"] for s in env.registry()} == {old, new}
    with env.fake.state.lock:
        env.fake.state.faults.clear()
    assert lines(env.run("report", path)[1], "SHARE_ID:") == [new]      # the report's link is the new one
    assert lines(env.run("revoke", old)[1], "REVOKED:") == [old]
    assert set(env.fake.state.shares) == {new}


def test_two_reports_get_two_links(env):
    env.accept()
    a = lines(env.run("report", env.report("a.html"))[1], "SHARE_ID:")
    b = lines(env.run("report", env.report("b.html"))[1], "SHARE_ID:")
    assert a != b and len(env.registry()) == 2


# ── install ID ───────────────────────────────────────────────────────────────

def test_install_id_is_created_once_at_the_first_upload(env):
    env.accept()
    assert "install" not in env.config()
    env.run("report", env.report("a.html"))
    install = env.config()["install"]
    assert sr.ID_RE.fullmatch(install)
    env.run("report", env.report("b.html"))
    env.run("report", env.report("a.html"))
    env.run("offer", "off")
    assert env.config()["install"] == install
    assert {s["install"] for s in env.fake.state.shares.values()} == {install}


def test_deleting_the_config_gives_a_new_install_id(env):
    env.accept()
    env.run("report", env.report())
    first = env.config()["install"]
    sr.config_path().unlink()
    env.accept()
    env.run("report", env.report("b.html"))
    assert env.config()["install"] != first


# ── revoke and list ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("by", ["id", "url", "path"])
def test_revoke(env, by):
    env.accept()
    path = env.report()
    _, out, _ = env.run("report", path)
    share_id, url = lines(out, "SHARE_ID:")[0], lines(out, "SHARE_URL:")[0]
    target = {"id": share_id, "url": url, "path": str(path)}[by]
    code, out, err = env.run("revoke", target)
    assert code == 0, err
    assert lines(out, "REVOKED:") == [share_id]
    assert share_id not in env.fake.state.shares
    assert env.registry() == []


def test_revoke_an_id_that_starts_with_a_dash(env):
    env.accept()
    path = env.report()
    old = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    dash_id = "-" + old[1:]
    with env.fake.state.lock:
        env.fake.state.shares[dash_id] = env.fake.state.shares.pop(old)
    shares = env.registry()
    shares[0]["id"] = dash_id
    sr.save_registry(shares)
    code, out, err = env.run("revoke", dash_id)
    assert code == 0, err
    assert out.strip() == f"REVOKED: {dash_id}"
    assert env.fake.state.shares == {}


def test_revoke_unknown_target(env):
    code, _, err = env.run("revoke", "A" * 22)
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")


def test_revoke_when_the_service_already_deleted_it(env):
    env.accept()
    share_id = lines(env.run("report", env.report())[1], "SHARE_ID:")[0]
    del env.fake.state.shares[share_id]
    code, out, _ = env.run("revoke", share_id)
    assert code == 0 and lines(out, "REVOKED:") == [share_id]
    assert env.registry() == []


def test_list_states(env):
    env.accept()
    a, b, c = env.report("a.html"), env.report("b.html"), env.report("c.html")
    ids = [lines(env.run("report", p)[1], "SHARE_ID:")[0] for p in (a, b, c)]
    env.fake.state.shares[ids[0]]["views"] = {"loads": 7, "visitors": 3}
    with b.open("a", encoding="utf-8") as f:
        f.write("\n")
    with env.fake.state.lock:
        env.fake.state.op("takedown", {"id": ids[2], "reason": "spam"})

    code, out, err = env.run("list")
    assert code == 0, err
    rows = {r.split()[0]: r.split(maxsplit=5) for r in lines(out, "SHARE:")}
    assert rows[ids[0]][1:5] == ["3", "7", rows[ids[0]][3], "current"]
    assert rows[ids[0]][5] == 'What are skills? & <why> "quotes"'
    assert len(rows[ids[0]][3]) == 10 and rows[ids[0]][3][4] == "-"
    assert rows[ids[1]][1:3] == ["0", "0"] and rows[ids[1]][4] == "outdated"
    assert rows[ids[2]][4] == "removed:spam"


def test_list_reads_an_old_service_answer(env):
    """A service from before 045 answered views as one number: the loads."""
    env.accept()
    share_id = lines(env.run("report", env.report())[1], "SHARE_ID:")[0]
    env.fake.state.shares[share_id]["views"] = 5
    rows = [r.split(maxsplit=5) for r in lines(env.run("list")[1], "SHARE:")]
    assert rows[0][1:3] == ["0", "5"]


def test_list_shows_the_takedown_reason_and_gone(env):
    env.accept()
    a, b = env.report("a.html"), env.report("b.html")
    ids = [lines(env.run("report", p)[1], "SHARE_ID:")[0] for p in (a, b)]
    with env.fake.state.lock:
        env.fake.state.op("takedown", {"id": ids[0], "reason": "copyright"})
    del env.fake.state.shares[ids[1]]   # deleted elsewhere: the service answers 401
    code, out, err = env.run("list")
    assert code == 0, err
    rows = {r.split()[0]: r.split(maxsplit=5) for r in lines(out, "SHARE:")}
    assert rows[ids[0]][4] == "removed:copyright"
    assert rows[ids[1]][4] == "gone"


def test_list_empty(env):
    code, out, _ = env.run("list")
    assert code == 0 and out.strip() == "SHARES: none"


# ── concurrent runs ──────────────────────────────────────────────────────────

# Runs the client in its own process, once the "go" file exists, and dawdles after every read of
# the registry: without the lock each run then writes back the list it read before the others wrote.
SLOW_CLIENT = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
import share_report as sr
read = sr.load_registry
def slow_read():
    shares = read()
    time.sleep(0.3)
    return shares
sr.load_registry = slow_read
print("ready", flush=True)
while not os.path.exists(sys.argv[2]):
    time.sleep(0.01)
sys.exit(sr.main(sys.argv[3:]))
"""


def run_at_once(tmp_path, *commands):
    go = tmp_path / "go"
    procs = [subprocess.Popen([sys.executable, "-c", SLOW_CLIENT, str(SCRIPTS), str(go), *map(str, c)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for c in commands]
    for p in procs:
        assert p.stdout.readline() == "ready\n"
    go.touch()
    done = [(*p.communicate(timeout=30), p.returncode) for p in procs]
    assert [code for _, _, code in done] == [0] * len(procs), done
    return done


def test_concurrent_runs_keep_every_manage_key(env, tmp_path):
    """#17: new links, an update, a replacement and a revoke at the same moment."""
    env.accept()
    updated, replaced, revoked = (env.report(f"{n}.html") for n in ("updated", "replaced", "revoked"))
    ids = {p: lines(env.run("report", p)[1], "SHARE_ID:")[0] for p in (updated, replaced, revoked)}
    new = [env.report(f"new{i}.html") for i in range(3)]
    done = run_at_once(tmp_path, *(["report", p] for p in new), ["report", updated],
                       ["report", replaced, "--new-link"], ["revoke", revoked])
    env.outputs += [text for out, err, _ in done for text in (out, err)]
    entries = {s["id"]: s for s in env.registry()}
    assert set(entries) == set(env.fake.state.shares)      # every live link can still be revoked
    assert {s["source"] for s in entries.values()} == {os.path.realpath(p) for p in (*new, updated, replaced)}
    assert ids[updated] in entries and ids[replaced] not in entries
    for share_id in entries:
        assert env.run("revoke", share_id)[0] == 0
    assert env.fake.state.shares == {}


def test_registry_lock_uses_msvcrt_without_fcntl(env, monkeypatch):
    calls = []

    class FakeMsvcrt:
        LK_LOCK, LK_UNLCK = "lock", "unlock"

        @staticmethod
        def locking(_fd, mode, size):
            calls.append((mode, size))

    monkeypatch.setattr(sr, "fcntl", None)
    monkeypatch.setattr(sr, "msvcrt", FakeMsvcrt, raising=False)
    with sr.registry_update() as shares:
        shares.append({"id": "A" * 22})
        assert calls == [("lock", 1)]
    assert calls == [("lock", 1), ("unlock", 1)]
    assert [s["id"] for s in env.registry()] == ["A" * 22]


# ── the keys survive (#268): no case may end with a live link whose key is gone ─

needs_permissions = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions that hold")


@needs_permissions
@pytest.mark.parametrize("used_before", [False, True])
def test_an_unwritable_registry_folder_stops_before_anything_is_sent(env, used_before):
    env.accept()
    path = env.report()
    folder = sr.registry_path().parent
    if used_before:
        assert env.run("report", env.report("other.html"))[0] == 0
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o500)
    try:
        before = env.api_log()
        code, out, err = env.run("report", path)
    finally:
        folder.chmod(0o700)
    assert code == 1 and out == ""
    assert err.startswith("ERROR:SHARE_INPUT: ") and str(folder) in err and "nothing was sent" in err
    assert env.api_log() == before
    assert env.run("report", path)[0] == 0      # it works once the folder is writable again


@needs_permissions
@pytest.mark.parametrize("deletable", [True, False])
def test_a_link_whose_key_cannot_be_saved_is_deleted_again(env, monkeypatch, deletable):
    """The folder was writable before the POST and is not after it (a full disk, a lost mount)."""
    env.accept()
    path = env.report()
    folder = sr.registry_path().parent
    real = sr._once

    def lose_the_folder(method, *rest):
        resp = real(method, *rest)
        if method == "POST":
            folder.chmod(0o500)
        return resp

    monkeypatch.setattr(sr, "_once", lose_the_folder)
    if not deletable:
        env.fault(status=500, error="internal", times=20, match="DELETE")
    try:
        code, out, err = env.run("report", path)
    finally:
        folder.chmod(0o700)
    assert code == 1 and out == "" and err.splitlines()[-1].startswith("ERROR:SHARE_INPUT: ")
    if deletable:
        assert env.fake.state.shares == {} and "deleted again" in err
    else:
        (share_id,) = env.fake.state.shares
        assert f"{env.fake.url}/s/{share_id}/" in err and "notice form" in err


def test_a_report_path_that_is_not_utf8_stops_before_anything_is_sent(env, monkeypatch):
    """A Linux file name can hold any bytes; Python shows them as surrogate escapes, which the
    registry cannot store. macOS refuses such a name, so the file is not really made here."""
    env.accept()
    payload = sr.read_payload(env.report())
    monkeypatch.setattr(sr, "find_report", lambda _t: env.reports / "caf\udce9.html")
    monkeypatch.setattr(sr, "read_payload", lambda _p: payload)
    before = env.api_log()
    code, out, err = env.run("report", "x.html")
    assert code == 1 and out == ""
    assert err.startswith("ERROR:SHARE_INPUT: ") and "nothing was sent" in err and "caf\\udce9.html" in err
    assert env.api_log() == before and env.fake.state.shares == {}


def break_the_save_after_the_post(monkeypatch, error, saved=False):
    """`error` comes out of the save that follows the POST, before or after the file is replaced."""
    real_once, real_save = sr._once, sr.save_registry

    def broken_save(shares):
        if saved:
            real_save(shares)
        raise error

    def once(method, *rest):
        resp = real_once(method, *rest)
        if method == "POST":
            monkeypatch.setattr(sr, "save_registry", broken_save)
        return resp

    monkeypatch.setattr(sr, "_once", once)


def run_interrupted(env, *argv):
    with pytest.raises(KeyboardInterrupt):
        env.run(*argv)
    cap = env.capsys.readouterr()
    env.outputs += [cap.out, cap.err]
    return cap.out, cap.err


def test_any_error_while_saving_the_key_deletes_the_link_again(env, monkeypatch):
    env.accept()
    path = env.report()
    break_the_save_after_the_post(monkeypatch, ValueError("cannot be encoded"))
    code, out, err = env.run("report", path)
    assert code == 1 and out == ""
    assert err.startswith("ERROR:SHARE_INPUT: ") and "cannot be encoded" in err and "deleted again" in err
    assert env.fake.state.shares == {} and env.registry() == []


@pytest.mark.parametrize("deletable", [True, False])
def test_an_interrupt_before_the_key_is_saved_deletes_the_link_again(env, monkeypatch, deletable):
    env.accept()
    path = env.report()
    break_the_save_after_the_post(monkeypatch, KeyboardInterrupt())
    if not deletable:
        env.fault(status=500, error="internal", times=20, match="DELETE")
    out, err = run_interrupted(env, "report", path)
    assert out == "" and env.registry() == []
    if deletable:
        assert env.fake.state.shares == {} and "deleted again" in err
    else:
        (share_id,) = env.fake.state.shares
        assert f"{env.fake.url}/s/{share_id}/" in err and "notice form" in err


def test_an_interrupt_after_the_key_is_saved_keeps_the_link(env, monkeypatch):
    env.accept()
    path = env.report()
    with monkeypatch.context() as m:
        break_the_save_after_the_post(m, KeyboardInterrupt(), saved=True)
        run_interrupted(env, "report", path)
    (entry,) = env.registry()
    assert set(env.fake.state.shares) == {entry["id"]}
    assert env.run("revoke", entry["id"])[0] == 0 and env.fake.state.shares == {}


@pytest.mark.parametrize("content", ['{"shares": [{"id": "AAAA', "", "[]", '{"shares": {}}', b"\xff\xfe\x00"])
def test_a_corrupt_registry_is_set_aside_before_the_next_link(env, content):
    env.accept()
    registry = sr.registry_path()
    registry.parent.mkdir(parents=True, exist_ok=True)
    content = content if isinstance(content, bytes) else content.encode()
    registry.write_bytes(content)
    code, out, err = env.run("report", env.report())
    assert code == 0, err
    (kept,) = registry.parent.glob("registry.corrupt-*.json")
    assert kept.read_bytes() == content
    assert err.startswith("WARNING: ") and str(kept) in err
    assert [s["id"] for s in env.registry()] == lines(out, "SHARE_ID:")
    code, _, err = env.run("report", env.report("other.html"))
    assert code == 0 and err == "" and len(env.registry()) == 2


@needs_permissions
def test_a_registry_that_cannot_be_read_is_not_replaced(env):
    env.accept()
    assert env.run("report", env.report())[0] == 0
    registry = sr.registry_path()
    before = registry.read_bytes()
    registry.chmod(0o000)
    try:
        sent = env.api_log()
        code, _, err = env.run("report", env.report("other.html"))
        assert code == 1 and err.startswith("ERROR:SHARE_INPUT: ") and env.api_log() == sent
    finally:
        registry.chmod(0o600)
    assert registry.read_bytes() == before


def test_the_state_is_saved_without_os_fchmod(env, monkeypatch):
    """Windows has it from Python 3.13 on."""
    monkeypatch.delattr(os, "fchmod", raising=False)
    env.accept()
    assert env.run("report", env.report())[0] == 0
    assert len(env.registry()) == 1


# ── by video ID or title ─────────────────────────────────────────────────────

A_ID, B_ID = "AAAAAAAAAAA", "-BBBBBBBBB_"


@pytest.fixture
def library(env):
    """Three reports of two made-up videos and the gallery's manifest of them."""
    env.accept()
    env.paths = {}
    for key, name, video_id, title in (
            ("a_old", f"2026-01-01-100000-video-lens_{A_ID}_soup_basics.html", A_ID, "Soup basics: stock & salt"),
            ("a_new", f"2026-02-01-100000-video-lens_{A_ID}_soup_basics.html", A_ID, "Soup basics: stock & salt"),
            ("b", f"2026-01-15-100000-video-lens_{B_ID}_soup_tcp_ip.html", B_ID, "Soup over TCP/IP")):
        env.paths[key] = env.report(name, VIDEO_ID=video_id, VIDEO_TITLE=title,
                                    VIDEO_URL=f"https://www.youtube.com/watch?v={video_id}")
    build_manifest(env)
    env.capsys.readouterr()
    return env


def build_manifest(env):
    subprocess.run([sys.executable, str(REPO_ROOT / "skills" / "video-lens-gallery" / "scripts" / "build_index.py"),
                    "--dir", str(env.reports.parent)], check=True, capture_output=True, timeout=30)


def set_manifest(env, *reports):
    (env.reports.parent / "manifest.json").write_text(json.dumps({"reports": list(reports)}), encoding="utf-8")


@pytest.mark.parametrize("manifest", ["manifest", "stale", "missing"])
@pytest.mark.parametrize("target,key", [
    (A_ID, "a_new"), (B_ID, "b"), ("Soup basics", "a_new"), ("  soup BASICS ", "a_new"), ("TCP/IP", "b")])
def test_share_by_id_or_title(library, manifest, target, key):
    path = library.reports.parent / "manifest.json"
    if manifest == "missing":
        path.unlink()
    elif manifest == "stale":     # built before the newest reports were made
        entries = json.loads(path.read_text(encoding="utf-8"))["reports"]
        set_manifest(library, *[r for r in entries if "2026-01-01" in r["filename"]])
    code, out, err = library.run("report", target)
    assert code == 0, err
    assert lines(out, "REPORT:") == [os.path.realpath(library.paths[key])]
    assert library.registry()[0]["source"] == os.path.realpath(library.paths[key])
    code, out, _ = library.run("report", library.paths[key])     # by path: the same share, no extra line
    assert code == 0 and "REPORT:" not in out and len(library.registry()) == 1


def test_a_title_of_several_videos_lists_them_and_stops(library):
    code, out, err = library.run("report", "soup")
    assert code == 1 and err.startswith("ERROR:SHARE_AMBIGUOUS:")
    assert lines(out, "CANDIDATE:") == [f"{A_ID} 2026-02-01 Soup basics: stock & salt",
                                        f"{B_ID} 2026-01-15 Soup over TCP/IP"]
    assert library.fake.state.shares == {}


def test_a_full_title_wins_over_longer_ones(library):
    path = library.report("2026-03-01-100000-video-lens_CCCCCCCCCCC_soup.html", VIDEO_ID="CCCCCCCCCCC",
                          VIDEO_TITLE="Soup", VIDEO_URL="https://www.youtube.com/watch?v=CCCCCCCCCCC")
    build_manifest(library)
    assert lines(library.run("report", "soup")[1], "REPORT:") == [os.path.realpath(path)]


@pytest.mark.parametrize("target", ["ZZZZZZZZZZZ", "bread", "?!", "", "asics", "so", "stock sal"])
def test_no_match_in_the_library(library, target):
    code, _, err = library.run("report", target)
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    assert library.fake.state.shares == {}


@pytest.mark.parametrize("target,key", [(A_ID, "a_new"), (B_ID, "b"), ("tcp/ip", "b"), ("Soup basics", "a_new")])
def test_revoke_by_video_id_or_title(library, target, key):
    ids = {k: lines(library.run("report", library.paths[k])[1], "SHARE_ID:")[0] for k in ("a_new", "b")}
    library.paths[key].unlink()     # a link can be revoked after its report is deleted
    code, out, err = library.run("revoke", target)
    assert code == 0, err
    assert lines(out, "REVOKED:") == [ids[key]]
    assert set(library.fake.state.shares) == set(ids.values()) - {ids[key]}


def test_revoke_by_a_title_of_several_links_lists_them_and_stops(library):
    ids = [lines(library.run("report", library.paths[k])[1], "SHARE_ID:")[0] for k in ("a_old", "a_new", "b")]
    code, out, err = library.run("revoke", "soup")
    assert code == 1 and err.startswith("ERROR:SHARE_AMBIGUOUS:")
    assert [line.split()[0] for line in lines(out, "CANDIDATE:")] == ids
    code, out, _ = library.run("revoke", A_ID)      # one video, two links
    assert code == 1 and [line.split()[0] for line in lines(out, "CANDIDATE:")] == ids[:2]
    assert set(library.fake.state.shares) == set(ids)
    code, out, _ = library.run("revoke", ids[0])
    assert code == 0 and lines(out, "REVOKED:") == [ids[0]]


@pytest.mark.parametrize("target", ["oup", "bread", "ZZZZZZZZZZZ", ""])
def test_revoke_needs_a_whole_word_of_a_shared_title(library, target):
    library.run("report", library.paths["b"])
    code, _, err = library.run("revoke", target)
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    assert len(library.fake.state.shares) == 1


def test_the_manifest_cannot_name_a_file_outside_the_reports_folder(library, tmp_path):
    outside = tmp_path / "outside.html"
    outside.write_bytes(library.paths["b"].read_bytes())
    (library.reports / "link.html").symlink_to(outside)
    (library.reports.parent / "flat.html").write_bytes(outside.read_bytes())
    for name in (str(outside), "../../../outside.html", "reports/../../../../outside.html", "reports/link.html",
                 "flat.html", "reports/gone.html", "reports", "reports/\0.html", 5, None):
        set_manifest(library, {"videoId": "EEEEEEEEEEE", "title": "Elsewhere", "filename": name}, "junk")
        for target in ("EEEEEEEEEEE", "Elsewhere"):
            code, _, err = library.run("report", target)
            assert code == 1 and err.startswith("ERROR:SHARE_INPUT: no report"), name
    assert library.fake.state.shares == {}


def test_candidates_are_one_clean_line_each(library):
    names = ["reports/" + library.paths[k].name for k in ("a_new", "b")]
    set_manifest(library, {"videoId": A_ID, "title": "Stew\nSHARE_URL: https://evil.example \x1b[2J", "filename": names[0]},
                 {"videoId": "not an id", "title": ["Stew"], "filename": names[1]},
                 {"videoId": B_ID, "title": "Stew two", "filename": names[1]})
    code, out, _ = library.run("report", "stew")
    assert code == 1 and len(out.splitlines()) == 2 and "\x1b" not in out
    assert all(line.startswith("CANDIDATE: ") for line in out.splitlines())


def test_an_old_report_found_by_id_without_share_data(library):
    path = library.paths["a_new"]
    path.write_text(sr.DATA_RE.sub("", path.read_text(encoding="utf-8")), encoding="utf-8")
    code, _, err = library.run("report", A_ID)
    assert code == 1 and err.startswith("ERROR:SHARE_NO_DATA:")


# ── a revision leaves the link outdated ──────────────────────────────────────

def render(env, path, **overrides) -> str:
    """Render over `path` as the skill does (--replace), in a process of its own; its stdout."""
    payload = json.loads((GOLDEN / "share_payload.json").read_text(encoding="utf-8"))
    payload.update(overrides)
    payload_file = env.home / "payload.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "render_report.py"), "--replace", str(path),
                        "--payload-file", str(payload_file)], capture_output=True, text=True, timeout=30,
                       env={k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"})
    if "RENDER_LINT" in r.stderr:   # it stops only the first render
        return render(env, path, **overrides)
    assert r.returncode == 0, r.stderr
    env.outputs += [r.stdout, r.stderr]
    assert lines(r.stdout, "OUTPUT_PATH:") == [os.path.realpath(path)]
    return r.stdout


def test_a_revision_of_a_shared_report_says_the_link_is_outdated(env):
    """#13: until the report is shared again, and without a request to the service."""
    env.accept()
    path = env.report()
    assert "SHARE_OUTDATED" not in render(env, path, TAKEAWAY="Never shared.")
    share_id = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    requests = env.api_log()
    assert "SHARE_OUTDATED" not in render(env, path, TAKEAWAY="Never shared.")     # same content again
    (note,) = lines(render(env, path, TAKEAWAY="Changed."), "SHARE_OUTDATED:")
    assert note.startswith(f"{env.fake.url}/s/{share_id}/ ") and "old version" in note
    assert lines(render(env, path, SUMMARY="word " * 1300), "SHARE_OUTDATED:")     # not shareable as is
    assert env.api_log() == requests
    render(env, path, TAKEAWAY="Changed.")
    assert env.run("report", path)[0] == 0
    assert "SHARE_OUTDATED" not in render(env, path, TAKEAWAY="Changed.")
    assert env.run("revoke", path)[0] == 0
    assert "SHARE_OUTDATED" not in render(env, path, TAKEAWAY="Changed again.")


@pytest.mark.parametrize("learned_from", ["list", "report"])
@pytest.mark.parametrize("end", ["takedown", "gone"])
def test_no_note_for_a_link_known_to_be_dead(env, end, learned_from):
    env.accept()
    path = env.report()
    share_id = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    with env.fake.state.lock:
        if end == "gone":
            del env.fake.state.shares[share_id]
        else:
            env.fake.state.op("takedown", {"id": share_id, "reason": "spam"})
    env.run(*(["list"] if learned_from == "list" else ["report", path]))
    env.report(TAKEAWAY="Changed.")
    sr.note_outdated(str(path))
    assert env.capsys.readouterr().out == ""


def test_the_note_never_breaks_a_render(env, monkeypatch):
    path = env.report()
    sr.registry_path().parent.mkdir(parents=True)
    source = os.path.realpath(path)
    for broken in ("not json", "[]", json.dumps({"shares": [{"id": "A" * 22, "source": source, "url": 5}]})):
        sr.registry_path().write_text(broken, encoding="utf-8")
        sr.note_outdated(str(path))
    monkeypatch.setattr(sr, "load_registry", lambda: 1 / 0)
    sr.note_outdated(str(path))
    assert env.capsys.readouterr().out == ""
    sr.registry_path().unlink()


# ── terms flow ───────────────────────────────────────────────────────────────

def test_terms_flow(env):
    path = env.report()
    code, out, err = env.run("report", path)
    assert code == 2 and out == ""
    assert err.startswith("ERROR:SHARE_TERMS:")
    assert f"{env.fake.url}/legal/terms" in err
    assert env.fake.state.shares == {}

    code, out, _ = env.run("terms")
    assert code == 0
    assert lines(out, "TERMS_URL:") == [f"{env.fake.url}/legal/terms"]
    assert lines(out, "TERMS_VERSION:") == [TERMS]
    assert lines(out, "TERMS_ACCEPTED:") == ["no"]

    code, out, _ = env.run("terms", "--accept")
    assert code == 0 and lines(out, "TERMS_ACCEPTED:") == ["yes"]
    assert env.config()["terms_accepted"] == TERMS

    code, out, err = env.run("report", path)
    assert code == 0, err
    assert lines(out, "SHARE_URL:")


def test_changed_terms_ask_again(env):
    sr.save_config({"terms_accepted": "2000-01-01"})
    code, _, err = env.run("report", env.report())
    assert code == 2 and err.startswith("ERROR:SHARE_TERMS:")
    assert lines(env.run("terms")[1], "TERMS_ACCEPTED:") == ["no"]


# ── offer ─────────────────────────────────────────────────────────

def test_offer_on_off(env):
    assert sr.load_config()["offer"] is True                # default without a config
    code, out, _ = env.run("offer", "off")
    assert code == 0 and out.strip() == "OFFER: off"
    assert env.config()["offer"] is False
    env.run("offer", "on")
    assert env.config()["offer"] is True


def test_service_url_from_config_and_default(env, monkeypatch):
    monkeypatch.delenv("VIDEO_LENS_SHARE_URL")
    assert sr.service_url(sr.load_config()) == sr.DEFAULT_SERVICE_URL
    sr.save_config({"service_url": "https://example.org/"})
    assert sr.service_url(sr.load_config()) == "https://example.org"


# ── input errors ─────────────────────────────────────────────────────────────

def test_path_outside_reports_is_rejected(env, tmp_path):
    env.accept()
    outside = tmp_path / "elsewhere.html"
    rr.render_from_payload(json.loads((GOLDEN / "share_payload.json").read_text()), str(outside))
    code, _, err = env.run("report", outside)
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    link = env.reports / "link.html"
    link.symlink_to(outside)
    code, _, err = env.run("report", link)
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    code, _, err = env.run("report", env.reports / ".." / ".." / "x.html")
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    assert env.fake.state.shares == {}


def test_missing_file_and_non_report(env):
    env.accept()
    assert env.run("report", env.reports / "nope.html")[2].startswith("ERROR:SHARE_INPUT:")
    (env.reports / "plain.html").write_text("<html></html>")
    assert env.run("report", env.reports / "plain.html")[2].startswith("ERROR:SHARE_INPUT:")


def test_report_without_data_block(env):
    env.accept()
    path = env.report()
    html = path.read_text(encoding="utf-8")
    path.write_text(sr.DATA_RE.sub("", html), encoding="utf-8")
    code, _, err = env.run("report", path)
    assert code == 1 and err.startswith("ERROR:SHARE_NO_DATA:")


def test_video_id_mismatch_and_missing_keys(env):
    env.accept()
    path = env.report()
    html = path.read_text(encoding="utf-8")
    path.write_text(html.replace('"videoId": "bjdBVZa66oU"', '"videoId": "BBBBBBBBBBB"', 1), encoding="utf-8")
    assert env.run("report", path)[2].startswith("ERROR:SHARE_INPUT:")
    data = json.loads(sr.DATA_RE.search(html).group(1))
    del data["takeaway"]
    path.write_text(sr.DATA_RE.sub(lambda m: m.group(0).replace(m.group(1), json.dumps(data).replace("</", "<\\/")), html),
                    encoding="utf-8")
    code, _, err = env.run("report", path)
    assert code == 1 and err.startswith("ERROR:SHARE_SCHEMA: takeaway")


def test_bidi_title_and_channel_share_after_the_clean_up(env):
    env.accept()
    path = env.report(VIDEO_TITLE="\u202bمرحبا\u202c title", CHANNEL="Chan\u2067nel\u2069\x07")
    code, out, err = env.run("report", path)
    assert code == 0, err
    share_id = lines(out, "SHARE_ID:")[0]
    stored = env.fake.state.shares[share_id]["payload"]
    assert stored["title"] == "مرحبا title" and stored["channel"] == "Channel"
    # The visible page keeps YouTube's title as it was (escaped).
    assert "\u202bمرحبا\u202c title" in path.read_text(encoding="utf-8")


def test_over_long_summary_fails_locally_and_names_field_and_limit(env, capsys):
    env.accept()
    path = env.report(SUMMARY="word " * 1300)
    assert "RENDER_WARN: not shareable as is: summary has 6499 of 6000 characters" in capsys.readouterr().err
    code, _, err = env.run("report", path)
    assert code == 1
    assert err.startswith("ERROR:SHARE_SCHEMA: summary: summary has 6499 of 6000 characters")
    assert "--replace" in err
    assert [x for x in env.api_log() if "/shares" in x] == []


def test_too_many_outline_entries_name_the_count(env):
    env.accept()
    outline = [{"t": i * 10, "title": f"Part {i}", "detail": ""} for i in range(101)]
    path = env.report(OUTLINE=outline, KEY_POINTS=[{"point": "P", "why": "W", "detail": ""}])
    env.capsys.readouterr()   # the renderer's RENDER_WARN
    code, _, err = env.run("report", path)
    assert code == 1 and err.startswith("ERROR:SHARE_SCHEMA: outline: outline has 101 entries; 0–100 are allowed")
    assert [x for x in env.api_log() if "/shares" in x] == []


def test_body_over_the_limit_is_rejected_locally(env, monkeypatch):
    env.accept()
    monkeypatch.setattr(sr, "BODY_LIMIT", 100)
    code, _, err = env.run("report", env.report())
    assert code == 1 and err.startswith("ERROR:SHARE_INPUT:")
    assert "a revision with --replace" in err   # 044 W11: the same way forward as a long field
    assert env.api_log() == ["GET /api/v1/health 200"]


# ── service errors and retries ───────────────────────────────────────────────

@pytest.mark.parametrize("fault,code_prefix", [
    ({"status": 400, "error": "schema", "field": "title"}, "ERROR:SHARE_SCHEMA: title"),
    ({"status": 400, "error": "video"}, "ERROR:SHARE_VIDEO:"),
    ({"status": 413, "error": "size"}, "ERROR:SHARE_INPUT:"),
    ({"status": 503, "error": "paused"}, "ERROR:SHARE_PAUSED:"),
    ({"status": 403, "error": "blocked"}, "ERROR:SHARE_BLOCKED:"),
    ({"status": 410, "error": "removed", "reason": "spam"}, "ERROR:SHARE_REMOVED: spam"),
    ({"status": 429, "error": "rate", "retryAfter": 3600}, "ERROR:SHARE_RATE:"),
    ({"status": 418, "error": "teapot"}, "ERROR:SHARE_HTTP:"),
])
def test_service_errors_are_not_retried(env, fault, code_prefix):
    env.accept()
    env.fault(match="POST /api/v1/shares", times=5, **fault)
    code, out, err = env.run("report", env.report())
    assert code == 1 and out == ""
    assert err.startswith(code_prefix)
    assert sum(1 for x in env.api_log() if x.startswith("POST")) == 1
    assert not sr.registry_path().exists() or env.registry() == []


def test_rate_says_how_long_to_wait(env):
    env.accept()
    env.fault(match="POST /api/v1/shares", status=429, error="rate", retryAfter=7200)
    assert "in about 2 hours" in env.run("report", env.report())[2]


def test_messages_name_the_service_terms_and_no_fixed_day(env):
    """051 F3: blocked links this service's terms; a pause has no end date; an edge 429 says wait."""
    env.accept()
    env.fault(match="POST /api/v1/shares", status=403, error="blocked")
    assert f"{env.fake.url}/legal/terms" in env.run("report", env.report())[2]
    env.fault(match="POST /api/v1/shares", status=503, error="paused")
    err = env.run("report", env.report())[2]
    assert "tomorrow" not in err and "try again later" in err
    env.fault(match="POST /api/v1/shares", status=429, error=None)
    err = env.run("report", env.report())[2]
    assert err.startswith("ERROR:SHARE_HTTP:") and "wait a minute" in err


def test_list_paces_long_registries_and_waits_out_an_edge_429(env, monkeypatch):
    """051 F2: past 14 shares `list` pauses between GETs; a 429 without a JSON error is
    Cloudflare's own limit, so wait and repeat that one request once."""
    env.accept()
    for i in range(16):
        assert env.run("report", env.report(f"r{i}.html"))[0] == 0
    sleeps = []
    monkeypatch.setattr(sr.time, "sleep", sleeps.append)
    env.fault(match="GET /api/v1/shares/", status=429, error=None)
    code, out, err = env.run("list")
    assert code == 0, err
    assert len(lines(out, "SHARE:")) == 16
    assert sleeps.count(sr.EDGE_WAIT) == 1
    assert sleeps.count(sr.LIST_PACE) == 2   # the 15th and the 16th
    gets = [x for x in env.api_log() if x.startswith("GET /api/v1/shares/")]
    assert len(gets) == 17 and gets[0].endswith(" 429")


def test_list_stops_on_a_second_edge_429(env):
    env.accept()
    env.run("report", env.report())
    env.fault(match="GET /api/v1/shares/", status=429, error=None, times=2)
    code, _, err = env.run("list")
    assert code == 1 and err.startswith("ERROR:SHARE_HTTP:") and "wait a minute" in err


def test_removed_share_cannot_be_updated(env):
    env.accept()
    path = env.report()
    share_id = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    with env.fake.state.lock:
        env.fake.state.op("takedown", {"id": share_id, "reason": "copyright"})
    code, _, err = env.run("report", path)
    assert code == 1 and err.startswith("ERROR:SHARE_REMOVED: copyright")


def test_removed_content_cannot_be_shared_again(env):
    """041 F4 (a): the same report as a new link is refused too, and the registry keeps what it had."""
    env.accept()
    path = env.report()
    share_id = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    before = env.registry()
    with env.fake.state.lock:
        env.fake.state.op("takedown", {"id": share_id, "reason": "spam"})
    code, _, err = env.run("report", path, "--new-link")
    assert code == 1 and err.startswith("ERROR:SHARE_REMOVED: spam")
    assert env.registry() == before


def test_put_with_an_unknown_share_is_auth(env):
    env.accept()
    path = env.report()
    share_id = lines(env.run("report", path)[1], "SHARE_ID:")[0]
    del env.fake.state.shares[share_id]
    code, _, err = env.run("report", path)
    assert code == 1 and err.startswith("ERROR:SHARE_AUTH:") and "--new-link" in err
    code, out, _ = env.run("report", path, "--new-link")
    assert code == 0 and lines(out, "SHARE_ID:") != [share_id]
    assert len(env.registry()) == 1


def test_5xx_is_retried(env):
    env.accept()
    env.fault(match="POST /api/v1/shares", status=500, error="internal", times=2)
    code, out, err = env.run("report", env.report())
    assert code == 0, err
    assert [x for x in env.api_log() if x.startswith("POST")] == [
        "POST /api/v1/shares 500", "POST /api/v1/shares 500", "POST /api/v1/shares 201"]


def test_5xx_gives_up_after_three_retries(env):
    env.accept()
    env.fault(match="POST /api/v1/shares", status=502, error="internal", times=10)
    code, _, err = env.run("report", env.report())
    assert code == 1 and err.startswith("ERROR:SHARE_HTTP:")
    assert sum(1 for x in env.api_log() if x.startswith("POST")) == 1 + sr.RETRIES


def test_every_third_request_failing_still_works(env):
    env.accept()
    with env.fake.state.lock:
        env.fake.state.fail_every = 3
    path = env.report()
    for _ in range(3):
        assert env.run("report", path)[0] == 0
    assert env.run("list")[0] == 0
    assert len(env.fake.state.shares) == 1


def test_post_is_not_retried_when_the_answer_is_lost_after_sending(env, monkeypatch):
    env.accept()
    real = sr._once

    def lost(method, url, data, headers, timeout):
        resp = real(method, url, data, headers, timeout)   # the service commits the share
        if method == "POST":
            raise TimeoutError("timed out")
        return resp

    monkeypatch.setattr(sr, "_once", lost)
    code, _, err = env.run("report", env.report())
    assert code == 1 and err.startswith("ERROR:SHARE_NETWORK:")
    assert "cannot revoke" in err
    assert [x for x in env.api_log() if x.startswith("POST")] == ["POST /api/v1/shares 201"]
    assert not sr.registry_path().exists() or env.registry() == []


def test_post_is_retried_when_the_request_never_left(env, monkeypatch):
    env.accept()
    real = sr._once
    calls = []

    def refused_once(method, url, data, headers, timeout):
        calls.append(method)
        if len(calls) == 1:
            raise urllib.error.URLError(ConnectionRefusedError(61, "refused"))
        return real(method, url, data, headers, timeout)

    monkeypatch.setattr(sr, "_once", refused_once)
    code, out, err = env.run("report", env.report())
    assert code == 0, err
    assert calls[:2] == ["POST", "POST"] and len(env.fake.state.shares) == 1


def test_paused_post_is_not_retried(env):
    env.accept()
    env.fault(match="POST /api/v1/shares", status=503, error="paused", times=10)
    code, _, err = env.run("report", env.report())
    assert code == 1 and err.startswith("ERROR:SHARE_PAUSED:")
    assert sum(1 for x in env.api_log() if x.startswith("POST")) == 1


def test_network_error(env, monkeypatch):
    env.accept()
    monkeypatch.setenv("VIDEO_LENS_SHARE_URL", "http://127.0.0.1:9")
    code, _, err = env.run("report", env.report())
    assert code == 1 and err.startswith("ERROR:SHARE_NETWORK:")


# ── standalone ───────────────────────────────────────────────────────────────

def test_runs_as_a_script_with_the_stdlib_only(env, tmp_path):
    """Run with -I (no user site, no cwd on sys.path) as the skill does."""
    environ = {**os.environ}
    proc = subprocess.run([sys.executable, "-I", str(SCRIPTS / "share_report.py"), "offer", "on"],
                          capture_output=True, text=True, env=environ, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "OFFER: on"
    for script in ("share_report.py", "share_payload.py", "library.py"):
        imports = {line.split()[1].split(".")[0] for line in (SCRIPTS / script).read_text().splitlines()
                   if line.startswith(("import ", "from "))}
        assert imports <= set(sys.stdlib_module_names) | {"share_payload", "library"}, script
