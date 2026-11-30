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
                    window.WebSocket = new Proxy(NativeWebSocket, {
                        construct(Target, args) {
                            const socket = new Target(...args);
                            attempts += 1;
                            window.__worldSocketAttempts = attempts;
                            if (attempts <= 6) {
                                // Abort during CONNECTING: model a failed handshake, not a
                                // healthy connection that immediately drops after opening.
                                socket.close();
                            }
                            return socket;
                        },
                    });
                })();"""
            )
            page.clock.install()
            page.goto(f"{WEB_URL}/?world={world_id}", wait_until="domcontentloaded")
            # Let the asynchronous world snapshot load and create the first socket
            # before advancing the deterministic retry timers.
            page.wait_for_function("window.__worldSocketAttempts >= 1")

            page.clock.run_for(32_000)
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