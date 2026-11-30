#!/usr/bin/env bash
# Test-Empfänger für Mail und SMS, nur 127.0.0.1:
#   vp-smtp  aiosmtpd auf :1025, gibt jede Mail im Log aus (docker logs -f vp-smtp)
#   vp-sms   Webhook auf :9099, gibt jeden POST im Log aus (docker logs -f vp-sms)
#   bash dev/docker/notify-sink.sh up | down
set -euo pipefail
case "${1:-up}" in
  up)
    docker container inspect vp-smtp >/dev/null 2>&1 || docker run -d --name vp-smtp --network host python:3.12-slim \
      sh -c "pip install -q aiosmtpd && python -u -m aiosmtpd -n -d -l 127.0.0.1:1025"
    docker container inspect vp-sms >/dev/null 2>&1 || docker run -d --name vp-sms --network host python:3.12-slim python -u -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        print("SMS", self.path, dict(self.headers), self.rfile.read(n).decode(errors="replace"), flush=True)
        self.send_response(200); self.end_headers(); self.wfile.write(b"{\"ok\":true}")
http.server.HTTPServer(("127.0.0.1", 9099), H).serve_forever()'
    docker start vp-smtp vp-sms >/dev/null;;
  down) docker rm -f vp-smtp vp-sms;;
esac
