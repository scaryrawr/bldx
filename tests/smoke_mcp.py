"""Opt-in network smoke test against the actual media-mcp GitHub project."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--repo", default="git:github.com/scaryrawr/media-mcp")
    options = parser.parse_args()
    binary = Path(__file__).resolve().parents[1] / "bldx"
    command = [str(binary)]
    if options.offline:
        command.append("--offline")
    command.append(options.repo)
    messages = [
        {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "bldx-smoke", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    result = subprocess.run(
        command, input="".join(json.dumps(m) + "\n" for m in messages),
        text=True, capture_output=True, timeout=300,
    )
    sys.stderr.write(result.stderr)
    if result.returncode:
        raise SystemExit(result.returncode)
    # Parsing every stdout line also verifies that build/fetch output never leaks into MCP.
    replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    by_id = {reply["id"]: reply for reply in replies if "id" in reply}
    server = by_id[1]["result"]["serverInfo"]
    assert server["name"] == "media-mcp", server
    tools = by_id[2]["result"]["tools"]
    # media-mcp intentionally advertises no tools when model providers are unconfigured.
    assert isinstance(tools, list), "expected a tools/list array"
    print(json.dumps({"serverInfo": server, "tools": [tool["name"] for tool in tools]}, indent=2))
    print("PASS: initialize + tools/list; stdout contains only MCP JSON")


if __name__ == "__main__":
    main()
