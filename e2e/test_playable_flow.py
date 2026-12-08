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
            "node", "node_modules/vite/bin/vite.js",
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


def test_first_time_player_registers_and_creates_world_from_lobby(running_game):
    username = f"newplayer{time.time_ns()}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            sockets: list[str] = []
            page.on(
                "websocket",
                lambda socket: sockets.append(socket.url)
                if "/api/ws/" in socket.url else None,
            )

            page.goto(WEB_URL, wait_until="networkidle")
            create_button = page.get_by_role(
                "button", name="🌍 generate & observe"
            )
            create_button.wait_for()
            create_button.click()

            # Creating while logged out must guide the player through registration.
            page.get_by_placeholder("username").fill(username)
            page.get_by_placeholder("password").fill("pass1234")
            register_button = page.locator("form").get_by_role(
                "button", name="register", exact=True
            )
            register_button.last.click()  # switch the modal from login to register
            with page.expect_response(
                lambda response: response.url.endswith("/api/auth/register")
                and response.request.method == "POST"
            ) as registration_response:
                register_button.last.click()  # submit the registration form
            assert registration_response.value.ok, (
                f"registration failed: {registration_response.value.status} "
                f"{registration_response.value.text()}"
            )

            # Successful auth closes the modal and returns the player to the lobby.
            page.locator("form").wait_for(state="hidden")
            assert page.evaluate(
                "Boolean(localStorage.getItem('worldsim_token'))"
            ), "registration must persist the authenticated session"
            page.get_by_placeholder("e.g. The Shattered Vale").fill(
                "First Time World"
            )
            page.get_by_label("Map size").select_option("small")
            create_button.click()

            connection_status = page.locator('span[role="status"]')
            try:
                connection_status.wait_for()
            except Exception as error:
                raise AssertionError(
                    "world UI did not mount after successful create/open; "
                    f"url={page.url!r}; body={page.locator('body').inner_text()!r}; "
                    f"page_errors={page_errors!r}"
                ) from error
            assert connection_status.inner_text() in {"connected", "conectado"}
            page.locator("canvas").first.wait_for()
            assert len(sockets) == 1
            assert f"/api/ws/" in sockets[0]

            # Registration must persist an authenticated, owner-scoped world.
            with urlopen(
                Request(
                    f"{API_URL}/api/worlds?mine=1",
                    headers={
                        "Authorization": (
                            "Bearer " + page.evaluate(
                                "localStorage.getItem('worldsim_token')"
                            )
                        )
                    },
                ),
                timeout=10,
            ) as response:
                worlds = json.loads(response.read())["worlds"]
            assert any(w["name"] == "First Time World" for w in worlds)
        finally:
            browser.close()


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

            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            page.wait_for_function(
                """() => {
                    const status = document.querySelector('span[role="status"]');
                    return status && ["connected", "conectado"].includes(
                        status.innerText.trim()
                    );
                }""",
                timeout=15_000,
            )
            assert connection_status.inner_text() in {"connected", "conectado"}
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
            page.get_by_role("button", name="All", exact=True).click()

            # Inspect a live realm through the ranking and its detailed tabs.
            realm_card = page.locator('aside div[style*="cursor: pointer"]').first
            realm_card.wait_for()
            realm_card.click()
            page.get_by_text("Population", exact=True).wait_for()
            page.get_by_role("button", name="Sites", exact=True).click()
            page.get_by_text("Settlements", exact=False).wait_for()
            page.get_by_role("button", name="Diplomacy", exact=True).click()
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
            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            assert connection_status.inner_text() in {"connected", "conectado"}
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
            # Keep references to the real app sockets so the test can close
            # the established browser connection deterministically.
            page.add_init_script(
                """(() => {
                    const NativeWebSocket = window.WebSocket;
                    window.__e2eSockets = [];
                    window.WebSocket = class extends NativeWebSocket {
                        constructor(...args) {
                            super(...args);
                            window.__e2eSockets.push(this);
                        }
                    };
                })();"""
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

            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            assert connection_status.inner_text() in {"connected", "conectado"}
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
            assert "En la Liga de Dinastías" in dialog.inner_text()
            assert "Reclamarlo representa tu participación" in dialog.inner_text()
            page.get_by_role("button", name="Entendido").click()
            assert page.get_by_role("dialog").count() == 0
            assert page.evaluate(
                "() => localStorage.getItem('worldsim_tutorial_done')"
            ) == "1"

            # The preference must survive a reload and reopening the deep-linked world.
            page.reload(wait_until="domcontentloaded")
            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            assert connection_status.inner_text() in {"connected", "conectado"}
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
            assert "Unable to open world" in alert.inner_text()
            assert page.get_by_role(
                "button", name="try opening again"
            ).is_visible()

            # The retry must repeat the failed world-detail request, not just refresh the gallery.
            page.get_by_role("button", name="try opening again").click()
            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            assert connection_status.inner_text() in {"connected", "conectado"}
            assert open_attempts == 2, (
                f"expected exactly one failed request and one retry, got {open_attempts}"
            )
        finally:
            browser.close()


def test_my_worlds_prompts_authentication_when_logged_out(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.removeItem('worldsim_token'); "
                "localStorage.setItem('worldsim_lang', 'en');"
            )
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_role("button", name="my worlds").click()
            page.get_by_placeholder("username").wait_for()
            page.get_by_placeholder("password").wait_for()
            page.get_by_role("button", name="register").wait_for()
        finally:
            browser.close()


def test_gallery_error_has_accessible_retry_that_reloads_worlds(running_game):
    requests = {"count": 0}

    def fail_first_gallery_request(route):
        request = route.request
        if request.method == "GET" and request.url.split("?", 1)[0].endswith("/api/worlds"):
            requests["count"] += 1
            if requests["count"] == 1:
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps({"detail": "temporary gallery failure"}),
                )
                return
        route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script("localStorage.setItem('worldsim_lang', 'en');")
            page.route("**/api/worlds*", fail_first_gallery_request)
            page.goto(WEB_URL, wait_until="networkidle")

            with page.expect_response(
                lambda response: response.request.method == "GET"
                and response.url.split("?", 1)[0].endswith("/api/worlds")
                and response.status == 200
            ) as retry_response:
                page.get_by_role("alert").get_by_role("button", name="retry").click()
            assert retry_response.value.ok
            page.get_by_role("alert").wait_for(state="detached")
            assert requests["count"] == 2
        finally:
            browser.close()


