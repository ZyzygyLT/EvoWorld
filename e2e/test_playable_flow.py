from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest
from playwright.sync_api import Page, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
API_URL = "http://127.0.0.1:8420"
WEB_URL = "http://127.0.0.1:5173"


def _wait_for_http(url: str, process: subprocess.Popen, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = ""
            if process.stdout:
                output = process.stdout.read()
            raise RuntimeError(
                f"process exited before {url} became ready "
                f"(code={process.returncode}); output={output[-4000:]}"
            )
        try:
            with urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except (OSError, URLError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise TimeoutError(f"{url} did not become ready: {last_error!r}")


def _start_api(env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn",
            "worldsim.server.app:app",
            "--host", "127.0.0.1",
            "--port", "8420",
            "--log-level", "warning",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@pytest.fixture
def running_game(tmp_path):
    db_path = tmp_path / "playable-e2e.sqlite3"
    env = os.environ.copy()
    env["WORLDSIM_DB"] = f"sqlite:///{db_path}"
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONUNBUFFERED"] = "1"

    api = _start_api(env)
    web = subprocess.Popen(
        [
            "npm", "run", "start", "--",
            "--host", "127.0.0.1",
            "--port", "5173",
            "--strictPort",
        ],
        cwd=ROOT / "web",
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_for_http(f"{API_URL}/api/meta", api)
        _wait_for_http(WEB_URL, web)
        yield {"api": api, "env": env}
    finally:
        _stop_process(web)
        _stop_process(api)


def _register_owner() -> str:
    username = f"e2e{time.time_ns()}"
    payload = json.dumps({"username": username, "password": "pass1234"}).encode()
    request = Request(
        f"{API_URL}/api/auth/register",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            assert response.status == 200
            return json.loads(response.read())["token"]
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise AssertionError(f"owner registration failed: {error.code} {detail}") from error


def test_create_run_leave_restart_and_recover_world(running_game):
    token = _register_owner()
    websocket_urls: list[str] = []
    observed_months: list[int] = []

    def record_socket(socket):
        if "/api/ws/" not in socket.url:
            return
        websocket_urls.append(socket.url)

        def record_frame(frame):
            try:
                payload = json.loads(frame)
            except (TypeError, ValueError):
                return
            if payload.get("type") == "tick" and isinstance(payload.get("month"), int):
                observed_months.append(payload["month"])

        socket.on("framereceived", record_frame)

    def wait_for_month(page: Page, target: int, timeout: float = 12.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if observed_months and max(observed_months) >= target:
                return
            page.wait_for_timeout(100)
        raise AssertionError(
            f"simulation did not reach month {target}; observed={observed_months[-10:]}"
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.clock.install()
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en');"
            )
            page.on("websocket", record_socket)

            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_role("button", name="my worlds").wait_for()
            page.get_by_role("button", name="my worlds").click()

            page.get_by_placeholder("e.g. The Shattered Vale").fill("Playable Journey")
            page.get_by_label("Map size").select_option("small")
            page.get_by_role("button", name="🌍 generate & observe").click()

            page.locator('span[title="connected"]').wait_for()
            page.locator("canvas").first.wait_for()
            assert len(websocket_urls) == 1

            # The first-world tutorial intentionally blocks the map until acknowledged.
            page.get_by_role("button", name="Got it").click()

            # Verify the shared simulation controls against actual server ticks.
            initial_month = max(observed_months)
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, initial_month + 1)
            page.get_by_role("button", name="⏸ pause").click()
            page.wait_for_timeout(1_000)  # allow the persisted pause transition to settle
            paused_month = max(observed_months)
            page.wait_for_timeout(1_000)
            assert max(observed_months) == paused_month, "paused worlds must not keep advancing"

            page.get_by_role("button", name="x3").click()
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, paused_month + 3)
            page.get_by_role("button", name="⏸ pause").click()
            page.wait_for_timeout(750)

            # Historical navigation must switch out of live mode and return cleanly.
            timeline = page.locator('input[type="range"]')
            timeline.wait_for()
            if int(timeline.get_attribute("max") or "0") > 0:
                timeline.fill("0")
                page.get_by_text("◀ REPLAY").wait_for()
                page.get_by_role("button", name="Live").click()
                page.get_by_text("• LIVE").wait_for()

            # Chronicle filters must be operable without breaking the live view.
            page.locator('button[title^="⚔"]').first.click()
            page.get_by_role("button", name="all").click()

            # Inspect a live realm through the ranking and its detailed tabs.
            realm_card = page.locator('aside div[style*="cursor: pointer"]').first
            realm_card.wait_for()
            realm_card.click()
            page.get_by_text("Population", exact=True).wait_for()
            page.get_by_role("button", name="Sites", exact=True).click()
            page.get_by_text("Settlements", exact=False).wait_for()
            page.get_by_role("button", name="Diplo", exact=True).click()
            page.get_by_role("button", name="Log", exact=True).click()

            page.get_by_role("button", name="‹ worlds").click()
            page.get_by_role("button", name="🌍 generate & observe").wait_for()
            page.wait_for_timeout(1_500)
            assert len(websocket_urls) == 1, "leaving a world must cancel its reconnect loop"

            # A real process restart must recover from the same durable SQLite DB.
            old_api = running_game["api"]
            _stop_process(old_api)
            new_api = _start_api(running_game["env"])
            running_game["api"] = new_api
            _wait_for_http(f"{API_URL}/api/meta", new_api)
            page.wait_for_timeout(500)

            page.get_by_role("button", name="Playable Journey").click()
            page.locator('span[title="connected"]').wait_for()
            assert len(websocket_urls) == 2, "recovered world must create one fresh socket"
            assert max(observed_months) >= paused_month + 3, (
                "server restart must recover the last confirmed checkpoint month"
            )
            page.get_by_role("button", name="▶ run").wait_for()
            recovered_month = max(observed_months)
            page.wait_for_timeout(1_000)
            assert max(observed_months) == recovered_month, (
                "a recovered paused world must remain paused after server restart"
            )
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, recovered_month + 1)
            page.get_by_role("button", name="⏸ pause").click()

        finally:
            browser.close()


def test_league_creation_claim_and_standings(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_text("Claim a kingdom.", exact=False).click()
            page.get_by_placeholder("e.g. The Shattered Vale").fill("League E2E")
            page.get_by_label("Map size").select_option("small")
            page.get_by_label("Season ends at year").fill("12")
            with page.expect_response(
                lambda response: response.url.endswith("/api/worlds")
                and response.request.method == "POST"
            ) as created_response:
                page.get_by_role("button", name="⚔ found the league").click()
            created = created_response.value
            assert created.ok, f"league creation failed: {created.status} {created.text()}"
            world = created.json()
            world_id = world["id"]

            page.locator('span[title="connected"]').wait_for()
            page.locator("canvas").first.wait_for()
            realm_card = page.locator('aside div[style*="cursor: pointer"]').first
            realm_card.wait_for()
            realm_card.click()
            page.get_by_role(
                "button", name="⚽ claim this realm for the league"
            ).click()

            def api_get(path: str):
                request = Request(
                    f"{API_URL}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urlopen(request, timeout=10) as response:
                    return json.loads(response.read())

            deadline = time.monotonic() + 12
            claims = []
            standings = []
            while time.monotonic() < deadline:
                claims = api_get(f"/api/worlds/{world_id}/claims")
                standings = api_get(f"/api/worlds/{world_id}/standings")
                if len(claims) == 1 and len(standings) == 1:
                    break
                page.wait_for_timeout(200)
            assert len(claims) == 1, f"expected one persisted claim, got {claims}"
            claim = claims[0]
            assert claim["user_name"].startswith("Oracle-")
            assert claim["points"] == 0
            assert len(standings) == 1
            assert standings[0]["kingdom_id"] == claim["kingdom_id"]
            assert standings[0]["points"] == 0
            assert standings[0]["rank"] == 1

            # The API must enforce one kingdom per player, even if a second
            # claim is submitted outside the UI.
            payload = json.dumps({
                "kingdom_id": claim["kingdom_id"] + 1,
                "user_token": token,
                "user_name": claim["user_name"],
            }).encode()
            duplicate = Request(
                f"{API_URL}/api/worlds/{world_id}/claims",
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with pytest.raises(HTTPError) as error:
                urlopen(duplicate, timeout=10)
            assert error.value.code == 400
            assert len(api_get(f"/api/worlds/{world_id}/claims")) == 1
        finally:
            browser.close()


def test_world_visibility_owner_and_public_data_boundary(running_game):
    owner_token = _register_owner()
    outsider_token = _register_owner()

    def api_request(method: str, path: str, token: str | None = None, body=None):
        headers = {}
        data = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = Request(
            f"{API_URL}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    status, created = api_request(
        "POST",
        "/api/worlds",
        owner_token,
        {
            "seed": 731,
            "width": 32,
            "height": 32,
            "n_civilized": 1,
            "n_tribal": 0,
            "n_beasts": 0,
            "name": "Privacy E2E",
            "mode": "single",
        },
    )
    assert status == 200, f"world creation failed: {status} {created}"
    world_id = created["id"]

    # Private by default: only the owner may read the full simulation state.
    status, owner_state = api_request("GET", f"/api/worlds/{world_id}", owner_token)
    assert status == 200
    assert "kingdoms" in owner_state
    assert "chronicle" in owner_state

    status, _ = api_request("GET", f"/api/worlds/{world_id}")
    assert status == 404
    status, _ = api_request("GET", f"/api/worlds/{world_id}", outsider_token)
    assert status == 404

    # Publishing exposes only the documented bounded public representation.
    status, visibility = api_request(
        "PUT",
        f"/api/worlds/{world_id}/visibility",
        owner_token,
        {"visibility": "public"},
    )
    assert status == 200
    assert visibility["visibility"] == "public"

    status, public_detail = api_request(
        "GET", f"/api/worlds/{world_id}", outsider_token
    )
    assert status == 200
    assert public_detail["id"] == world_id
    assert "world" in public_detail
    for forbidden in ("kingdoms", "chronicle", "battle_heat", "state_json"):
        assert forbidden not in public_detail, (
            f"public world detail leaked private field: {forbidden}"
        )

    # Withdrawing publication immediately closes third-party access again.
    status, _ = api_request(
        "PUT",
        f"/api/worlds/{world_id}/visibility",
        owner_token,
        {"visibility": "private"},
    )
    assert status == 200
    status, _ = api_request("GET", f"/api/worlds/{world_id}", outsider_token)
    assert status == 404
    status, _ = api_request("GET", f"/api/worlds/{world_id}", owner_token)
    assert status == 200


def test_websocket_privacy_for_private_and_public_worlds(running_game):
    owner_token = _register_owner()
    outsider_token = _register_owner()

    def api_request(method: str, path: str, token: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(f"{API_URL}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    status, world = api_request(
        "POST",
        "/api/worlds",
        owner_token,
        {
            "seed": 947,
            "width": 32,
            "height": 32,
            "n_civilized": 1,
            "n_tribal": 0,
            "n_beasts": 0,
            "name": "WebSocket Privacy E2E",
            "mode": "single",
        },
    )
    assert status == 200, f"world creation failed: {status} {world}"
    world_id = world["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.goto(WEB_URL, wait_until="domcontentloaded")

            owner_message = page.evaluate(
                """async ({url}) => await new Promise((resolve, reject) => {
                    const ws = new WebSocket(url);
                    window.__ownerWorldSocket = ws;
                    const timer = setTimeout(() => reject(new Error('owner socket timed out')), 5000);
                    ws.onmessage = event => {
                        const data = JSON.parse(event.data);
                        if (data.type === 'tick') {
                            clearTimeout(timer);
                            resolve(data);
                        }
                    };
                    ws.onerror = () => {
                        clearTimeout(timer);
                        reject(new Error('owner socket failed'));
                    };
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={owner_token}"},
            )
            assert owner_message["type"] == "tick"

            private_result = page.evaluate(
                """async ({url}) => await new Promise(resolve => {
                    const ws = new WebSocket(url);
                    const timer = setTimeout(() => resolve({timeout: true}), 5000);
                    ws.onclose = event => {
                        clearTimeout(timer);
                        resolve({code: event.code});
                    };
                    ws.onerror = () => {};
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={outsider_token}"},
            )
            assert private_result == {"code": 4404}, private_result

            status, visibility = api_request(
                "PUT",
                f"/api/worlds/{world_id}/visibility",
                owner_token,
                {"visibility": "public"},
            )
            assert status == 200, visibility

            public_result = page.evaluate(
                """async ({url}) => await new Promise(resolve => {
                    const ws = new WebSocket(url);
                    const messages = [];
                    const timer = setTimeout(() => {
                        ws.close();
                        resolve({messages});
                    }, 900);
                    ws.onmessage = event => messages.push(JSON.parse(event.data));
                    ws.onerror = () => {
                        clearTimeout(timer);
                        resolve({error: true, messages});
                    };
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={outsider_token}"},
            )
            assert "error" not in public_result, public_result
            assert len(public_result["messages"]) == 1, public_result
            public_message = public_result["messages"][0]
            assert public_message["type"] == "world"
            for forbidden in ("kingdoms", "chronicle", "battle_heat", "state_json"):
                assert forbidden not in public_message, (
                    f"public WebSocket leaked private field: {forbidden}"
                )
        finally:
            page.evaluate(
                "() => window.__ownerWorldSocket?.close()"
            )
            browser.close()


def test_first_play_tutorial_is_localized_and_remembers_dismissal(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'es'); "
                + "if (!sessionStorage.getItem('tutorial_e2e_initialized')) { "
                + "localStorage.removeItem('worldsim_tutorial_done'); "
                + "sessionStorage.setItem('tutorial_e2e_initialized', '1'); }"
            )
            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_placeholder("p. ej. El Valle Quebrado").fill("Tutorial E2E")
            page.get_by_label("Tamaño del mapa").select_option("small")
            page.get_by_role("button", name="🌍 generar y observar").click()

            dialog = page.get_by_role("dialog", name="Cómo jugar")
            dialog.wait_for()
            assert "La simulación decide por sí sola" in dialog.inner_text()
            assert "Reclamarlo representa tu participación" in dialog.inner_text()
            page.get_by_role("button", name="Entendido").click()
            assert page.get_by_role("dialog").count() == 0
            assert page.evaluate(
                "() => localStorage.getItem('worldsim_tutorial_done')"
            ) == "1"

            # The preference must survive a reload and reopening the deep-linked world.
            page.reload(wait_until="domcontentloaded")
            page.locator('span[title="connected"]').wait_for()
            assert page.get_by_role("dialog").count() == 0
        finally:
            browser.close()

def test_failed_world_open_has_a_real_retry_action(running_game):
    token = _register_owner()
    payload = json.dumps({
        "seed": 1207,
        "width": 32,
        "height": 32,
        "n_civilized": 1,
        "n_tribal": 0,
        "n_beasts": 0,
        "name": "Retry Open E2E",
        "mode": "single",
    }).encode()
    request = Request(
        f"{API_URL}/api/worlds",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        assert response.status == 200
        world_id = json.loads(response.read())["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en');"
            )
            open_attempts = 0

            def fail_first_open(route):
                nonlocal open_attempts
                if route.request.method == "GET":
                    open_attempts += 1
                    if open_attempts == 1:
                        route.fulfill(
                            status=503,
                            content_type="application/json",
                            body=json.dumps({"detail": "Temporary open failure"}),
                        )
                        return
                route.continue_()

            page.route(f"**/api/worlds/{world_id}", fail_first_open)
            page.goto(f"{WEB_URL}/?world={world_id}", wait_until="domcontentloaded")

            alert = page.get_by_role("alert")
            alert.wait_for()
            assert "Temporary open failure" in alert.inner_text()
            assert page.get_by_role(
                "button", name="try opening again"
            ).is_visible()

            # The retry must repeat the failed world-detail request, not just refresh the gallery.
            page.get_by_role("button", name="try opening again").click()
            page.locator('span[title="connected"]').wait_for()
            assert open_attempts == 2, (
                f"expected exactly one failed request and one retry, got {open_attempts}"
            )
        finally:
            browser.close()



def test_manual_websocket_reconnect_after_automatic_retries_are_exhausted(running_game):
    token = _register_owner()
    payload = json.dumps({
        "seed": 1709,
        "width": 32,
        "height": 32,
        "n_civilized": 1,
        "n_tribal": 0,
        "n_beasts": 0,
        "name": "Manual Reconnect E2E",
        "mode": "single",
    }).encode()
    request = Request(
        f"{API_URL}/api/worlds",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        assert response.status == 200
        world_id = json.loads(response.read())["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + """(() => {
                    let attempts = 0;
                    window.__worldSocketAttempts = 0;
                    window.__retryDelays = [];
                    const nativeSetTimeout = window.setTimeout.bind(window);
                    window.setTimeout = (callback, delay, ...args) => {
                        if ([1000, 2000, 4000, 8000, 16000].includes(Number(delay))) {
                            window.__retryDelays.push(Number(delay));
                        }
                        return nativeSetTimeout(callback, delay, ...args);
                    };
                    // Deterministic transport: first six handshakes fail before open;
                    // the seventh succeeds, allowing the test to verify manual recovery.
                    window.WebSocket = class {
                        constructor() {
                            attempts += 1;
                            window.__worldSocketAttempts = attempts;
                            this.readyState = 0;
                            nativeSetTimeout(() => {
                                if (attempts <= 6) {
                                    this.readyState = 3;
                                    this.onclose?.({ code: 1006, reason: 'simulated handshake failure' });
                                } else {
                                    this.readyState = 1;
                                    this.onopen?.({});
                                }
                            }, 0);
                        }
                        send() {}
                        close() {
                            if (this.readyState === 3) return;
                            this.readyState = 3;
                            this.onclose?.({ code: 1000, reason: 'closed' });
                        }
                    };nnotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest
from playwright.sync_api import Page, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
API_URL = "http://127.0.0.1:8420"
WEB_URL = "http://127.0.0.1:5173"


def _wait_for_http(url: str, process: subprocess.Popen, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = ""
            if process.stdout:
                output = process.stdout.read()
            raise RuntimeError(
                f"process exited before {url} became ready "
                f"(code={process.returncode}); output={output[-4000:]}"
            )
        try:
            with urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except (OSError, URLError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise TimeoutError(f"{url} did not become ready: {last_error!r}")


def _start_api(env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn",
            "worldsim.server.app:app",
            "--host", "127.0.0.1",
            "--port", "8420",
            "--log-level", "warning",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@pytest.fixture
def running_game(tmp_path):
    db_path = tmp_path / "playable-e2e.sqlite3"
    env = os.environ.copy()
    env["WORLDSIM_DB"] = f"sqlite:///{db_path}"
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONUNBUFFERED"] = "1"

    api = _start_api(env)
    web = subprocess.Popen(
        [
            "npm", "run", "start", "--",
            "--host", "127.0.0.1",
            "--port", "5173",
            "--strictPort",
        ],
        cwd=ROOT / "web",
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_for_http(f"{API_URL}/api/meta", api)
        _wait_for_http(WEB_URL, web)
        yield {"api": api, "env": env}
    finally:
        _stop_process(web)
        _stop_process(api)


def _register_owner() -> str:
    username = f"e2e{time.time_ns()}"
    payload = json.dumps({"username": username, "password": "pass1234"}).encode()
    request = Request(
        f"{API_URL}/api/auth/register",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            assert response.status == 200
            return json.loads(response.read())["token"]
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise AssertionError(f"owner registration failed: {error.code} {detail}") from error


def test_create_run_leave_restart_and_recover_world(running_game):
    token = _register_owner()
    websocket_urls: list[str] = []
    observed_months: list[int] = []

    def record_socket(socket):
        if "/api/ws/" not in socket.url:
            return
        websocket_urls.append(socket.url)

        def record_frame(frame):
            try:
                payload = json.loads(frame)
            except (TypeError, ValueError):
                return
            if payload.get("type") == "tick" and isinstance(payload.get("month"), int):
                observed_months.append(payload["month"])

        socket.on("framereceived", record_frame)

    def wait_for_month(page: Page, target: int, timeout: float = 12.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if observed_months and max(observed_months) >= target:
                return
            page.wait_for_timeout(100)
        raise AssertionError(
            f"simulation did not reach month {target}; observed={observed_months[-10:]}"
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.clock.install()
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en');"
            )
            page.on("websocket", record_socket)

            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_role("button", name="my worlds").wait_for()
            page.get_by_role("button", name="my worlds").click()

            page.get_by_placeholder("e.g. The Shattered Vale").fill("Playable Journey")
            page.get_by_label("Map size").select_option("small")
            page.get_by_role("button", name="🌍 generate & observe").click()

            page.locator('span[title="connected"]').wait_for()
            page.locator("canvas").first.wait_for()
            assert len(websocket_urls) == 1

            # The first-world tutorial intentionally blocks the map until acknowledged.
            page.get_by_role("button", name="Got it").click()

            # Verify the shared simulation controls against actual server ticks.
            initial_month = max(observed_months)
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, initial_month + 1)
            page.get_by_role("button", name="⏸ pause").click()
            page.wait_for_timeout(1_000)  # allow the persisted pause transition to settle
            paused_month = max(observed_months)
            page.wait_for_timeout(1_000)
            assert max(observed_months) == paused_month, "paused worlds must not keep advancing"

            page.get_by_role("button", name="x3").click()
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, paused_month + 3)
            page.get_by_role("button", name="⏸ pause").click()
            page.wait_for_timeout(750)

            # Historical navigation must switch out of live mode and return cleanly.
            timeline = page.locator('input[type="range"]')
            timeline.wait_for()
            if int(timeline.get_attribute("max") or "0") > 0:
                timeline.fill("0")
                page.get_by_text("◀ REPLAY").wait_for()
                page.get_by_role("button", name="Live").click()
                page.get_by_text("• LIVE").wait_for()

            # Chronicle filters must be operable without breaking the live view.
            page.locator('button[title^="⚔"]').first.click()
            page.get_by_role("button", name="all").click()

            # Inspect a live realm through the ranking and its detailed tabs.
            realm_card = page.locator('aside div[style*="cursor: pointer"]').first
            realm_card.wait_for()
            realm_card.click()
            page.get_by_text("Population", exact=True).wait_for()
            page.get_by_role("button", name="Sites", exact=True).click()
            page.get_by_text("Settlements", exact=False).wait_for()
            page.get_by_role("button", name="Diplo", exact=True).click()
            page.get_by_role("button", name="Log", exact=True).click()

            page.get_by_role("button", name="‹ worlds").click()
            page.get_by_role("button", name="🌍 generate & observe").wait_for()
            page.wait_for_timeout(1_500)
            assert len(websocket_urls) == 1, "leaving a world must cancel its reconnect loop"

            # A real process restart must recover from the same durable SQLite DB.
            old_api = running_game["api"]
            _stop_process(old_api)
            new_api = _start_api(running_game["env"])
            running_game["api"] = new_api
            _wait_for_http(f"{API_URL}/api/meta", new_api)
            page.wait_for_timeout(500)

            page.get_by_role("button", name="Playable Journey").click()
            page.locator('span[title="connected"]').wait_for()
            assert len(websocket_urls) == 2, "recovered world must create one fresh socket"
            assert max(observed_months) >= paused_month + 3, (
                "server restart must recover the last confirmed checkpoint month"
            )
            page.get_by_role("button", name="▶ run").wait_for()
            recovered_month = max(observed_months)
            page.wait_for_timeout(1_000)
            assert max(observed_months) == recovered_month, (
                "a recovered paused world must remain paused after server restart"
            )
            page.get_by_role("button", name="▶ run").click()
            wait_for_month(page, recovered_month + 1)
            page.get_by_role("button", name="⏸ pause").click()

        finally:
            browser.close()


def test_league_creation_claim_and_standings(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_text("Claim a kingdom.", exact=False).click()
            page.get_by_placeholder("e.g. The Shattered Vale").fill("League E2E")
            page.get_by_label("Map size").select_option("small")
            page.get_by_label("Season ends at year").fill("12")
            with page.expect_response(
                lambda response: response.url.endswith("/api/worlds")
                and response.request.method == "POST"
            ) as created_response:
                page.get_by_role("button", name="⚔ found the league").click()
            created = created_response.value
            assert created.ok, f"league creation failed: {created.status} {created.text()}"
            world = created.json()
            world_id = world["id"]

            page.locator('span[title="connected"]').wait_for()
            page.locator("canvas").first.wait_for()
            realm_card = page.locator('aside div[style*="cursor: pointer"]').first
            realm_card.wait_for()
            realm_card.click()
            page.get_by_role(
                "button", name="⚽ claim this realm for the league"
            ).click()

            def api_get(path: str):
                request = Request(
                    f"{API_URL}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urlopen(request, timeout=10) as response:
                    return json.loads(response.read())

            deadline = time.monotonic() + 12
            claims = []
            standings = []
            while time.monotonic() < deadline:
                claims = api_get(f"/api/worlds/{world_id}/claims")
                standings = api_get(f"/api/worlds/{world_id}/standings")
                if len(claims) == 1 and len(standings) == 1:
                    break
                page.wait_for_timeout(200)
            assert len(claims) == 1, f"expected one persisted claim, got {claims}"
            claim = claims[0]
            assert claim["user_name"].startswith("Oracle-")
            assert claim["points"] == 0
            assert len(standings) == 1
            assert standings[0]["kingdom_id"] == claim["kingdom_id"]
            assert standings[0]["points"] == 0
            assert standings[0]["rank"] == 1

            # The API must enforce one kingdom per player, even if a second
            # claim is submitted outside the UI.
            payload = json.dumps({
                "kingdom_id": claim["kingdom_id"] + 1,
                "user_token": token,
                "user_name": claim["user_name"],
            }).encode()
            duplicate = Request(
                f"{API_URL}/api/worlds/{world_id}/claims",
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with pytest.raises(HTTPError) as error:
                urlopen(duplicate, timeout=10)
            assert error.value.code == 400
            assert len(api_get(f"/api/worlds/{world_id}/claims")) == 1
        finally:
            browser.close()


def test_world_visibility_owner_and_public_data_boundary(running_game):
    owner_token = _register_owner()
    outsider_token = _register_owner()

    def api_request(method: str, path: str, token: str | None = None, body=None):
        headers = {}
        data = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = Request(
            f"{API_URL}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    status, created = api_request(
        "POST",
        "/api/worlds",
        owner_token,
        {
            "seed": 731,
            "width": 32,
            "height": 32,
            "n_civilized": 1,
            "n_tribal": 0,
            "n_beasts": 0,
            "name": "Privacy E2E",
            "mode": "single",
        },
    )
    assert status == 200, f"world creation failed: {status} {created}"
    world_id = created["id"]

    # Private by default: only the owner may read the full simulation state.
    status, owner_state = api_request("GET", f"/api/worlds/{world_id}", owner_token)
    assert status == 200
    assert "kingdoms" in owner_state
    assert "chronicle" in owner_state

    status, _ = api_request("GET", f"/api/worlds/{world_id}")
    assert status == 404
    status, _ = api_request("GET", f"/api/worlds/{world_id}", outsider_token)
    assert status == 404

    # Publishing exposes only the documented bounded public representation.
    status, visibility = api_request(
        "PUT",
        f"/api/worlds/{world_id}/visibility",
        owner_token,
        {"visibility": "public"},
    )
    assert status == 200
    assert visibility["visibility"] == "public"

    status, public_detail = api_request(
        "GET", f"/api/worlds/{world_id}", outsider_token
    )
    assert status == 200
    assert public_detail["id"] == world_id
    assert "world" in public_detail
    for forbidden in ("kingdoms", "chronicle", "battle_heat", "state_json"):
        assert forbidden not in public_detail, (
            f"public world detail leaked private field: {forbidden}"
        )

    # Withdrawing publication immediately closes third-party access again.
    status, _ = api_request(
        "PUT",
        f"/api/worlds/{world_id}/visibility",
        owner_token,
        {"visibility": "private"},
    )
    assert status == 200
    status, _ = api_request("GET", f"/api/worlds/{world_id}", outsider_token)
    assert status == 404
    status, _ = api_request("GET", f"/api/worlds/{world_id}", owner_token)
    assert status == 200


def test_websocket_privacy_for_private_and_public_worlds(running_game):
    owner_token = _register_owner()
    outsider_token = _register_owner()

    def api_request(method: str, path: str, token: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(f"{API_URL}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    status, world = api_request(
        "POST",
        "/api/worlds",
        owner_token,
        {
            "seed": 947,
            "width": 32,
            "height": 32,
            "n_civilized": 1,
            "n_tribal": 0,
            "n_beasts": 0,
            "name": "WebSocket Privacy E2E",
            "mode": "single",
        },
    )
    assert status == 200, f"world creation failed: {status} {world}"
    world_id = world["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.goto(WEB_URL, wait_until="domcontentloaded")

            owner_message = page.evaluate(
                """async ({url}) => await new Promise((resolve, reject) => {
                    const ws = new WebSocket(url);
                    window.__ownerWorldSocket = ws;
                    const timer = setTimeout(() => reject(new Error('owner socket timed out')), 5000);
                    ws.onmessage = event => {
                        const data = JSON.parse(event.data);
                        if (data.type === 'tick') {
                            clearTimeout(timer);
                            resolve(data);
                        }
                    };
                    ws.onerror = () => {
                        clearTimeout(timer);
                        reject(new Error('owner socket failed'));
                    };
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={owner_token}"},
            )
            assert owner_message["type"] == "tick"

            private_result = page.evaluate(
                """async ({url}) => await new Promise(resolve => {
                    const ws = new WebSocket(url);
                    const timer = setTimeout(() => resolve({timeout: true}), 5000);
                    ws.onclose = event => {
                        clearTimeout(timer);
                        resolve({code: event.code});
                    };
                    ws.onerror = () => {};
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={outsider_token}"},
            )
            assert private_result == {"code": 4404}, private_result

            status, visibility = api_request(
                "PUT",
                f"/api/worlds/{world_id}/visibility",
                owner_token,
                {"visibility": "public"},
            )
            assert status == 200, visibility

            public_result = page.evaluate(
                """async ({url}) => await new Promise(resolve => {
                    const ws = new WebSocket(url);
                    const messages = [];
                    const timer = setTimeout(() => {
                        ws.close();
                        resolve({messages});
                    }, 900);
                    ws.onmessage = event => messages.push(JSON.parse(event.data));
                    ws.onerror = () => {
                        clearTimeout(timer);
                        resolve({error: true, messages});
                    };
                })""",
                {"url": f"ws://127.0.0.1:8420/api/ws/{world_id}?token={outsider_token}"},
            )
            assert "error" not in public_result, public_result
            assert len(public_result["messages"]) == 1, public_result
            public_message = public_result["messages"][0]
            assert public_message["type"] == "world"
            for forbidden in ("kingdoms", "chronicle", "battle_heat", "state_json"):
                assert forbidden not in public_message, (
                    f"public WebSocket leaked private field: {forbidden}"
                )
        finally:
            page.evaluate(
                "() => window.__ownerWorldSocket?.close()"
            )
            browser.close()


def test_first_play_tutorial_is_localized_and_remembers_dismissal(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'es'); "
                + "if (!sessionStorage.getItem('tutorial_e2e_initialized')) { "
                + "localStorage.removeItem('worldsim_tutorial_done'); "
                + "sessionStorage.setItem('tutorial_e2e_initialized', '1'); }"
            )
            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_placeholder("p. ej. El Valle Quebrado").fill("Tutorial E2E")
            page.get_by_label("Tamaño del mapa").select_option("small")
            page.get_by_role("button", name="🌍 generar y observar").click()

            dialog = page.get_by_role("dialog", name="Cómo jugar")
            dialog.wait_for()
            assert "La simulación decide por sí sola" in dialog.inner_text()
            assert "Reclamarlo representa tu participación" in dialog.inner_text()
            page.get_by_role("button", name="Entendido").click()
            assert page.get_by_role("dialog").count() == 0
            assert page.evaluate(
                "() => localStorage.getItem('worldsim_tutorial_done')"
            ) == "1"

            # The preference must survive a reload and reopening the deep-linked world.
            page.reload(wait_until="domcontentloaded")
            page.locator('span[title="connected"]').wait_for()
            assert page.get_by_role("dialog").count() == 0
        finally:
            browser.close()

def test_failed_world_open_has_a_real_retry_action(running_game):
    token = _register_owner()
    payload = json.dumps({
        "seed": 1207,
        "width": 32,
        "height": 32,
        "n_civilized": 1,
        "n_tribal": 0,
        "n_beasts": 0,
        "name": "Retry Open E2E",
        "mode": "single",
    }).encode()
    request = Request(
        f"{API_URL}/api/worlds",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        assert response.status == 200
        world_id = json.loads(response.read())["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en');"
            )
            open_attempts = 0

            def fail_first_open(route):
                nonlocal open_attempts
                if route.request.method == "GET":
                    open_attempts += 1
                    if open_attempts == 1:
                        route.fulfill(
                            status=503,
                            content_type="application/json",
                            body=json.dumps({"detail": "Temporary open failure"}),
                        )
                        return
                route.continue_()

            page.route(f"**/api/worlds/{world_id}", fail_first_open)
            page.goto(f"{WEB_URL}/?world={world_id}", wait_until="domcontentloaded")

            alert = page.get_by_role("alert")
            alert.wait_for()
            assert "Temporary open failure" in alert.inner_text()
            assert page.get_by_role(
                "button", name="try opening again"
            ).is_visible()

            # The retry must repeat the failed world-detail request, not just refresh the gallery.
            page.get_by_role("button", name="try opening again").click()
            page.locator('span[title="connected"]').wait_for()
            assert open_attempts == 2, (
                f"expected exactly one failed request and one retry, got {open_attempts}"
            )
        finally:
            browser.close()



def test_manual_websocket_reconnect_after_automatic_retries_are_exhausted(running_game):
    token = _register_owner()
    payload = json.dumps({
        "seed": 1709,
        "width": 32,
        "height": 32,
        "n_civilized": 1,
        "n_tribal": 0,
        "n_beasts": 0,
        "name": "Manual Reconnect E2E",
        "mode": "single",
    }).encode()
    request = Request(
        f"{API_URL}/api/worlds",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        assert response.status == 200
        world_id = json.loads(response.read())["id"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + """(() => {
                    const NativeWebSocket = window.WebSocket;
                    let attempts = 0;
                    window.__worldSocketAttempts = 0;
                    window.__retryDelays = [];
                    const nativeSetTimeout = window.setTimeout.bind(window);
                    window.setTimeout = (callback, delay, ...args) => {
                        if ([1000, 2000, 4000, 8000, 16000].includes(Number(delay))) {
                            window.__retryDelays.push(Number(delay));
                        }
                        return nativeSetTimeout(callback, delay, ...args);
                    };
                    window.WebSocket = new Proxy(NativeWebSocket, {
                        construct(Target, args) {
                            const socket = new Target(...args);
                            attempts += 1;
                            window.__worldSocketAttempts = attempts;
                            if (attempts <= 6) {
                                // Suppress the app's open handler so the attempt is treated
                                // as a failed handshake and does not reset the retry counter.
                                socket.addEventListener('open', event => {
                                    event.stopImmediatePropagation();
                                    socket.close();
                                }, { once: true });
                            }
                            return socket;
                        },
                    });
                })();"""
            )
            with page.expect_response(
                lambda response: response.url.endswith(f"/api/worlds/{world_id}")
                and response.request.method == "GET"
            ) as snapshot_response:
                page.goto(f"{WEB_URL}/?world={world_id}", wait_until="domcontentloaded")
            snapshot = snapshot_response.value
            assert snapshot.ok, (
                f"world snapshot failed before WebSocket retries: "
                f"{snapshot.status} {snapshot.text()}"
            )
            page.wait_for_function(
                "window.__worldSocketAttempts >= 1", timeout=20_000
            )
            # Let real WebSocket handshakes complete; Playwright's virtual clock can
            # stall the browser's network handshake before the close event fires.
            page.wait_for_function("window.__worldSocketAttempts >= 6", timeout=60_000)
            page.wait_for_function(
                "window.__retryDelays.length === 5", timeout=60_000
            )
            assert page.evaluate("window.__retryDelays") == [1000, 2000, 4000, 8000, 16000]
            reconnect = page.get_by_role("button", name="reconnect", exact=True)
            reconnect.wait_for()
            assert page.evaluate("window.__worldSocketAttempts") == 6, (
                "the client should exhaust the initial connection and five automatic retries"
            )

            reconnect.click()
            page.locator('span[title="connected"]').wait_for()
            assert page.evaluate("window.__worldSocketAttempts") == 7, (
                "manual reconnect should create a fresh seventh WebSocket connection"
            )
        finally:
            browser.close()
