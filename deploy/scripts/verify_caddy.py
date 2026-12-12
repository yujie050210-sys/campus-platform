"""Verify the five frozen structural properties of Caddy's adapted JSON."""
from __future__ import annotations

import json
from pathlib import Path
import sys


def handlers(value):
    if isinstance(value, dict):
        if "handler" in value:
            yield value
        for child in value.values():
            yield from handlers(child)
    elif isinstance(value, list):
        for child in value:
            yield from handlers(child)


def hsts_match(value):
    if not isinstance(value, list) or len(value) != 1:
        return False
    matcher = value[0]
    if not isinstance(matcher, dict) or set(matcher) != {"not", "protocol"} or matcher["protocol"] != "https":
        return False
    negative = matcher["not"]
    return (isinstance(negative, list) and len(negative) == 1
            and isinstance(negative[0], dict) and set(negative[0]) == {"host"}
            and isinstance(negative[0]["host"], list)
            and set(negative[0]["host"]) == {"localhost", "127.0.0.1", "::1"})


def verify(document):
    servers = document["apps"]["http"]["servers"]
    found_server = False
    for name, server in servers.items():
        if not server.get("routes"):
            continue
        found_server = True
        root = server["routes"][0]["handle"][0]
        assert root["handler"] == "subroute", (name, "root is not subroute")
        routes = root["routes"]
        streamed, fallback, flush_values = [], [], []
        for index, route in enumerate(routes):
            for handler in handlers(route):
                if handler.get("handler") == "reverse_proxy":
                    if "flush_interval" in handler:
                        streamed.append(index)
                        flush_values.append(handler["flush_interval"])
                    else:
                        fallback.append(index)
        assert streamed and fallback, {"check": 1, "server": name, "S": streamed, "F": fallback}
        assert max(streamed) < min(fallback), {"check": 2, "S": streamed, "F": fallback}
        assert all(isinstance(value, int) and not isinstance(value, bool) and value == -1 for value in flush_values), {"check": 3, "flush_interval": flush_values}
        for index in set(streamed):
            encoders = [handler for handler in handlers(routes[index]) if handler.get("handler") in {"encode", "encoding"}]
            assert not encoders, {"check": 4, "server": name, "index": index, "encoding": encoders}
        hsts_routes = [route for route in routes if any(
            handler.get("handler") == "headers"
            and any(key.lower() == "strict-transport-security" for key in handler.get("response", {}).get("set", {}))
            for handler in handlers(route))]
        assert hsts_routes and all(hsts_match(route.get("match")) for route in hsts_routes), {
            "check": 5, "server": name, "hsts_matches": [route.get("match") for route in hsts_routes]}
        print(json.dumps({"server": name, "checks": 5, "S": sorted(set(streamed)), "F": sorted(set(fallback)), "status": "PASS"}))
    assert found_server, "No HTTP server routes found"


def main():
    try:
        verify(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig")))
    except (AssertionError, KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        print("Caddy verification failed: " + str(exc)[:2400], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
