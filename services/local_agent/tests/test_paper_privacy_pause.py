"""Full privacy stop through the public API with a disposable synthetic household."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from home_study_agent.device_registry import DeviceRegistry
from test_automatic_paper_entry import CAMERA, bind, client_for, open_paper, start


def register(client, sid, role="document_camera"):
    return client.post(f"/v1/sessions/{sid}/devices/register", json={
        "device_type": role, "system_id_hash": CAMERA if role == "document_camera" else role * 4,
        "capabilities": {},
    })


def pause_all(client, sid, action="privacy-stop-all"):
    return client.post(f"/v1/sessions/{sid}/observation/pause",
                       json={"client_action_id": action, "scope": "all"})


def parent(client):
    token = client.post("/v1/parent/unlock", json={"pin": "4826"}).json()["parent_token"]
    return {"X-HSC-Parent": token}


def resume_body(paused):
    return {"client_action_id": "privacy-parent-resume", "scope": "all",
            "expected_generation": paused["observation_generation"],
            "expected_revision": paused["observation_revision"]}


def test_privacy_revokes_devices_until_new_authorized_intent_after_restart(tmp_path):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client)["session_id"]
        base = f"/v1/sessions/{sid}"
        monitor = base + "/document-monitor"
        client.post(monitor + "/start", json={"client_action_id": "start-observing"}).raise_for_status()
        leases = {r: register(client, sid, r).json()["lease_id"]
                  for r in ("document_camera", "camera", "microphone")}
        paused = pause_all(client, sid).json()
        assert paused["full_privacy_paused"]
        assert pause_all(client, sid).json()["observation_control"]["effect"] == "replayed"
        assert client.post(base + "/observation/pause", json={"client_action_id": "privacy-stop-all"}).status_code == 409
        with client.app.state.repository.database.connect() as db:
            assert db.execute("""SELECT COUNT(*) FROM sensor_lease WHERE session_id=?
                AND status='released' AND release_reason='privacy_pause'""", (sid,)).fetchone()[0] == 3
        for role, lease in leases.items():
            assert register(client, sid, role).status_code == 409
            assert client.post(f"/v1/device-leases/{lease}/renew").status_code == 404
            if role != "microphone":
                assert client.post(f"/v1/device-leases/{lease}/confirm-frame",
                                   json={"width": 1280, "height": 720}).status_code == 404
        for command in ("start", "resume"):
            assert client.post(monitor + "/" + command, json={"client_action_id": "late-" + command + "-001"}).status_code == 409
        assert client.get(monitor).json()["status"] == "paused"
        # A late camera-only command cannot grant a narrower privacy stop.
        narrowed = client.post(base + "/observation/pause", json={"client_action_id": "pause-camera-001"}).json()
        assert narrowed["full_privacy_paused"]
        assert client.post(base + "/observation/resume", headers=parent(client), json=resume_body(paused)).status_code == 409
    with client_for(tmp_path) as client:
        assert open_paper(client, sid).json()["full_privacy_paused"]
        assert register(client, sid).status_code == 409
        body = resume_body(client.get(base).json()["session"])
        assert client.post(base + "/observation/resume", json=body).status_code in (401, 403)
        assert client.post(base + "/observation/resume", json={**body, "scope": "camera"}).status_code == 409
        assert client.get(monitor).json()["status"] == "paused"
        restored = client.post(base + "/observation/resume", headers=parent(client), json=body)
        restored.raise_for_status()
        assert restored.json()["observation_status"] == "enabled"
        assert not client.get(base).json()["session"].get("full_privacy_paused")
        assert client.get(monitor).json()["status"] == "active"
        with client.app.state.repository.database.connect() as db:
            assert db.execute("SELECT status FROM observation_qualification WHERE session_id=?", (sid,)).fetchone()[0] == "paused"
            assert not db.execute("SELECT 1 FROM sensor_lease WHERE session_id=? AND status='active'", (sid,)).fetchone()
        for lease in leases.values():
            assert client.post(f"/v1/device-leases/{lease}/renew").status_code == 404
        fresh = register(client, sid).json()["lease_id"]
        assert client.post(f"/v1/device-leases/{fresh}/confirm-frame",
                           json={"width": 1280, "height": 720}).status_code == 200


def test_explicit_document_pause_survives_global_stop_and_parent_resume(tmp_path):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client)["session_id"]
        base = f"/v1/sessions/{sid}"
        monitor = base + "/document-monitor"
        client.post(monitor + "/pause", json={"client_action_id": "pause-paper-only",
                                              "pause_origin": "document_control"}).raise_for_status()
        stopped = pause_all(client, sid).json()
        client.post(base + "/observation/resume", json=resume_body(stopped), headers=parent(client)).raise_for_status()
        assert client.get(monitor).json()["status"] == "paused"


@pytest.mark.parametrize("method", ["register", "renew", "confirm_frame"])
def test_inflight_camera_command_cannot_acquire_or_extend_reading_after_global_stop(tmp_path, monkeypatch, method):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client)["session_id"]
        lease = register(client, sid).json()["lease_id"]
        entered, finish = Event(), Event()
        original = getattr(DeviceRegistry, method)

        def delayed(*args, **kwargs):
            entered.set()
            assert finish.wait(10)
            return original(*args, **kwargs)

        def request():
            # Exercise the registry from a separate worker while the HTTP stop
            # transaction runs, without blocking the ASGI event loop.
            registry = DeviceRegistry(client.app.state.repository.database)
            args = {"register": (sid, "document_camera", CAMERA, {}),
                    "renew": (lease,), "confirm_frame": (lease, 1280, 720)}
            return getattr(registry, method)(*args[method])

        monkeypatch.setattr(DeviceRegistry, method, delayed)
        with ThreadPoolExecutor(1) as workers:
            future = workers.submit(request)
            try:
                assert entered.wait(10)
                pause_all(client, sid).raise_for_status()
            finally:
                finish.set()
            error = future.exception(timeout=10)
            assert type(error).__name__ == ("ObservationPausedError" if method == "register" else "UnknownSensorLeaseError")
