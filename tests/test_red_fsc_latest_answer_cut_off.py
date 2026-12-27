"""The connection drops in the middle of npm's answer: the row reads unknown and the doctor carries on."""

import http.client
import http.server
import threading

from fleet_lib import versions
from test_versions import mac, rows, standin  # noqa: F401 - standin is the fixture

CLAUDE_LATEST = versions.claude_latest  # the real one: the fixture puts a stand-in there


class CutOff(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "500")
        self.end_headers()
        self.wfile.write(b'{"latest": "2.')

    def log_message(self, *a):
        pass


def test_a_cut_off_answer_reads_unknown(standin, monkeypatch):  # noqa: F811
    mac(standin / "workers" / "w1")
    server = http.server.HTTPServer(("127.0.0.1", 0), CutOff)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(versions, "DIST_TAGS", f"http://127.0.0.1:{server.server_port}/dist-tags")
    monkeypatch.setattr(versions, "claude_latest", CLAUDE_LATEST)
    try:
        row = rows(standin)["w1", "claude-code", ""]
    except http.client.HTTPException as e:
        row = None
        why = repr(e)
    finally:
        server.shutdown()
        server.server_close()
    assert row is not None, f"no version row for any Mac, the doctor stopped: {why}"
    assert row.state == "unknown" and row.reason
