# 0015 — Install the kit on the host's Flask server

- Date: 2026-11-29
- Status: accepted

Dash needs to own its Flask server; the household app already has a caller-authenticated
machine API. `init_app(server, config)` installs the same routes as `create_app(config)`
on their server. `/static` is reserved for the kit; host assets use a different route.
The host retains its own request checks, including on framework callbacks and machine
API calls. The kit's CSRF, page policy and compression are applied to its endpoints.
An app made by `create_app` continues to apply them to any pages added later, as before.