def test_player_can_create_and_reopen_zero_kingdom_world_after_api_restart(running_game):
    token = _register_owner()
    world_name = "Empty Kingdom World"
    snapshots: list[dict] = []

    def record_socket(socket):
        if "/api/ws/" not in socket.url:
            return

        def record_frame(frame):
            try:
                payload = json.loads(frame)
            except (TypeError, ValueError):
                return
            if payload.get("type") == "tick":
                snapshots.append(payload)

        socket.on("framereceived", record_frame)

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
            page.on("websocket", record_socket)
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_placeholder("e.g. The Shattered Vale").fill(world_name)
            selects = page.locator("select")
            selects.nth(2).select_option("0")
            selects.nth(3).select_option("0")
            assert page.get_by_text(
                "No kingdoms will be created. Increase either count above to start with kingdoms."
            ).is_visible()

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.split("?", 1)[0].endswith("/api/worlds")
                and response.status == 200
            ) as created_response:
                page.get_by_role(
                    "button", name="🌍 generate & observe"
                ).click()

            created = created_response.value.json()
            payload = created_response.value.request.post_data_json
            assert payload["n_civilized"] == 0
            assert payload["n_tribal"] == 0
            assert payload["n_beasts"] == 2
            assert payload["kingdom_races"] is None
            assert created["state"]["kingdoms"] == []
            assert len(created["state"]["beasts"]) == payload["n_beasts"]

            page.locator('span[role="status"]').filter(
                has_text="connected"
            ).wait_for()
            page.locator("canvas").first.wait_for()
            page.wait_for_function(
                "() => document.querySelector('span[role=\\"status\\"]')?.innerText.trim() === 'connected'"
            )
            assert snapshots, "the initial world snapshot must arrive over WebSocket"
            assert snapshots[-1]["kingdoms"] == []
            assert len(snapshots[-1]["beasts"]) == payload["n_beasts"]

            # Leave the world, restart the API against the same SQLite file,
            # then reopen the owner's saved world from the gallery.
            page.get_by_role("button", name="‹ worlds").click()
            page.get_by_role("button", name=world_name).wait_for()
            old_api = running_game["api"]
            _stop_process(old_api)
            new_api = _start_api(running_game["env"])
            running_game["api"] = new_api
            _wait_for_http(f"{API_URL}/api/meta", new_api)

            snapshots.clear()
            page.get_by_role("button", name=world_name).click()
            page.locator('span[role="status"]').filter(
                has_text="connected"
            ).wait_for()
            page.locator("canvas").first.wait_for()
            page.wait_for_function(
                "() => document.querySelector('span[role=\\"status\\"]')?.innerText.trim() === 'connected'"
            )
            page.wait_for_function(
                "() => window.__zeroKingdomSnapshotReady === true",
                timeout=1_000,
            ) if False else None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not snapshots:
                page.wait_for_timeout(100)
            assert snapshots, "reopened world must send a fresh WebSocket snapshot"
            recovered = snapshots[0]
            assert recovered["kingdoms"] == []
            assert len(recovered["beasts"]) == payload["n_beasts"]
        finally:
            browser.close()



def test_create_world_prompts_for_login_and_preserves_configuration(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.goto(WEB_URL, wait_until="networkidle")

            name_input = page.get_by_placeholder("e.g. The Shattered Vale")
            name_input.fill("Login Gate E2E")
            page.get_by_label("Map size").select_option("small")
            create_button = page.get_by_role(
                "button", name="🌍 generate & observe"
            )
            create_button.click()

            # Creation requires an account; the lobby should open auth instead
            # of issuing a doomed POST and displaying a raw 401 error.
            page.get_by_placeholder("username").wait_for()
            assert name_input.input_value() == "Login Gate E2E"
            assert page.get_by_role("alert").count() == 0

            page.get_by_role("button", name="register").first.click()
            page.get_by_placeholder("username").fill(f"e2e{time.time_ns()}")
            page.get_by_placeholder("password").fill("pass1234")
            page.get_by_role("button", name="register").last.click()

            page.get_by_placeholder("username").wait_for(state="hidden")
            assert name_input.input_value() == "Login Gate E2E"
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.split("?", 1)[0].endswith("/api/worlds")
                and response.status == 200
            ) as created_response:
                create_button.click()

            created = created_response.value.json()
            assert created["id"] > 0
            connection_status = page.locator('span[role="status"]')
            connection_status.wait_for()
            assert connection_status.inner_text() in {"connected", "conectado"}
        finally:
            browser.close()



