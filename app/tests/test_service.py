import json
import logging
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from service import main
from service.main import Config, build_server


def _start(config: Config):
    config.port = 0  # let the OS pick a free port
    server = build_server(config, host="127.0.0.1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def make_server():
    servers = []

    def factory(**kwargs):
        server, url = _start(Config(**kwargs))
        servers.append(server)
        return server, url

    yield factory
    for s in servers:
        s.shutdown()
        s.server_close()


def get(url: str):
    """Return (status, headers, body) without raising on 4xx/5xx."""
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


# -- config -------------------------------------------------------------------

def test_config_defaults_drill_hooks_off():
    cfg = Config.from_env({})
    assert cfg.drill_hooks is False
    assert cfg.port == 8080
    assert cfg.version == "dev"


@pytest.mark.parametrize("value,expected", [("on", True), ("ON", True), (" on ", True),
                                            ("off", False), ("true", False), ("1", False)])
def test_config_drill_hooks_only_exact_on(value, expected):
    assert Config.from_env({"DRILL_HOOKS": value}).drill_hooks is expected


# -- /health ------------------------------------------------------------------

def test_health_ok_reports_version(make_server):
    _, url = make_server(version="abc123")
    status, headers, body = get(url + "/health")
    assert status == 200
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"status": "ok", "version": "abc123"}


def test_health_fails_when_flag_file_exists_and_hooks_on(make_server, tmp_path: Path):
    flag = tmp_path / "fail"
    _, url = make_server(drill_hooks=True, health_fail_file=flag)
    assert get(url + "/health")[0] == 200
    flag.touch()
    status, _, body = get(url + "/health")
    assert status == 503
    assert json.loads(body)["status"] == "failing"
    flag.unlink()
    assert get(url + "/health")[0] == 200


def test_flag_file_ignored_when_hooks_off(make_server, tmp_path: Path):
    flag = tmp_path / "fail"
    flag.touch()
    _, url = make_server(drill_hooks=False, health_fail_file=flag)
    assert get(url + "/health")[0] == 200


def test_head_has_no_body(make_server):
    _, url = make_server()
    req = urllib.request.Request(url + "/health", method="HEAD")
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.status == 200
        assert r.read() == b""


# -- /work --------------------------------------------------------------------

def test_work_with_explicit_latency(make_server):
    _, url = make_server()
    status, _, body = get(url + "/work?ms=30")
    assert status == 200
    assert json.loads(body)["worked_ms"] == 30


def test_work_default_latency_in_range(make_server):
    _, url = make_server()
    status, _, body = get(url + "/work")
    assert status == 200
    assert 20 <= json.loads(body)["worked_ms"] <= 200


@pytest.mark.parametrize("q", ["ms=abc", "ms=-1", "ms=5001", "ms=999999"])
def test_work_rejects_bad_input(make_server, q):
    _, url = make_server()
    assert get(f"{url}/work?{q}")[0] == 400


def test_work_warns_with_the_rejected_value(make_server, caplog):
    _, url = make_server()
    with caplog.at_level(logging.WARNING, logger="service"):
        assert get(f"{url}/work?ms=abc")[0] == 400
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert lines == ["rejected /work request: ms='abc' is not an integer"]


def test_work_warning_cannot_forge_a_log_line_and_is_capped(make_server, caplog):
    _, url = make_server()
    with caplog.at_level(logging.WARNING, logger="service"):
        assert get(f"{url}/work?ms=x%0Ainjected%20line" + "y" * 400)[0] == 400
    [line] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "\n" not in line and "\\n" in line, "the newline is escaped by repr"
    assert len(line) < 300


@pytest.mark.parametrize("q", ["ms=-1", "ms=5001"])
def test_work_range_errors_log_no_warning(make_server, caplog, q):
    _, url = make_server()
    with caplog.at_level(logging.WARNING, logger="service"):
        assert get(f"{url}/work?{q}")[0] == 400
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


# -- access line (decision P4 of project49) -----------------------------------

# The line format that rl_common/writable_fields.yaml of project49 parses. A change here must change
# that regex too, or the field abstraction stops seeing the request fields.
ACCESS_LINE = re.compile(
    r'"(?P<method>[A-Z]+) (?P<path>[^ ?"]*)(?:\?(?P<query>[^ "]*))? HTTP/[0-9.]+" '
    r'(?P<status>[0-9]{3}) (?P<size>[0-9]+|-) "(?P<user_agent>(?:[^"\\]|\\.)*)"'
    r'(?: rid="(?P<header>(?:[^"\\]|\\.)*)")?'
)


