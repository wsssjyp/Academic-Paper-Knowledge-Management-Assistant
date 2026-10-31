"""Host-side real queue/Redis recovery and SSE replay; models deliberately unconfigured."""
import json
import time
from datetime import datetime
from uuid import uuid4

import httpx

from faults import COMPOSE, owned_container, run, smoke


def post(client, path, payload, **kwargs):
    response = client.post(path, json=payload, **kwargs)
    response.raise_for_status()
    return response.json()


def main():
    redis = owned_container("redis")
    # Load the current consumer implementation on both isolated replicas.
    run([*COMPOSE, "restart", "api"])
    smoke()
    with httpx.Client(base_url="http://127.0.0.1:28080/api/v2", timeout=30) as client:
        post(client, "/auth/register", {"username": "reliability_" + uuid4().hex[:12],
            "password": "isolated-test-password-20261029"})
        project = post(client, "/workspaces", {"name": "Isolated queue acceptance"})
        thread = post(client, "/threads", {"title": "Redis recovery and SSE", "project_id": project["id"]})
        identifiers = []
        keys = [uuid4().hex, uuid4().hex]
        try:
            run(["docker", "stop", redis])
            for index, key in enumerate(keys):
                response = client.post(f"/threads/{thread['id']}/runs", json={
                    "goal": f"Isolated failure-path acceptance {index}", "kind": "async"},
                    headers={"Idempotency-Key": key})
                assert response.status_code == 503, response.text
                identifiers.append(response.json()["detail"]["run_id"])
        finally:
            run(["docker", "start", redis])
        deadline = time.monotonic() + 90
        results = []
        while time.monotonic() < deadline:
            responses = [client.get(f"/runs/{identifier}") for identifier in identifiers]
            for response in responses:
                response.raise_for_status()
            results = [response.json() for response in responses]
            if all(item["status"] in {"failed", "completed", "cancelled"} for item in results):
                break
            time.sleep(1)
        assert all(item["status"] == "failed" for item in results), results
        # Failure is expected: the stack intentionally has no real model key.
        assert results[0]["queue_sequence"] < results[1]["queue_sequence"]
        for index, (identifier, key) in enumerate(zip(identifiers, keys, strict=True)):
            replay = post(client, f"/threads/{thread['id']}/runs", {
                "goal": f"Isolated failure-path acceptance {index}", "kind": "async"},
                headers={"Idempotency-Key": key})
            assert replay["id"] == identifier
        events_response = client.get(f"/runs/{identifiers[0]}/events")
        events_response.raise_for_status()
        events = events_response.json()
        assert events
        second_response = client.get(f"/runs/{identifiers[1]}/events")
        second_response.raise_for_status()
        second_events = second_response.json()
        ended = next(event["created_at"] for event in events
            if event["type"] == "run.lifecycle" and event["payload"].get("new_status") == "failed")
        started = next(event["created_at"] for event in second_events
            if event["type"] == "run.lifecycle" and event["payload"].get("new_status") == "running")
        assert datetime.fromisoformat(ended) <= datetime.fromisoformat(started)
        pivot = events[len(events) // 2]["seq"]
        with client.stream("GET", f"/runs/{identifiers[0]}/events/stream",
            headers={"Last-Event-ID": str(pivot)}) as response:
            response.raise_for_status()
            lines = list(response.iter_lines())
        received = [int(line[4:]) for line in lines if line.startswith("id: ")]
        expected = [event["seq"] for event in events if event["seq"] > pivot]
        assert received == expected and len(set(received)) == len(received)
        assert "event: run.terminal" in lines
    print(json.dumps({"redis_lost_notification": "passed", "consumer_reconnect": "passed",
        "durable_queue_serial_execution": "passed", "admission_idempotency": "passed",
        "sse_last_event_id_replay": "passed", "model_scope": "Unconfigured-model failure path; not real model acceptance"}))


if __name__ == "__main__":
    main()
