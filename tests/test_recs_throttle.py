"""video-lens-recs when YouTube rate-limits the connection: two yt-dlp calls at a time, and
the first throttling sign ends yt-dlp for the run (#39). yt-dlp and the feeds are stubbed: no network."""
import email.message
import io
import json
import subprocess
import threading
import types
import urllib.error
import urllib.parse

import pytest

import recs_world as W
import recs
import store
import yt_sources as yt

BOT = "ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies for the authentication."
SIGNS = {
    BOT: "BOT_CHECK",
    "ERROR: [youtube:tab] x: Unable to download API page: HTTP Error 429: Too Many Requests": "RATE_LIMITED",
    "ERROR: HTTP Error 429: Too Many Requests. Use --cookies for the authentication": "RATE_LIMITED",
    "ERROR: [youtube] x: This content isn't available, try again later. The current session has been "
    "rate-limited by YouTube for up to an hour.": "RATE_LIMITED",
    "ERROR: [youtube] x: Your IP address has been blocked by YouTube": "IP_BLOCKED",
}
WAIT = 10       # a deadlock guard for events and barriers, never a delay


@pytest.fixture(autouse=True)
def fresh_breaker():
    yt.breaker.reset()
    yield
    yt.breaker.reset()


class FakeYouTube:
    """Answers yt-dlp and feed requests from the replay files, live as far as the code can tell."""

    def __init__(self, replay):
        self.replay = replay
        self.ytdlp, self.feeds = [], []
        self.lock = threading.Lock()
        self.refuse = lambda url: None          # url -> stderr of a yt-dlp call that fails
        self.refuse_feed = lambda url: None     # url -> HTTP status of a feed request that fails

    def _data(self, key):
        p = yt._key_file(self.replay, key)
        return json.loads(p.read_text(encoding="utf-8")).get("data") if p.exists() else None

    def run(self, cmd, **kw):
        url = cmd[-1]
        with self.lock:
            self.ytdlp.append(url)
        stderr = self.refuse(url)
        if stderr:
            return subprocess.CompletedProcess(cmd, 1, "", stderr)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "/channel/" in url:
            data = self._data(f"listing:{url.split('/')[4]}:30")
        elif "search_query" in query:
            data = self._data(f"search:{query['sp'][0]}:20:{query['search_query'][0]}")
        elif "watch" in url:
            data = self._data(f"video_channel:{query['v'][0]}")
        else:
            data = self._data({"https://www.youtube.com/feed/channels": "personal:subscriptions",
                               ":ytrec": "personal:home"}.get(url, "none"))
        if data is None:
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: unavailable")
        return subprocess.CompletedProcess(cmd, 0, "\n".join(data) if isinstance(data, list) else json.dumps(data), "")

    def urlopen(self, req, timeout=None):
        url = req.full_url
        with self.lock:
            self.feeds.append(url)
        status = self.refuse_feed(url)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        data = None
        if "playlist_id" in query:
            data = self._data(f"rss:UC{query['playlist_id'][0][4:]}:0")
        if status or data is None:
            raise urllib.error.HTTPError(url, status or 404, "refused", email.message.Message(), io.BytesIO(b""))
        return io.BytesIO(data.encode("utf-8"))


@pytest.fixture
def youtube(tmp_path, monkeypatch):
    return go_live(tmp_path, monkeypatch, "takeout")


