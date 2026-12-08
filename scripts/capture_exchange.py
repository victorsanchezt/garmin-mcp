"""Record a real MCP conversation with this server, for the guide on my website. Read-only.

Usage:
    uv run python scripts/capture_exchange.py           # writes mcp_exchange.json here

It plays the part of Claude's MCP client: it starts the server the same way the
Claude app does (as a child program), then talks to it over stdin/stdout:

    1. initialize            -> "hello, which protocol version and features?"
    2. notifications/initialized -> "ok, ready" (no reply expected)
    3. tools/list            -> "which tools do you offer?"
    4. tools/call list_dives -> "run list_dives"

Every message is printed and saved exactly as sent, one JSON object per line,
which is what MCP's stdio transport is. Dives are trimmed to the newest one in
the printout, and GPS points are dropped; the full reply stays in the file
(gitignored, as it includes locations).
"""
import json
import subprocess
import sys

out_path = sys.argv[1] if len(sys.argv) > 1 else "mcp_exchange.json"

server = subprocess.Popen(
    [sys.executable, "-m", "garmin_mcp.server"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=open("mcp_server.log", "w"),  # the server's own logs, kept out of the printout
    text=True,
)
log: list[dict] = []


def send(msg: dict) -> None:
    log.append({"direction": "client -> server", "message": msg})
    server.stdin.write(json.dumps(msg) + "\n")
    server.stdin.flush()


def receive() -> dict:
    line = server.stdout.readline()
    if not line:
        sys.exit("The server stopped without answering. Its error is in mcp_server.log.")
    msg = json.loads(line)
    log.append({"direction": "server -> client", "message": msg})
    return msg


send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "capture-script", "version": "0.1"},
}})
receive()
send({"jsonrpc": "2.0", "method": "notifications/initialized"})
send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
receive()
print("Asking Garmin for your dives, this takes a few seconds...", file=sys.stderr)
send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
      "params": {"name": "list_dives", "arguments": {}}})
receive()

server.stdin.close()
server.wait(timeout=10)

with open(out_path, "w") as f:
    json.dump(log, f, indent=2)


def trimmed(value):
    """Shorten long dive lists to the first dive and drop GPS, for the printout only."""
    if isinstance(value, list) and len(value) > 1 and all(isinstance(v, dict) for v in value):
        return [trimmed(value[0]), f"... {len(value) - 1} more"]
    if isinstance(value, dict):
        return {k: trimmed(v) for k, v in value.items() if k not in ("lat", "lon")}
    if isinstance(value, str) and value.startswith("[{"):
        try:
            return "TEXT: " + json.dumps(trimmed(json.loads(value)))
        except ValueError:
            pass
    return value


for entry in log:
    print(f"\n--- {entry['direction']} ---")
    print(json.dumps(trimmed(entry["message"]), indent=2))
print(f"\nSaved the full exchange to {out_path}", file=sys.stderr)