def test_expired_session_on_my_worlds_returns_to_authentication(running_game):
    token = _register_owner()

    def expire_my_worlds(route):
        if route.request.method == "GET" and "mine=1" in route.request.url:
            route.fulfill(
                status=401,
                content_type="application/json",
                body=json.dumps({"detail": "not logged in"}),
            )
            return
        route.continue_()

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
            page.route("**/api/worlds*", expire_my_worlds)
            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_role("button", name="my worlds").click()
            page.get_by_placeholder("username").wait_for()
            page.get_by_placeholder("password").wait_for()
            assert page.evaluate("localStorage.getItem('worldsim_token')") is None
        finally:
            browser.close()


def test_expired_session_during_creation_preserves_world_configuration(running_game):
    token = _register_owner()

    def expire_creation(route):
        if route.request.method == "POST":
            route.fulfill(
                status=401,
                content_type="application/json",
                body=json.dumps({"detail": "not logged in"}),
            )
            return
        route.continue_()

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
            page.route("**/api/worlds", expire_creation)
            page.goto(WEB_URL, wait_until="networkidle")
            name_input = page.get_by_placeholder("e.g. The Shattered Vale")
            name_input.fill("Expired Session E2E")
            page.get_by_label("Map size").select_option("small")
            page.get_by_role("button", name="🌍 generate & observe").click()

            page.get_by_placeholder("username").wait_for()
            assert name_input.input_value() == "Expired Session E2E"
            assert page.get_by_role("alert").count() == 0
            assert page.evaluate("localStorage.getItem('worldsim_token')") is None
        finally:
            browser.close()


