
import time
import json
import threading
import os

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = 8765

STATE = {
    "scenario": "healthy",
    "requests": 0
}

LOCK = threading.Lock()
MEMORY_BLOCK = None


def cpu_workload():
    while True:
        if STATE["scenario"] in [
            "high_cpu", "combined_failure"
        ]:
            end = time.perf_counter() + 0.15

            while time.perf_counter() < end:
                sum(i * i for i in range(5000))

            time.sleep(0.01)
        else:
            time.sleep(0.05)


def memory_workload():
    global MEMORY_BLOCK

    while True:
        scenario = STATE["scenario"]

        if scenario in [
            "memory_pressure", "combined_failure"
        ]:
            if MEMORY_BLOCK is None:
                MEMORY_BLOCK = bytearray(
                    128 * 1024 * 1024
                )

                for i in range(
                    0, len(MEMORY_BLOCK), 4096
                ):
                    MEMORY_BLOCK[i] = 1

        else:
            MEMORY_BLOCK = None

        time.sleep(0.1)


class Handler(BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        pass

    def send_json(self, status, data):
        body = json.dumps(data).encode()

        self.send_response(status)
        self.send_header(
            "Content-Type", "application/json"
        )
        self.send_header(
            "Content-Length", str(len(body))
        )
        self.end_headers()

        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):

        if self.path == "/health":
            self.send_json(200, {
                "status": "running",
                "pid": os.getpid()
            })
            return

        if self.path.startswith("/scenario/"):

            scenario = self.path.split("/")[-1]

            allowed = [
                "healthy",
                "high_cpu",
                "memory_pressure",
                "high_latency",
                "high_error_rate",
                "combined_failure"
            ]

            if scenario not in allowed:
                self.send_json(400, {
                    "error": "Unsupported scenario"
                })
                return

            with LOCK:
                STATE["scenario"] = scenario
                STATE["requests"] = 0

            self.send_json(200, {
                "scenario": scenario
            })
            return

        if self.path == "/api/test":

            with LOCK:
                STATE["requests"] += 1
                request_number = STATE["requests"]
                scenario = STATE["scenario"]

            if scenario in [
                "high_latency",
                "combined_failure"
            ]:
                time.sleep(0.20)

            if scenario in [
                "high_error_rate",
                "combined_failure"
            ]:
                if request_number % 3 != 0:
                    self.send_json(503, {
                        "error": "Service failure"
                    })
                    return

            self.send_json(200, {
                "status": "success",
                "data": "HealOps test response"
            })
            return

        self.send_json(404, {
            "error": "Not found"
        })


threading.Thread(
    target=cpu_workload,
    daemon=True
).start()

threading.Thread(
    target=memory_workload,
    daemon=True
).start()

server = ThreadingHTTPServer(
    (HOST, PORT),
    Handler
)

print("HealOps test application started", flush=True)

server.serve_forever()
