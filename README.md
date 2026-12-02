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
| `markup` | No Chromium. The origin HTML is returned with scripts, frames, and catalog links removed. CSS and images pass through. `.json`, `.js`, and `/api/` answer 404. Pages are cached for `MARKUP_SECONDS` (default 5). The visible words are in the HTML. |

`markup` is the fast mode. Lists that the page fills with a script, such as Animation and Co-op, render without those rows.

## Phone shell

The shell is locked to the visible screen (`100dvh`, `overflow: hidden`). It does not use the browser's own scrollbar. A narrow window, 800 CSS pixels or less, asks Chromium for the mobile layout.

A finger drag moves the picture immediately. The same distance is applied to the scrollable element under that point, or to the page if nothing inner scrolls. When the next JPEG arrives, the temporary slide is removed so the new picture lines up. A tap still clicks. Desktop wheel events are unchanged.

Local lab, without the live site:

```bash
docker compose up --build
```

Then open `http://127.0.0.1:18086/`.