def test_world_creation_error_can_be_retried_without_rebuilding_form(running_game):
    token = _register_owner()
    requests = {"count": 0}

    def fail_first_creation(route):
        if route.request.method == "POST":
            requests["count"] += 1
            if requests["count"] == 1:
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps({"detail": "Temporary creation failure"}),
                )
                return
        route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.route("**/api/worlds", fail_first_creation)
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_role("button", name="my worlds").click()
            name_input = page.get_by_placeholder("e.g. The Shattered Vale")
            name_input.fill("Creation Retry E2E")
            page.get_by_label("Map size").select_option("small")

            create_button = page.get_by_role(
                "button", name="🌍 generate & observe"
            )
            create_button.click()

            alert = page.get_by_role("alert")
            alert.wait_for()
            assert "Unable to create world" in alert.inner_text()
            assert create_button.is_enabled()
            assert name_input.input_value() == "Creation Retry E2E"
            assert requests["count"] == 1

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.split("?", 1)[0].endswith("/api/worlds")
                and response.status == 200
            ) as retry_response:
                with page.expect_response(
                    lambda response: response.request.method == "GET"
                    and response.url.endswith(
                        f"/api/worlds/{retry_response.value.json()['id']}"
                    )
                ) as open_response:
                    create_button.click()

            created = retry_response.value.json()
            opened = open_response.value
            assert opened.status == 200, (
                f"created world must open successfully: HTTP {opened.status} "
                f"{opened.text()}"
            )
            assert created["id"] > 0
            owned_response = page.request.get(
                f"{API_URL}/api/worlds?mine=1",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert owned_response.ok, owned_response.text()
            owned_worlds = owned_response.json()["worlds"]
            assert any(
                world["id"] == created["id"]
                and world["name"] == "Creation Retry E2E"
                for world in owned_worlds
            ), "successful retry must persist the configured world name"

            connection_status = page.locator('span[role="status"]')
            try:
                connection_status.wait_for()
            except Exception as error:
                raise AssertionError(
                    "world UI did not mount after successful create/open; "
                    f"url={page.url!r}; body={page.locator('body').inner_text()!r}; "
                    f"page_errors={page_errors!r}"
                ) from error
            assert connection_status.inner_text() in {"connected", "conectado"}
            page.locator("canvas").first.wait_for()
            page.get_by_role("button", name="▶ run").wait_for()
            assert requests["count"] == 2
            assert page.get_by_role("alert").count() == 0
        finally:
            browser.close()

def test_websocket_recovers_after_server_restart_and_manual_retry(running_game):
    token = _register_owner()
    payload = json.dumps({
        "seed": 1843,
        "width": 32,
        "height": 32,
        "n_civilized": 1,
        "n_tribal": 0,
        "n_beasts": 0,
        "name": "WebSocket Recovery E2E",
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
            websocket_routes = []
            interrupt_automatic_retries = True

            def route_websocket(websocket_route):
                websocket_routes.append(websocket_route)
                if len(websocket_routes) == 1 or not interrupt_automatic_retries:
                    websocket_route.connect_to_server()
                else:
                    # Fail each automatic retry at the browser boundary. This
                    # keeps the retry counter deterministic instead of allowing
                    # Vite to establish a fresh upstream connection.
                    websocket_route.close(
                        code=1011,
                        reason="E2E automatic retry interruption",
                    )

            page.route_web_socket("**/api/ws/**", route_websocket)
            page.add_init_script(
                "localStorage.setItem('worldsim_token', "
                + json.dumps(token)
                + "); localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.goto(
                f"{WEB_URL}/?world={world_id}",
                wait_until="domcontentloaded",
            )
            status = page.get_by_role("status")
            status.filter(has_text="connected").wait_for()

            # Close the established socket. The initial connection plus five
            # failed automatic retries must be observed before manual recovery.
            assert websocket_routes
            websocket_routes[0].close(
                code=1011,
                reason="E2E initial server interruption",
            )
            page.get_by_role(
                "button", name="reconnect"
            ).wait_for(timeout=45_000)
            assert "connection lost" in status.inner_text()
            assert len(websocket_routes) == 6, (
                "the client must make one initial connection and exhaust five "
                "automatic retries; "
                f"observed {len(websocket_routes)} WebSocket routes"
            )

            # Stop and restart the same API/SQLite database, then remove the
            # fault injection before exercising the real manual reconnect.
            api_process = running_game["api"]
            api_process.kill()
            api_process.wait(timeout=5)
            restarted_api = _start_api(running_game["env"])
            running_game["api"] = restarted_api
            _wait_for_http(f"{API_URL}/api/meta", restarted_api)
            # Keep the route registered but allow the manual connection through.
            interrupt_automatic_retries = False
            page.get_by_role("button", name="reconnect").click()
            status.filter(has_text="connected").wait_for(timeout=20_000)
            assert page.get_by_role("button", name="reconnect").count() == 0
        finally:
            browser.close()


def test_manual_race_picker_only_uses_enabled_races(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script("localStorage.setItem('worldsim_lang', 'en');")
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_role("button", name="✋ Manual").click()
            race_select = page.locator(
                'div[style*="min-width: 110px"] select'
            ).first
            race_select.wait_for()
            race_name = race_select.locator("option").nth(1).get_attribute("value")
            assert race_name, "manual race picker must offer at least one race"
            race_select.select_option(race_name)
            assert race_select.input_value() == race_name

            # Disabling a race after assigning it must clear the assignment,
            # and the disabled race must no longer be selectable.
            race_chip = page.locator('button[title*="strength"]').filter(
                has_text=race_name
            ).first
            race_chip.click()

            assert race_select.input_value() == ""
            remaining_options = race_select.locator("option").evaluate_all(
                "(options) => options.map(option => option.value)"
            )
            assert race_name not in remaining_options
        finally:
            browser.close()


def test_gallery_load_more_error_retries_current_page_without_resetting(running_game):
    requests = {"first_page": 0, "next_page": 0}

    def gallery_pages(route):
        request = route.request
        if request.method == "GET" and request.url.split("?", 1)[0].endswith("/api/worlds"):
            from urllib.parse import parse_qs, urlparse
            cursor = parse_qs(urlparse(request.url).query).get("cursor", [None])[0]
            if cursor is None:
                requests["first_page"] += 1
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "worlds": [
                            {"id": i + 1, "name": f"Gallery {i + 1}", "seed": i,
                             "months_simulated": 0, "mode": "single"}
                            for i in range(20)
                        ],
                        "next_cursor": "page-two",
                    }),
                )
                return
            requests["next_page"] += 1
            if requests["next_page"] == 1:
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps({"detail": "temporary page failure"}),
                )
                return
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "worlds": [
                        {"id": 21, "name": "Gallery 21", "seed": 21,
                         "months_simulated": 0, "mode": "single"}
                    ],
                    "next_cursor": None,
                }),
            )
            return
        route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page()
            page.set_default_timeout(20_000)
            page.add_init_script("localStorage.setItem('worldsim_lang', 'en');")
            page.route("**/api/worlds*", gallery_pages)
            page.goto(WEB_URL, wait_until="networkidle")

            page.get_by_role("button", name="Gallery 1 · Year 0", exact=True).wait_for()
            page.get_by_role("button", name="load more").click()
            alert = page.get_by_role("alert")
            alert.wait_for()
            assert "error loading worlds" in alert.inner_text()
            assert page.get_by_role("button", name="Gallery 1 · Year 0", exact=True).is_visible()
            assert requests == {"first_page": 1, "next_page": 1}

            with page.expect_response(
                lambda response: response.request.method == "GET"
                and "cursor=page-two" in response.url
                and response.status == 200
            ):
                alert.get_by_role("button", name="retry").click()
            page.get_by_role("button", name="Gallery 21 · Year 0", exact=True).wait_for()
            assert requests == {"first_page": 1, "next_page": 2}
        finally:
            browser.close()


