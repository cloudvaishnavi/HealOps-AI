
import time
import json
import threading
import os

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {
    "scenario": "healthy",
    "requests": 0
}

MEMORY = None
LOCK = threading.Lock()


def workload():

    global MEMORY

    while True:

        scenario = STATE["scenario"]

        if scenario in [
            "memory_pressure",
            "combined_failure"
        ]:

            if MEMORY is None:

                MEMORY = bytearray(
                    96 * 1024 * 1024
                )

                for i in range(
                    0, len(MEMORY), 4096
                ):
                    MEMORY[i] = 1

        else:
            MEMORY = None

        if scenario in [
            "high_cpu",
            "combined_failure"
        ]:

            end = time.perf_counter() + 0.12

            while time.perf_counter() < end:
                sum(i ** 2 for i in range(3000))

            time.sleep(0.03)

        else:
            time.sleep(0.05)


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
                number = STATE["requests"]
                scenario = STATE["scenario"]

            if scenario == "healthy":

                time.sleep(
                    0.003 + (number % 4) * 0.002
                )

            if scenario in [
                "high_latency",
                "combined_failure"
            ]:

                time.sleep(
                    0.12 + (number % 3) * 0.03
                )

            if scenario in [
                "high_error_rate",
                "combined_failure"
            ]:

                if number % 5 < 3:

                    self.send_json(500, {
                        "error": "Internal service error"
                    })

                    return

            self.send_json(200, {
                "status": "success",
                "records": [
                    {"id": 1, "value": 20},
                    {"id": 2, "value": 35}
                ]
            })

            return

        self.send_json(404, {
            "error": "Not found"
        })


threading.Thread(
    target=workload,
    daemon=True
).start()

server = ThreadingHTTPServer(
    ("127.0.0.1", 8765),
    Handler
)

server.serve_forever()