def go_live(root, monkeypatch, mode):
    world = W.build(root, monkeypatch, mode=mode)
    monkeypatch.delenv(yt.REPLAY_ENV)
    fake = FakeYouTube(world["replay"])
    monkeypatch.setattr(yt, "ytdlp_bin", lambda: "yt-dlp")
    monkeypatch.setattr(yt, "subprocess", types.SimpleNamespace(
        run=fake.run, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(yt.urllib.request, "urlopen", fake.urlopen)
    return fake


def recommend(capsys, request="what's new on agents this week"):
    assert recs.main(["recommend", "--", request]) == 0
    out = capsys.readouterr().out
    run_dir = next(l.split(": ", 1)[1] for l in out.splitlines() if l.startswith("RUN_DIR:"))
    with open(f"{run_dir}/candidates.json", encoding="utf-8") as f:
        return run_dir, json.load(f), out


# ---------- the breaker ----------

@pytest.mark.parametrize("stderr,code", SIGNS.items())
def test_every_throttling_sign_ends_ytdlp_for_the_run(youtube, stderr, code):
    youtube.refuse = lambda url: stderr
    with pytest.raises(yt.SourceError) as e:
        yt.channel_listing(W.ALPHA)
    assert e.value.code == code and yt.breaker.ytdlp
    youtube.refuse = lambda url: None
    for call in (lambda: yt.channel_listing(W.BETA), lambda: yt.search("ai agents", 7),
                 lambda: yt.video_channel(W.vid("libgamma0")), lambda: yt.home_feed("firefox")):
        with pytest.raises(yt.SourceError) as e:
            call()
        assert e.value.code == "SKIPPED"
    assert len(youtube.ytdlp) == 1
    assert yt.channel_rss(W.ALPHA)["entries"]       # the feeds are a separate endpoint


@pytest.mark.parametrize("stderr", [
    "ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users.",
    "ERROR: [youtube] x: The uploader has blocked it in your country on copyright grounds",
    "ERROR: [youtube:tab] x: HTTP Error 404: Not Found", "ERROR: login required"])
def test_a_video_or_account_problem_is_not_throttling(youtube, stderr):
    youtube.refuse = lambda url: stderr
    with pytest.raises(yt.SourceError):
        yt.channel_listing(W.ALPHA)
    youtube.refuse = lambda url: None
    assert yt.channel_listing(W.ALPHA)["entries"]


def test_a_throttled_partial_answer_is_kept_and_still_trips(youtube, monkeypatch):
    def partial(cmd, **kw):
        r = youtube.run(cmd, **kw)
        return subprocess.CompletedProcess(cmd, 1, r.stdout, BOT)
    monkeypatch.setattr(yt.subprocess, "run", partial)
    assert yt.channel_listing(W.ALPHA)["entries"]
    assert yt.breaker.ytdlp


def test_only_the_calls_in_flight_finish_after_the_trip(youtube, monkeypatch):
    both_running, tripped = threading.Barrier(2, timeout=WAIT), threading.Event()
    trip = yt.breaker.trip

    def trip_and_tell(*a):
        trip(*a)
        tripped.set()
    monkeypatch.setattr(yt.breaker, "trip", trip_and_tell)

    def run(cmd, **kw):
        url = cmd[-1]
        with youtube.lock:
            youtube.ytdlp.append(url)
        both_running.wait()
        if W.ALPHA in url:
            return subprocess.CompletedProcess(cmd, 1, "", BOT)
        assert tripped.wait(WAIT)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"channel_id": W.BETA, "entries": []}), "")
    monkeypatch.setattr(yt.subprocess, "run", run)
    items = [W.ALPHA, W.BETA] + [W.cid(f"more{i}") for i in range(20)]
    out = yt.fetch_many(lambda c: yt.channel_listing(c), items)
    assert len(youtube.ytdlp) == 2
    assert out[W.ALPHA].code == "BOT_CHECK" and out[W.BETA]["channelId"] == W.BETA
    assert {out[c].code for c in items[2:]} == {"SKIPPED"}


def test_a_throttled_feed_stops_feeds_and_ytdlp(youtube):
    youtube.refuse_feed = lambda url: 429
    with pytest.raises(yt.SourceError):
        yt.channel_rss(W.ALPHA)
    assert len(youtube.feeds) == 1          # not even the fallback feed
    with pytest.raises(yt.SourceError):
        yt.channel_listing(W.ALPHA)
    assert youtube.ytdlp == []


def test_a_data_api_limit_does_not_trip(youtube, monkeypatch):
    def limited(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 429, "limit", email.message.Message(), io.BytesIO(b""))
    monkeypatch.setattr(yt.urllib.request, "urlopen", limited)
    with pytest.raises(yt.SourceError):
        yt.api_search("ai agents", 7, "test-key")
    assert not yt.breaker.ytdlp and not yt.breaker.feeds


def test_a_recorded_block_never_trips(tmp_path, monkeypatch):
    """Replay answers from files, so a recorded error stays that one call's error."""
    world = W.build(tmp_path, monkeypatch)
    W.put_error(world["replay"], f"listing:{W.ALPHA}:30", "BOT_CHECK")
    out = yt.fetch_many(lambda c: yt.channel_listing(c), [W.ALPHA, W.BETA])
    assert out[W.ALPHA].code == "BOT_CHECK" and out[W.BETA]["entries"]
    assert not yt.breaker.ytdlp


# ---------- concurrency ----------

@pytest.mark.parametrize("workers", [yt.YTDLP_WORKERS, yt.RSS_WORKERS])
def test_that_many_calls_run_side_by_side(workers):
    """The barrier opens only when `workers` calls are inside at once; `peak` shows no more ever are."""
    barrier, lock, state = threading.Barrier(workers, timeout=WAIT), threading.Lock(), {"now": 0, "peak": 0}

    def call(item):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        barrier.wait()
        with lock:
            state["now"] -= 1
    out = yt.fetch_many(call, range(3 * workers), workers=workers)
    assert not any(isinstance(r, yt.SourceError) for r in out.values())
    assert state["peak"] == workers