def raw_request(server, request: bytes) -> bytes:
    with socket.create_connection(server.server_address[:2], timeout=5) as s:
        s.sendall(request)
        s.settimeout(5)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return data


def access_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and r.name == "service"]


def test_access_line_has_path_query_user_agent_and_request_id(make_server, caplog):
    _, url = make_server()
    req = urllib.request.Request(
        f"{url}/work?ms=1&note=hello", headers={"User-Agent": "drill/1", "X-Request-Id": "rid-7"}
    )
    with caplog.at_level(logging.INFO, logger="service"):
        urllib.request.urlopen(req, timeout=5).read()
    [line] = access_lines(caplog)
    m = ACCESS_LINE.fullmatch(line)
    assert m, line
    assert (m["method"], m["path"], m["query"], m["status"]) == ("GET", "/work", "ms=1&note=hello", "200")
    assert (m["user_agent"], m["header"]) == ("drill/1", "rid-7")
    assert "127.0.0.1" not in line, "the line carries no client address"


def test_access_line_without_request_id_and_for_unknown_path(make_server, caplog):
    _, url = make_server()
    with caplog.at_level(logging.INFO, logger="service"):
        assert get(f"{url}/nothing-here")[0] == 404
    [line] = access_lines(caplog)
    m = ACCESS_LINE.fullmatch(line)
    assert m and m["path"] == "/nothing-here" and m["status"] == "404" and m["header"] is None


def test_probes_and_scrapes_are_not_logged_at_info(make_server, caplog):
    _, url = make_server()
    with caplog.at_level(logging.INFO, logger="service"):
        assert get(f"{url}/health")[0] == 200
        assert get(f"{url}/metrics")[0] == 200
    assert access_lines(caplog) == []


def test_hostile_header_values_cannot_break_the_line(make_server, caplog):
    server, _ = make_server()
    request = (
        b'GET /work?ms=1 HTTP/1.1\r\nHost: x\r\nConnection: close\r\n'
        b'User-Agent: a"b\\c \xc3\xa9\x01 end\r\n'
        b'X-Request-Id: ' + b'r"' * 300 + b'\r\n\r\n'
    )
    with caplog.at_level(logging.INFO, logger="service"):
        assert raw_request(server, request).startswith(b"HTTP/1.1 200")
    [line] = access_lines(caplog)
    m = ACCESS_LINE.fullmatch(line)
    assert m, line
    assert "\n" not in line and line.isascii() and line.isprintable()
    # http.server reads header bytes as latin-1, so the two UTF-8 bytes become two escaped characters
    assert m["user_agent"] == 'a\\"b\\\\c \\xc3\\xa9\\x01 end'
    assert len(m["header"]) <= 200, "the request id is cut at 100 characters before escaping"


def test_hostile_request_target_stays_inside_the_path_and_query(make_server, caplog):
    server, _ = make_server()
    request = b'GET /x"y\\z?k="v" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n'
    with caplog.at_level(logging.INFO, logger="service"):
        assert raw_request(server, request).startswith(b"HTTP/1.1 404")
    [line] = access_lines(caplog)
    m = ACCESS_LINE.fullmatch(line)
    assert m, line
    assert m["path"] == "/x%22y%5Cz" and m["query"] == "k=%22v%22"


def test_long_target_and_user_agent_are_cut(make_server, caplog):
    server, _ = make_server()
    request = (
        b"GET /" + b"a" * 5000 + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\nUser-Agent: "
        + b"u" * 5000 + b"\r\n\r\n"
    )
    with caplog.at_level(logging.INFO, logger="service"):
        raw_request(server, request)
    lines = access_lines(caplog)
    assert lines and all(len(line) < 700 for line in lines)


def test_oversized_method_is_cut(make_server, caplog):
    server, _ = make_server()
    # A valid version, so the server keeps the method and answers 501 Unsupported method.
    request = b"X" * 60_000 + b" /work HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
    with caplog.at_level(logging.INFO, logger="service"):
        raw_request(server, request)
    lines = access_lines(caplog)
    assert lines and all(len(line) < 700 for line in lines), [len(line) for line in lines]


def test_load_generator_lines_stay_at_debug(make_server, caplog):
    _, url = make_server()
    loadgen = urllib.request.Request(f"{url}/work?ms=0", headers={"User-Agent": main.LOADGEN_AGENT})
    other = urllib.request.Request(f"{url}/work?ms=0", headers={"User-Agent": main.LOADGEN_AGENT + "x"})
    with caplog.at_level(logging.DEBUG, logger="service"):
        urllib.request.urlopen(loadgen, timeout=5).read()
        urllib.request.urlopen(other, timeout=5).read()
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG and "GET /work" in r.getMessage()]
    assert len(debug) == 1 and main.LOADGEN_AGENT in debug[0]
    assert len(access_lines(caplog)) == 1, "any other agent is still logged at INFO"


