# render-surface

Private lab for a control-surface shell. The browser receives the shell. The server draws the frame and handles pointer, keyboard, and file download.

Not published. On this machine, `python server.py` uses the installed Chrome. The shell still receives only the picture and the input layer. The page Chrome draws is `/target.html`. Docker has no Chrome, so that image keeps the drawn frame.

Run it on localhost:

```bash
docker compose up --build
```

Then open `http://127.0.0.1:18086/`.