def test_a_run_uses_two_workers_for_ytdlp_and_eight_for_feeds(youtube, monkeypatch, capsys):
    assert (yt.YTDLP_WORKERS, yt.RSS_WORKERS) == (2, 8)
    pools, real = [], yt.concurrent.futures.ThreadPoolExecutor

    def pool(max_workers):
        pools.append((max_workers, len(youtube.ytdlp), len(youtube.feeds)))
        return real(max_workers=max_workers)
    monkeypatch.setattr(yt.concurrent.futures, "ThreadPoolExecutor", pool)
    recommend(capsys)
    ends = [(y, f) for _, y, f in pools[1:]] + [(len(youtube.ytdlp), len(youtube.feeds))]
    kinds = [(n, y1 > y0, f1 > f0) for (n, y0, f0), (y1, f1) in zip(pools, ends)]
    assert any(y for _, y, _ in kinds) and any(f for _, _, f in kinds)
    assert all(not (y and f) for _, y, f in kinds)
    assert all(n <= 2 for n, y, _ in kinds if y)
    assert max(n for n, _, f in kinds if f) > 2


# ---------- whole runs ----------

def test_a_normal_run_is_unaffected(youtube, capsys):
    _, data, out = recommend(capsys)
    assert {W.A_HOT, W.B_NEW, W.S_GOOD, W.G_ONE} <= {c["videoId"] for c in data["candidates"]}
    assert "rate-limiting" not in out and not yt.breaker.ytdlp


def test_a_throttled_run_says_so_once_and_still_renders(youtube, capsys):
    youtube.refuse = lambda url: BOT
    run_dir, data, out = recommend(capsys)
    # One lookup of a library channel runs first and alone, so it is the only yt-dlp call of the run.
    assert len(youtube.ytdlp) == 1
    assert [l for l in out.splitlines() if l.startswith("WARN:")] == [f"WARN: {yt.THROTTLE_NOTE}"]
    assert {c["videoId"] for c in data["candidates"]} == {W.A_HOT, W.A_FRESH}      # from the feeds
    with open(f"{run_dir}/picks.json", "w", encoding="utf-8") as f:
        json.dump([{"n": c["n"], "relevance": 3, "reason": "Fits your agent work."} for c in data["candidates"]], f)
    assert recs.main(["render", run_dir, "--no-serve"]) == 0
    assert "Evals for Agents in Regulated Workflows" in capsys.readouterr().out


def test_a_trip_during_search_skips_the_later_stages(youtube, capsys):
    youtube.refuse = lambda url: BOT if "search_query" in url else None
    _, data, out = recommend(capsys)
    assert "search_query" in youtube.ytdlp[-1]
    assert out.count("WARN:") == 2 and "listed from RSS" in out      # Gamma's own failure is still named
    assert out.count(yt.THROTTLE_NOTE) == 1 and "search failed" not in out
    assert {W.A_HOT, W.B_NEW} <= {c["videoId"] for c in data["candidates"]}


def test_a_live_run_gives_one_note_for_sync_home_and_watched_check(tmp_path, monkeypatch, capsys):
    fake = go_live(tmp_path, monkeypatch, "live")
    fake.refuse = lambda url: BOT
    _, _, out = recommend(capsys)
    assert fake.ytdlp == ["https://www.youtube.com/feed/channels"]
    assert [l for l in out.splitlines() if l.startswith("WARN:")] == [f"WARN: {yt.THROTTLE_NOTE}"]


def test_nothing_found_while_throttled_does_not_suggest_another_run(youtube, capsys):
    youtube.refuse = lambda url: BOT
    youtube.refuse_feed = lambda url: 429
    _, data, out = recommend(capsys)
    assert data["candidates"] == []
    line = next(l for l in out.splitlines() if l.startswith("NO_CANDIDATES:"))
    assert "longer window" not in line and "do not retry" in line


def test_the_next_run_starts_fresh(youtube, capsys):
    youtube.refuse = lambda url: BOT
    recommend(capsys)
    youtube.refuse = lambda url: None
    _, data, out = recommend(capsys)
    assert yt.THROTTLE_NOTE not in out
    assert W.B_NEW in {c["videoId"] for c in data["candidates"]}


def test_other_commands_give_the_note_too(youtube, capsys):
    youtube.refuse = lambda url: BOT
    assert recs.main(["topics", "propose"]) == 0
    out = capsys.readouterr().out
    assert len(youtube.ytdlp) == 1 and out.count(yt.THROTTLE_NOTE) == 1
    assert recs.main(["topics", "add-channel", "ai", "@madeupchannel"]) == 1
    assert yt.THROTTLE_NOTE in capsys.readouterr().err
    assert recs.main(["account", "live"]) == 1
    assert capsys.readouterr().err.count(yt.THROTTLE_NOTE) == 1
    assert store.load_config()["account"]["mode"] == "takeout"