def test_world_map_accepts_touch_pointer_on_mobile(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
            )
            page: Page = context.new_page()
            page.set_default_timeout(20_000)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.add_init_script(
                "localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1'); "
                + f"localStorage.setItem('worldsim_token', {json.dumps(token)});"
            )
            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_placeholder("e.g. The Shattered Vale").fill("Touch Map World")
            page.get_by_label("Map size").select_option("small")
            page.get_by_role("button", name="🌍 generate & observe").click()
            status = page.locator('span[role="status"]')
            page.wait_for_function(
                """() => ["connected", "conectado"].includes(
                    document.querySelector('span[role="status"]')?.textContent?.trim()
                )""",
                timeout=20_000,
            )
            assert status.inner_text() in {"connected", "conectado"}
            canvas = page.locator("canvas").first
            canvas.wait_for()
            assert canvas.evaluate("(el) => getComputedStyle(el).touchAction") == "pan-y"

            # Tap the map using a real touchscreen input source.
            rect = canvas.bounding_box()
            assert rect is not None
            page.touchscreen.tap(rect["x"] + rect["width"] / 2,
                                 rect["y"] + rect["height"] / 2)

            # Unlocking the map switches touch-action to none so touch drags
            # are consumed by the map rather than the browser page.
            toggle = canvas.locator("xpath=..").locator("button").first
            toggle.click()
            assert canvas.evaluate("(el) => getComputedStyle(el).touchAction") == "none"
            page.touchscreen.tap(rect["x"] + rect["width"] / 2,
                                 rect["y"] + rect["height"] / 2)

            # Exercise an actual touch drag and verify pointer capture keeps
            # the gesture attached to the canvas through pointer-up.
            canvas.evaluate("""el => {
                window.__evoworldTouchEvents = [];
                for (const name of ['pointerdown', 'gotpointercapture',
                                    'pointermove', 'pointerup', 'lostpointercapture']) {
                    el.addEventListener(name, event => {
                        if (event.pointerType === 'touch') {
                            window.__evoworldTouchEvents.push(name);
                        }
                    });
                }
            }""")
            cdp = context.new_cdp_session(page)
            x = rect["x"] + rect["width"] / 2
            y = rect["y"] + rect["height"] / 2
            cdp.send("Input.dispatchTouchEvent", {
                "type": "touchStart",
                "touchPoints": [{"x": x, "y": y, "id": 1, "radiusX": 4,
                                 "radiusY": 4, "force": 1}],
            })
            cdp.send("Input.dispatchTouchEvent", {
                "type": "touchMove",
                "touchPoints": [{"x": x + 35, "y": y + 25, "id": 1,
                                 "radiusX": 4, "radiusY": 4, "force": 1}],
            })
            cdp.send("Input.dispatchTouchEvent", {
                "type": "touchEnd", "touchPoints": [],
            })
            observed = canvas.evaluate("""el => {
                return ['pointerdown', 'gotpointercapture', 'pointermove',
                        'pointerup', 'lostpointercapture'].filter(name =>
                    window.__evoworldTouchEvents?.includes(name));
            }""")
            assert {"pointerdown", "gotpointercapture", "pointermove", "pointerup",
                    "lostpointercapture"}.issubset(set(observed)), (
                f"touch drag did not complete pointer capture lifecycle: {observed}"
            )
            assert not page_errors, f"touch interaction raised browser errors: {page_errors}"
        finally:
            browser.close()

def test_lobby_and_world_configuration_are_usable_on_mobile(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page(
                viewport={"width": 390, "height": 844}
            )
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1');"
            )
            page.goto(WEB_URL, wait_until="networkidle")

            assert page.get_by_role("heading", name="worldsim").is_visible()
            name_input = page.get_by_placeholder("e.g. The Shattered Vale")
            name_input.fill("Mobile World")
            size_input = page.get_by_label("Map size")
            size_input.select_option("small")
            assert name_input.input_value() == "Mobile World"
            assert size_input.input_value() == "small"

            dimensions = page.evaluate(
                """() => ({
                    viewport: document.documentElement.clientWidth,
                    document: document.documentElement.scrollWidth,
                    body: document.body.scrollWidth,
                })"""
            )
            assert dimensions["document"] <= dimensions["viewport"], (
                "mobile lobby must not introduce horizontal page overflow: "
                f"{dimensions}"
            )
            assert dimensions["body"] <= dimensions["viewport"], (
                "mobile lobby body must fit the viewport: "
                f"{dimensions}"
            )
            interactive_bounds = page.evaluate(
                """() => Array.from(document.querySelectorAll('button, input, select, textarea'))
                    .filter(el => el.getClientRects().length > 0)
                    .map(el => {
                        const rect = el.getBoundingClientRect();
                        return {
                            element: el.tagName.toLowerCase(),
                            label: (el.innerText || el.getAttribute('aria-label') || el.placeholder || '').trim(),
                            left: Math.round(rect.left),
                            right: Math.round(rect.right),
                        };
                    })
                    .filter(item => item.left < 0 || item.right > document.documentElement.clientWidth)"""
            )
            assert not interactive_bounds, (
                "mobile lobby must keep interactive controls within the viewport: "
                f"{interactive_bounds}"
            )

            page.get_by_role(
                "button", name="🌍 generate & observe"
            ).click()
            page.get_by_placeholder("username").wait_for()
            assert page.get_by_placeholder("password").is_visible()
        finally:
            browser.close()

