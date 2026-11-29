"""Load test: target 2x peak (~340 req/s). See docs/runbook.md#load-testing.

    .venv/bin/locust -f loadtest/locustfile.py --host http://localhost:8080 \
        --users 400 --spawn-rate 50 --run-time 10m --headless --csv loadtest/results

Each simulated user sends its own X-Client-Id so per-client limits don't throttle
the test. Raise MCP_GLOBAL_RATE_PER_MIN on the target for the duration of the test.
"""

import random
import uuid

from locust import FastHttpUser, between, task

HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json",
           "mcp-protocol-version": "2026-07-28"}
ENVELOPE = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {}}
QUERIES = ["monitor", "mouse", "keyboard", "dock", "headset", "webcam", "speaker"]
SKUS = [f"SKU-{n}" for n in range(1001, 1009)]


class MCPUser(FastHttpUser):
    wait_time = between(0.5, 1.5)

    def on_start(self):
        self.headers = {**HEADERS, "x-client-id": uuid.uuid4().hex[:16]}

    def _call(self, name, args):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"_meta": ENVELOPE, "name": name, "arguments": args}}
        headers = {**self.headers, "mcp-method": "tools/call", "mcp-name": name}
        with self.client.post("/mcp", json=body, headers=headers, name=name, catch_response=True) as r:
            if r.status_code != 200 or r.json().get("result", {}).get("isError"):
                r.failure(f"status={r.status_code}")

    @task(3)
    def search(self):
        self._call("search_products", {"query": random.choice(QUERIES)})

    @task(2)
    def get(self):
        self._call("get_product", {"sku": random.choice(SKUS)})
