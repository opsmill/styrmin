"""Script run inside the agent pod by ``test_agent_auth.py``.

The test passes the text of this file to ``python -c`` in the agent container,
with one argument: a JSON object ``{"requests": [...], "callers": [...]}``.

- Each request is ``{"name", "query", "variables"}`` for a GraphQL request to
  ``/graphql``, ``{"name", "path"}`` for a GET of a REST route, or ``{"name", "path", "json", "headers"}``
  for a POST.
- Each caller is ``{"name", "token", "protocol"}``. ``token`` is ``null`` for no
  ``Authorization`` header, ``"agent"`` for the agent's own token read from
  ``STYRMIN_AGENT_TOKEN_FILE``, or another value sent as the bearer token.
  ``protocol`` is the ``X-Styrmin-Agent-Protocol`` value, or ``null`` to leave
  the header out.

It prints one JSON object per line: the caller, the request, the HTTP status,
the ``extensions.code`` of each GraphQL error and whether the response carried
any data. It never prints a token.
"""

from __future__ import annotations

import json
import os
import sys

import httpx

PROTOCOL_HEADER = "X-Styrmin-Agent-Protocol"


def _headers(caller: dict) -> dict[str, str]:
    headers: dict[str, str] = {}
    token = caller["token"]
    if token == "agent":
        with open(os.environ["STYRMIN_AGENT_TOKEN_FILE"]) as token_file:
            token = token_file.read().strip()
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if caller["protocol"] is not None:
        headers[PROTOCOL_HEADER] = caller["protocol"]
    return headers


def _summary(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {"codes": [], "has_data": False, "body": response.text[:300]}
    if not isinstance(body, dict):
        return {"codes": [], "has_data": False, "body": str(body)[:300]}
    data = body.get("data")
    return {
        "codes": [
            (error.get("extensions") or {}).get("code")
            for error in body.get("errors") or []
        ],
        "has_data": isinstance(data, dict)
        and any(value is not None for value in data.values()),
        "body": "" if body.get("errors") else json.dumps(body)[:300],
    }


def main() -> None:
    spec = json.loads(sys.argv[1])
    base_url = os.environ["STYRMIN_URL_API"].rstrip("/")
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        for caller in spec["callers"]:
            headers = _headers(caller)
            for request in spec["requests"]:
                if "json" in request:
                    response = client.post(
                        request["path"],
                        json=request["json"],
                        headers=headers | request.get("headers", {}),
                    )
                elif "path" in request:
                    response = client.get(request["path"], headers=headers)
                else:
                    response = client.post(
                        "/graphql",
                        json={
                            "query": request["query"],
                            "variables": request["variables"],
                        },
                        headers=headers,
                    )
                print(
                    json.dumps(
                        {
                            "caller": caller["name"],
                            "request": request["name"],
                            "status": response.status_code,
                            **_summary(response),
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