def test_open_world_layout_is_usable_on_mobile(running_game):
    token = _register_owner()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page: Page = browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(20_000)
            page.add_init_script(
                "localStorage.setItem('worldsim_lang', 'en'); "
                + "localStorage.setItem('worldsim_tutorial_done', '1'); "
                + f"localStorage.setItem('worldsim_token', {json.dumps(token)});"
            )
            page.goto(WEB_URL, wait_until="networkidle")
            page.get_by_placeholder("e.g. The Shattered Vale").fill("Mobile Play World")
            page.get_by_label("Map size").select_option("small")
            page.get_by_role("button", name="🌍 generate & observe").click()

            status = page.locator('span[role="status"]')
            status.wait_for()
            assert status.inner_text() in {"connected", "conectado"}
            canvas = page.locator("canvas").first
            canvas.wait_for()
            layout = page.get_by_test_id("world-layout")
            main = page.get_by_test_id("world-main")
            sidebar = page.get_by_test_id("world-sidebar")
            geometry = page.evaluate(
                """() => {
                    const rect = selector => {
                        const r = document.querySelector(selector).getBoundingClientRect();
                        return {left: r.left, right: r.right, top: r.top, bottom: r.bottom,
                                width: r.width, height: r.height};
                    };
                    return {
                        viewport: document.documentElement.clientWidth,
                        document: document.documentElement.scrollWidth,
                        direction: getComputedStyle(document.querySelector('[data-testid="world-layout"]')).flexDirection,
                        main: rect('[data-testid="world-main"]'),
                        sidebar: rect('[data-testid="world-sidebar"]'),
                        canvas: rect('canvas'),
                    };
                }"""
            )
            assert geometry["document"] <= geometry["viewport"], (
                f"mobile world view must not overflow horizontally: {geometry}"
            )
            assert geometry["direction"] == "column", geometry
            assert geometry["canvas"]["width"] >= 300, (
                f"mobile map must retain usable width: {geometry}"
            )
            assert geometry["sidebar"]["width"] <= geometry["viewport"], geometry
            assert geometry["sidebar"]["top"] >= geometry["main"]["bottom"] - 1, (
                f"mobile sidebar must stack below the map and chronicle: {geometry}"
            )
            assert sidebar.locator("aside").is_visible()
        finally:
            browser.close()

def test_kingdom_history_event_renderer_switches_between_english_and_spanish(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            rendered = page.evaluate("""async () => {
                const { renderEvent } = await import('/src/i18n.js');
                const event = {
                    msg_key: 'kingdom_founded',
                    params: {
                        kingdom: 'Aster',
                        race: 'Human',
                        government: 'Monarchy',
                        site: 'Dawnkeep',
                    },
                    text: 'Aster (Human, Monarchy) founded its capital Dawnkeep.',
                };
                return {
                    en: renderEvent('en', event),
                    es: renderEvent('es', event),
                };
            }""")

            assert rendered["en"] == (
                "Aster (Human, Monarchy) founded its capital Dawnkeep."
            )
            assert rendered["es"] == (
                "Aster (Humano, Monarchy) fundó su capital Dawnkeep."
            )
            assert rendered["en"] != rendered["es"]
        finally:
            browser.close()


def test_kingdom_panel_culture_and_diplomacy_labels_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { vocab } = await import('/src/i18n.js');
                return {
                    es: ['martial', 'mercantile', 'pious', 'curious', 'ALLIANCE', 'PEACE', 'TENSION', 'WAR']
                        .map(value => vocab('es', value)),
                    en: ['martial', 'mercantile', 'pious', 'curious', 'ALLIANCE', 'PEACE', 'TENSION', 'WAR']
                        .map(value => vocab('en', value)),
                };
            }""")
            assert labels["es"] == [
                "Marcial", "Mercantil", "Piadosa", "Curiosa",
                "Alianza", "Paz", "Tensión", "Guerra",
            ]
            assert labels["en"] == [
                "martial", "mercantile", "pious", "curious",
                "ALLIANCE", "PEACE", "TENSION", "WAR",
            ]
        finally:
            browser.close()


def test_trade_route_year_abbreviations_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { formatYearsShort } = await import('/src/components/StatsPanel.jsx');
                return {
                    en: formatYearsShort('en', 24),
                    es: formatYearsShort('es', 24),
                };
            }""")
            assert labels == {"en": "2yr", "es": "2años"}
        finally:
            browser.close()


