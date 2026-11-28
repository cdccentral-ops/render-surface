# render-surface

Private control-surface shell. The visitor gets the shell. Chromium on the server opens the real page. The shell shows JPEG frames and sends pointer, wheel, and keyboard events.

godunder.com uses this repo. The wiring and the operator note are in the `general` repo: `applications/public-sites` and `.grok/notes/render-surface.md`. This repo stays private.

`TARGET_ORIGIN` is the real site, including the port. For the live stack that is `http://godunder-origin:8080`. Without it, the process serves the local lab page.

The container user has no home directory. `HOME`, `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME` must be `/tmp`, or Chromium aborts. Non-root Chromium in this container needs `CHROME_NO_SANDBOX=1`. One browser process is shared. A new session replaces the oldest of `MAX_SESSIONS` tabs. Startup and session lines go to stdout. A failed start includes the Chromium log tail.

`SURFACE_MODE` selects how many tabs that browser spends:

| Mode | Behavior |
|------|----------|
| `session` | Default. Each visit gets a private tab immediately. This is what godunder.com runs. |
| `shared` | Idle visits reuse one JPEG of that page for `SHARED_FRAME_SECONDS` (default 2). A private tab opens on the first click, wheel, or key. |

Plain HTML, with no Chromium, is the origin site itself. This process is only the picture layer.

Local lab, without the live site:

```bash
docker compose up --build
```

Then open `http://127.0.0.1:18086/`.
