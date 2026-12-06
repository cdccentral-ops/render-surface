# render-surface

A control-surface shell. The visitor gets the shell. Chromium on the server opens the real page. The shell shows JPEG frames and sends pointer, wheel, and keyboard events.

Set `TARGET_ORIGIN` to the real site, including its port. The origin must be reachable from the container. When `TARGET_ORIGIN` is empty, the process serves the built-in lab page.

The container user has no home directory. `HOME`, `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME` must be `/tmp`, or Chromium aborts. Non-root Chromium in this container needs `CHROME_NO_SANDBOX=1`. One browser process is shared. A new session replaces the oldest of `MAX_SESSIONS` tabs (default 4). Startup and session lines go to stdout. A failed start includes the Chromium log tail.

`SURFACE_MODE` selects how many tabs that browser spends:

| Mode | Behavior |
|------|----------|
| `session` | Default. Each visit gets a private tab immediately. |
| `shared` | Idle visits reuse one JPEG of that page for `SHARED_FRAME_SECONDS` (default 2). A private tab opens on the first click, wheel, or key. |
| `markup` | No Chromium. The origin HTML is returned with scripts, frames, and catalog links removed. CSS and images pass through. `.json`, `.js`, and `/api/` answer 404. Pages are cached for `MARKUP_SECONDS` (default 5). The visible words stay in the HTML. |

`markup` is the fast mode. Lists that the page fills with a script render without those rows.

## Phone shell

The shell is locked to the visible screen (`100dvh`, `overflow: hidden`). It does not use the browser's own scrollbar. A narrow window, 800 CSS pixels or less, asks Chromium for the mobile layout.

A finger drag moves the current picture immediately and does not call the server. When the finger lifts, that distance is applied once to the scrollable element under the point, or to the page if nothing inner scrolls. The next JPEG replaces the picture, and the temporary slide is removed. A tap still clicks. Desktop wheel events are added together and sent as one scroll.

## Lab

```bash
docker compose up --build
```

Open the host port published in `docker-compose.yml`. With `TARGET_ORIGIN` unset, that page is the built-in lab.