def test_loadgen_manifest_sends_the_agent_the_app_expects():
    manifest = (Path(__file__).resolve().parents[2] / "deploy" / "app" / "loadgen.yaml").read_text(encoding="utf-8")
    assert f'"User-Agent": "{main.LOADGEN_AGENT}"' in manifest


# -- /debug/alloc -------------------------------------------------------------

def test_alloc_hidden_when_hooks_off(make_server):
    server, url = make_server(drill_hooks=False)
    assert get(url + "/debug/alloc?mb=1")[0] == 404
    assert server.state.ballast == []


def test_alloc_holds_memory_when_hooks_on(make_server):
    server, url = make_server(drill_hooks=True)
    status, _, body = get(url + "/debug/alloc?mb=2")
    assert status == 200
    assert json.loads(body) == {"allocated_mb": 2, "held_mb": 2}
    status, _, body = get(url + "/debug/alloc?mb=3")
    assert json.loads(body)["held_mb"] == 5
    assert sum(len(b) for b in server.state.ballast) == 5 * 1024 * 1024
    _, _, metrics = get(url + "/metrics")
    assert "drill_alloc_bytes 5.24288e+06" in metrics


@pytest.mark.parametrize("q", ["", "mb=0", "mb=x", "mb=100000"])
def test_alloc_rejects_bad_input(make_server, q):
    _, url = make_server(drill_hooks=True)
    assert get(f"{url}/debug/alloc?{q}")[0] == 400


def test_alloc_total_is_capped(make_server, monkeypatch):
    monkeypatch.setattr(main, "MAX_ALLOC_MB", 3)
    server, url = make_server(drill_hooks=True)
    assert get(url + "/debug/alloc?mb=2")[0] == 200
    status, _, body = get(url + "/debug/alloc?mb=2")
    assert status == 409
    assert json.loads(body)["held_mb"] == 2
    assert sum(len(b) for b in server.state.ballast) == 2 * 1024 * 1024


# -- overload protection ------------------------------------------------------

def test_busy_limit_rejects_work_but_not_probes(make_server):
    server, url = make_server(drill_hooks=True)
    server.state.busy = threading.BoundedSemaphore(1)
    assert server.state.busy.acquire(blocking=False)  # simulate one slow request
    try:
        assert get(url + "/work?ms=0")[0] == 503
        assert get(url + "/debug/alloc?mb=1")[0] == 503
        assert get(url + "/health")[0] == 200
        assert get(url + "/metrics")[0] == 200
    finally:
        server.state.busy.release()
    assert get(url + "/work?ms=0")[0] == 200


def test_idle_connection_is_closed_after_timeout(make_server, monkeypatch):
    monkeypatch.setattr(main.Handler, "timeout", 0.3)
    server, _ = make_server()
    with socket.create_connection(server.server_address[:2], timeout=5) as s:
        started = time.monotonic()
        assert s.recv(1) == b""  # server closes without us sending anything
        assert time.monotonic() - started < 3


# -- /metrics -----------------------------------------------------------------

def test_metrics_prometheus_format(make_server):
    _, url = make_server(version="v9")
    get(url + "/health")
    get(url + "/work?ms=0")
    get(url + "/nope")
    status, headers, body = get(url + "/metrics")
    assert status == 200
    assert headers["Content-Type"].startswith("text/plain; version=")
    assert "# TYPE http_requests_total counter" in body
    assert 'http_requests_total{code="200",method="GET",path="/health"} 1.0' in body
    assert 'http_requests_total{code="404",method="GET",path="other"} 1.0' in body
    assert 'http_request_duration_seconds_bucket{le="0.005",path="/work"}' in body
    assert 'app_info{version="v9"} 1.0' in body


def test_unknown_paths_do_not_create_label_cardinality(make_server):
    _, url = make_server()
    for i in range(5):
        get(f"{url}/random-{i}")
    _, _, body = get(url + "/metrics")
    assert "random-" not in body


def test_servers_have_isolated_registries(make_server):
    _, url_a = make_server(version="a")
    _, url_b = make_server(version="b")
    get(url_a + "/health")
    _, _, body_b = get(url_b + "/metrics")
    assert 'app_info{version="b"}' in body_b
    assert 'app_info{version="a"}' not in body_b
    assert 'path="/health"' not in body_b
