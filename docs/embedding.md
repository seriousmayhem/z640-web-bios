# Embedding z640-web-bios in a parent site

A site that already signs people in (a home server's dashboard, say) can show the BIOS page inside itself instead of asking for a second token. The parent sits in front as a reverse proxy, says who is signed in, and may frame the page. This is "proxy mode".

![The page inside a parent site, dark theme, one change staged](embedded.png)

## Starting it

```sh
sudo python3 -m z640bios serve --listen unix:/run/z640-web-bios/web.sock --behind-proxy --proxy-user delta
```

Or install `systemd/z640-web-bios-proxy.service` and change `delta` in its `ExecStart` to the account your site runs as.

- `--listen unix:PATH` listens on a unix socket. A stale socket from an earlier run is removed first; any other file at that path is left alone and the server refuses to start. The socket is created mode 0600 and handed to `--proxy-user`.
- `--behind-proxy` needs both a unix socket and `--proxy-user`, or the command exits with an error. A TCP port can be reached by any local process, and such a port must never trust a header that says who the caller is.
- `--frame-ancestors none|self` overrides who may frame the page. Behind a proxy the default is `self`, standalone it is `none`.

## What changes behind a proxy

- **No token, no login.** The token file is not created. `POST api/login` and `api/logout` answer 404.
- **Only the parent's account may connect.** Each connection's peer is checked with `SO_PEERCRED`. A connection from any other uid gets 403 and is closed.
- **The parent names the person.** Every request must carry `X-Forwarded-User`, 1 to 128 printable characters, or it gets 401. That name is recorded in the history (`"actor"`, and source `web NAME`) and returned by `api/session` and `api/state`.
- **No host list.** The parent owns its host names, so the `Host` check is skipped.
- **Writes are still guarded.** They need `X-Z640-Bios: 1` and `Content-Type: application/json`. When an `Origin` header is present, its host and port must equal `X-Forwarded-Host` if the proxy sends one, otherwise `Host`.
- **Framing.** Responses carry `Content-Security-Policy: frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, so the parent can show the page in an iframe on its own origin and nobody else can.

## Paths

The proxy strips its own prefix, so the server always sees `/`, `/app.js`, `/api/...`. The page uses only relative URLs (`app.js`, `api/state`), so it must be opened at a URL ending in `/`: `/bios/`, not `/bios`. Redirect the bare prefix to the slash.

## nginx

```nginx
location = /bios { return 301 /bios/; }

location /bios/ {
    # Only after your own sign-in check, e.g. auth_request. $remote_user is
    # whatever your site uses for the signed-in name.
    proxy_pass http://unix:/run/z640-web-bios/web.sock:/;   # the trailing / strips /bios/
    proxy_set_header X-Forwarded-User $remote_user;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header Host $http_host;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
}
```

Set `X-Forwarded-User` yourself on every request (as above) so a browser cannot send its own. nginx must run as `--proxy-user`, or the socket must be handed to the account nginx's workers run as.

## Why this is safe enough

The BIOS server runs as root because writing BIOS settings needs it. The parent site never does: it runs as its own unprivileged account and reaches the server only through a socket that only that account can open, and the server checks the connecting uid as well. Whoever controls the parent's account can change BIOS settings as anyone it names, so treat that account as you would the access token. Nothing on the network can reach the server at all; the proxy unit also denies every IP address and every socket family but `AF_UNIX`.

The server never parses a request body it has not read as a new request: any answer given before the body was read closes the connection, `Transfer-Encoding` is refused, and a `POST` needs `Content-Length`. That matters when the proxy keeps connections open and shares them between people.

## API additions

These hold in both modes.

- `GET api/session` returns `{"authenticated", "embedded", "actor"}`.
- `GET api/state` adds `"embedded"`, `"actor"`, `"pending"` (every successful write since the machine started, newest first, as `{"name", "old", "new", "time", "source"}`; identity values hidden) and, on every setting, `"risky"`: true when some other value it accepts would raise a warning, with `"risk_level"` (`"critical"`, `"caution"` or null) saying how grave the worst one is.
- `POST api/check` adds `"critical"`: the names whose warning is of the critical level (can stop the machine starting, cut remote access, or cannot be undone).
- `POST api/apply` takes `"confirm_risky"` as a list of the setting names whose warnings the person saw. The server works the warnings out again and refuses with 409, writing nothing, unless every risky name is in the list. `true` is no longer accepted.
- History entries may carry `"actor"`.

## Messages between the page and the parent

`window.postMessage`, same origin only; each side ignores a message whose origin is not its own.

- Page to parent: `{source: "z640bios", type: "ready"}` once at start, and `{source: "z640bios", type: "staged", count: N}` whenever the number of staged changes changes.
- Parent to page: `{source: "z640bios-host", type: "config", headers: {name: value}, theme: "light" | "dark"}`. The page adds these headers to every API request from then on (a CSRF token for the parent goes here) and sets `document.documentElement.dataset.theme`.
