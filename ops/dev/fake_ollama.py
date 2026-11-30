"""CI only (TS-E0-05): answers Ollama's /api/tags with both models, so the stack check can prove the
agents container reaches the host through host.docker.internal. Never used on the Mac."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer

TAGS = {"models": [{"name": "llama3.1:8b"}, {"name": "nomic-embed-text:latest"}]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        body = json.dumps(TAGS if self.path == "/api/tags" else {}).encode()
        self.send_response(200 if self.path == "/api/tags" else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


HTTPServer(("0.0.0.0", 11434), Handler).serve_forever()  # noqa: S104 - must be reachable from containers