def test_sidebar_control_and_ranking_labels_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { t } = await import('/src/i18n.js');
                return {
                    en: [t('en', 'run'), t('en', 'pause'), t('en', 'rankingTitle'), t('en', 'kingdoms'), t('en', 'battlesShort')],
                    es: [t('es', 'run'), t('es', 'pause'), t('es', 'rankingTitle'), t('es', 'kingdoms'), t('es', 'battlesShort')],
                };
            }""")
            assert labels["en"] == ["▶ run", "⏸ pause", "Ranking", "Kingdoms", "battles"]
            assert labels["es"] == ["▶ correr", "⏸ pausa", "Clasificación", "Reinos", "batallas"]
        finally:
            browser.close()


def test_sidebar_world_records_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            records = page.evaluate("""async () => {
                const { computeRecords } = await import('/src/components/Sidebar.jsx');
                const tick = {
                    month: 120,
                    kingdoms: [{
                        name: 'Aster', founded_month: 0,
                        sites: [{name: 'Dawnkeep', population: 1200}],
                        leader: {title: 'Queen', name: 'Ada', reign_years: 8},
                    }],
                    battle_heat: {cells: [{x: 2, y: 3, v: 40}]},
                    wars_recent: [{name: 'Northern War', battles: 5}],
                    wars_ongoing: [],
                };
                const en = computeRecords(tick, 'en').map(record => record.label);
                const es = computeRecords(tick, 'es').map(record => record.label);
                return {en, es};
            }""")
            assert records["en"] == [
                "Largest city", "Bloodiest battle", "War",
                "Longest reign", "Largest empire", "Oldest realm",
            ]
            assert records["es"] == [
                "Ciudad más grande", "Batalla más sangrienta", "Guerra",
                "Reinado más largo", "Imperio más extenso", "Reino más antiguo",
            ]
        finally:
            browser.close()

def test_map_layer_controls_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { t } = await import('/src/i18n.js');
                const keys = [
                    'mapLayerBiome', 'mapLayerRealms',
                    'mapLayerPolitical', 'mapLayerBattles', 'fitView',
                ];
                return {
                    en: keys.map(key => t('en', key)),
                    es: keys.map(key => t('es', key)),
                };
            }""")
            assert labels["en"] == [
                "Biome", "Realms", "Political", "Battles", "F = re-fit",
            ]
            assert labels["es"] == [
                "Biomas", "Reinos", "Política", "Batallas", "F = encuadrar",
            ]
        finally:
            browser.close()

def test_race_form_tooltips_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { raceFormLabel } = await import('/src/components/StartScreen.jsx');
                const forms = ['civilized', 'tribal', 'site'];
                return {
                    en: forms.map(form => raceFormLabel('en', form)),
                    es: forms.map(form => raceFormLabel('es', form)),
                };
            }""")
            assert labels["en"] == ["CIVILIZED", "TRIBAL", "site"]
            assert labels["es"] == ["CIVILIZADO", "TRIBAL", "sitio"]
        finally:
            browser.close()

def test_map_era_labels_use_localized_vocabulary(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { vocab } = await import('/src/i18n.js');
                const eras = [
                    'Stone Age', 'Bronze Age', 'Iron Age', 'Classical Era',
                    'Medieval Era', 'Renaissance', 'Enlightenment',
                ];
                return {
                    en: eras.map(era => vocab('en', era)),
                    es: eras.map(era => vocab('es', era)),
                };
            }""")
            assert labels["en"] == [
                "Stone Age", "Bronze Age", "Iron Age", "Classical Era",
                "Medieval Era", "Renaissance", "Enlightenment",
            ]
            assert labels["es"] == [
                "Edad de Piedra", "Edad de Bronce", "Edad de Hierro",
                "Era Clásica", "Era Medieval", "Renacimiento", "Ilustración",
            ]
        finally:
            browser.close()

def test_map_biome_labels_use_localized_vocabulary(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { vocab } = await import('/src/i18n.js');
                const biomes = [
                    'OCEAN', 'SWAMP', 'MARSH', 'GRASSLAND', 'DESERT',
                    'CONIFER FOREST', 'BROADLEAF FOREST', 'WASTELAND',
                    'BADLANDS', 'MOUNTAIN', 'PEAK', 'ICE', 'SMALL HILLS',
                    'SHRUBLAND', 'HILL',
                ];
                return {
                    en: biomes.map(biome => vocab('en', biome)),
                    es: biomes.map(biome => vocab('es', biome)),
                };
            }""")
            assert labels["en"] == [
                "OCEAN", "SWAMP", "MARSH", "GRASSLAND", "DESERT",
                "CONIFER FOREST", "BROADLEAF FOREST", "WASTELAND",
                "BADLANDS", "MOUNTAIN", "PEAK", "ICE", "SMALL HILLS",
                "SHRUBLAND", "HILL",
            ]
            assert labels["es"] == [
                "Océano", "Pantano", "Marisma", "Pradera", "Desierto",
                "Bosque de coníferas", "Bosque de frondosas", "Yermo",
                "Tierras baldías", "Montaña", "Cumbre", "Hielo",
                "Colinas pequeñas", "Matorral", "Colina",
            ]
        finally:
            browser.close()

def test_error_boundary_actions_are_localized(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            labels = page.evaluate("""async () => {
                const { t } = await import('/src/i18n.js');
                await import('/src/components/ErrorBoundary.jsx');
                const keys = [
                    'errorBoundaryTitle', 'errorBoundaryRetry', 'errorBoundaryReload',
                ];
                return {
                    en: keys.map(key => t('en', key)),
                    es: keys.map(key => t('es', key)),
                };
            }""")
            assert labels["en"] == [
                "Something went wrong", "Try again", "Reload page",
            ]
            assert labels["es"] == [
                "Algo salió mal", "Reintentar", "Recargar página",
            ]
        finally:
            browser.close()


def test_sidebar_distinguishes_no_active_kingdoms_from_empty_filter(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            states = page.evaluate("""async () => {
                const { rankingEmptyMessageKey } = await import('/src/components/Sidebar.jsx');
                const { t } = await import('/src/i18n.js');
                const emptyWorld = { kingdoms: [] };
                const extinctWorld = { kingdoms: [{ sites: [] }] };
                const filteredWorld = { kingdoms: [{ sites: [{ name: 'Dawnkeep' }] }] };
                return {
                    empty: rankingEmptyMessageKey(emptyWorld),
                    extinct: rankingEmptyMessageKey(extinctWorld),
                    filtered: rankingEmptyMessageKey(filteredWorld),
                    en: t('en', 'noActiveKingdoms'),
                    es: t('es', 'noActiveKingdoms'),
                };
            }""")
            assert states == {
                "empty": "noActiveKingdoms",
                "extinct": "noActiveKingdoms",
                "filtered": "noKingdomsFilter",
                "en": "No active kingdoms in this world",
                "es": "No hay reinos activos en este mundo",
            }
        finally:
            browser.close()


def test_gallery_empty_state_distinguishes_search_and_mode_filters(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            states = page.evaluate("""async () => {
                const { galleryEmptyMessageKey } = await import('/src/components/StartScreen.jsx');
                const { t } = await import('/src/i18n.js');
                return {
                    mine: galleryEmptyMessageKey({ galleryMode: 'mine' }),
                    public: galleryEmptyMessageKey({ galleryMode: 'public' }),
                    search: galleryEmptyMessageKey({ galleryMode: 'mine', gallerySearch: 'Atlantis' }),
                    mode: galleryEmptyMessageKey({ galleryMode: 'public', galleryModeFilter: 'league' }),
                    combined: galleryEmptyMessageKey({ galleryMode: 'mine', gallerySearch: 'Atlantis', galleryModeFilter: 'single' }),
                    en: t('en', 'noWorldsMatchSearch'),
                    es: t('es', 'noWorldsMatchSearch'),
                };
            }""")
            assert states == {
                "mine": "noSavedWorlds",
                "public": "noPublicWorlds",
                "search": "noWorldsMatchSearch",
                "mode": "noWorldsMatchSearch",
                "combined": "noWorldsMatchSearch",
                "en": "No worlds match your search or filters",
                "es": "Ningún mundo coincide con la búsqueda o los filtros",
            }
        finally:
            browser.close()


def test_race_selection_keeps_required_civilized_and_tribal_forms(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            result = page.evaluate("""async () => {
                const { canDisableRaceSelection } = await import('/src/components/StartScreen.jsx');
                const races = [
                    {name: 'Human', form: 'civilized'},
                    {name: 'Elf', form: 'civilized'},
                    {name: 'Orc', form: 'tribal'},
                    {name: 'Goblin', form: 'tribal'},
                    {name: 'Giant', form: 'site'},
                ];
                return {
                    lastCivilized: canDisableRaceSelection(['Human', 'Orc', 'Goblin', 'Giant'], races, 'Human'),
                    oneOfTwoCivilized: canDisableRaceSelection(['Human', 'Elf', 'Orc', 'Goblin'], races, 'Human'),
                    lastTribal: canDisableRaceSelection(['Human', 'Elf', 'Orc', 'Giant'], races, 'Orc'),
                    siteRace: canDisableRaceSelection(['Human', 'Elf', 'Orc', 'Goblin', 'Giant'], races, 'Giant'),
                    allEnabledLastCivilized: canDisableRaceSelection(null, races, 'Human'),
                };
            }""")
            assert result == {
                "lastCivilized": False,
                "oneOfTwoCivilized": True,
                "lastTribal": False,
                "siteRace": True,
                "allEnabledLastCivilized": True,
            }
        finally:
            browser.close()


def test_manual_kingdom_races_match_slot_form_and_random_fallback(running_game):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(WEB_URL, wait_until="networkidle")
            result = page.evaluate("""async () => {
                const { kingdomRaceOptions, resolveKingdomRaceAssignments } = await import('/src/components/StartScreen.jsx');
                const enabled = [
                    {name: 'Human', form: 'civilized'},
                    {name: 'Elf', form: 'civilized'},
                    {name: 'Orc', form: 'tribal'},
                    {name: 'Goblin', form: 'tribal'},
                    {name: 'Giant', form: 'site'},
                ];
                return {
                    civilized: kingdomRaceOptions(enabled, 'civilized').map(r => r.name),
                    tribal: kingdomRaceOptions(enabled, 'tribal').map(r => r.name),
                    assignments: resolveKingdomRaceAssignments(['Elf', '', 'Goblin', ''], 2, enabled),
                    afterCountChange: resolveKingdomRaceAssignments(['Orc', 'Human'], 1, enabled),
                };
            }""")
            assert result == {
                "civilized": ["Human", "Elf"],
                "tribal": ["Orc", "Goblin"],
                "assignments": ["Elf", "Human", "Goblin", "Orc"],
                "afterCountChange": ["Human", "Orc"],
            }
        finally:
            browser.close()
