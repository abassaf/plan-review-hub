# Remote review

How to let a reviewer reach the hub from a phone or another network.

## The rule: never share a bare public URL

The hub token is always required. Never use `--no-token` for a hub that is
shared, and treat any link containing `?token=` as a password: send it
privately, never in a public issue, pull request or channel. A tunnel's own
sign-in is an extra layer, not a replacement for the token.

## Start the hub

For every option below the tunnel runs on the same machine, so the hub only
needs to listen on loopback:

```bash
python3 scripts/hubctl.py start --plans /abs/plans --state /abs/.planning-hub \
  --port 8770 --host 127.0.0.1
python3 scripts/hubctl.py url --state /abs/.planning-hub
```

`url` prints the link with its token. The reviewer's link is the tunnel address
followed by the same `/?token=<token>`. Leave out `--host` if people on your LAN
should also reach the hub directly.

Running `scripts/serve.py` yourself instead? Pass `--token auto` or
`--token-file /abs/path/to/token`, never `--token <secret>`, which shows in `ps`.

What the hub does with the token:

- The first visit stores it in an `HttpOnly; SameSite=Strict` cookie and redirects
  to the same address without it. The cookie is also `Secure` when the tunnel sends
  `X-Forwarded-Proto: https`.
- Every response sends `Referrer-Policy: no-referrer`.
- Only `/healthz` answers without the token, with `{"status":"ok"}` and nothing else.

## 1. Tailscale Serve (preferred: private)

Only devices on your tailnet can connect, so the reviewer's phone needs
Tailscale signed in.

```bash
tailscale serve --bg 8770      # prints https://<machine>.<tailnet>.ts.net
tailscale serve status
```

Follow the prompt if it asks you to enable HTTPS for the tailnet. `--bg` keeps
serving after the terminal closes, and resumes after a reboot or a Tailscale
restart. Use `serve`, not `funnel`: Funnel publishes to the whole internet.

Stop: repeat the command with `off` on the end (`tailscale serve --bg 8770 off`).
`tailscale serve reset` clears **every** Serve entry on the machine.

## 2. zrok v2 public share with a reserved name

For a reviewer who cannot join a private network. The address is public, so the
token is the minimum; add zrok's sign-in as well. Needs an enabled zrok v2
environment. Some installs name the binary `zrok2`.

```bash
zrok create name -n public <name>   # once; the name survives restarts
zrok share public --headless --force-local -n public:<name> http://127.0.0.1:8770
```

Keep `--force-local`: without it, a running zrok agent takes over the share and
the command exits, so stopping the process or job leaves the share public.

Extra sign-in, added to the `share public` command:

- `--basic-auth-file /abs/path/to/users` (zrok v2.0.10 or newer; one
  `username:password` per line, file mode 0600). Prefer this to
  `--basic-auth <username>:<password>`, which shows the password in `ps`.
- `--oauth-provider <provider> --oauth-email-domain '<email-or-domain-glob>'`
  (the provider must be configured on the zrok frontend).

A share started from an agent's shell dies with it. Run it under the same
supervisor as the hub, using absolute paths:

```bash
# macOS
launchctl submit -l share.<name> -o /abs/share.log -e /abs/share.log -- \
  "$(command -v zrok)" share public --headless --force-local \
  -n public:<name> http://127.0.0.1:8770

# Linux with systemd (run `loginctl enable-linger` to survive logout)
systemd-run --user --unit share-<name> -p Restart=on-failure \
  "$(command -v zrok)" share public --headless --force-local \
  -n public:<name> http://127.0.0.1:8770
```

Stop: `launchctl remove share.<name>` or `systemctl --user stop share-<name>`.
To give up the address too: `zrok delete name -n public <name>`.

## 3. Cloudflare Tunnel with Cloudflare Access

For a hostname on a domain you manage in Cloudflare.

1. **Create the Access application first**, so the hostname is never open:
   Zero Trust → Access controls → Applications → Create new application →
   Self-hosted and private → add the public hostname, then an Allow policy that
   names the reviewers.
2. Create the tunnel and its DNS record:

   ```bash
   cloudflared tunnel login
   cloudflared tunnel create <tunnel>
   cloudflared tunnel route dns <tunnel> <hub.example.com>
   ```

3. Configure it (`config.yml`), making `cloudflared` check the Access sign-in:

   ```yaml
   tunnel: <tunnel-id>
   credentials-file: /abs/path/to/<tunnel-id>.json
   ingress:
     - hostname: <hub.example.com>
       service: http://127.0.0.1:8770
       originRequest:
         access:
           required: true
           teamName: <team-name>
           audTag:
             - <application-audience-tag>
     - service: http_status:404
   ```

4. `cloudflared tunnel --config /abs/path/to/config.yml run <tunnel>`, kept alive
   with the supervisor commands from option 2 (or `cloudflared service install`).

Stop: stop that process or job. To remove it for good, delete the DNS record,
run `cloudflared tunnel delete <tunnel>`, then delete the Access application.

## Phone checklist

1. Open the token link once. A cookie keeps that browser signed in for 90 days, or until
   the token changes. The token stays on that device for that long, so don't open the link
   on a shared one.
2. Check that the token has gone from the address bar. If you tapped the link
   inside a web page (webmail, a web chat) and see "401", tap **Continue to the
   hub** on that page.
3. Check that the plans load and that a test note saves.
4. Add the hub to the Home Screen. If it later asks for authorisation, open the
   token link again.

## Rotating the token

Do this if a link has gone somewhere it should not have.

```bash
rm /abs/.planning-hub/token
python3 scripts/hubctl.py restart --state /abs/.planning-hub
python3 scripts/hubctl.py url --state /abs/.planning-hub
```

Old links and cookies stop working; send the new link. (A hub run directly with
`serve.py --token auto` rotates the same way: delete the file and run it again.)

Rotate it too if the token was ever committed. The state folder's `.gitignore`, while it
ends with the hub's lines, keeps a new token out of git, but doesn't untrack one git
already tracks. First run
`git rm --cached --ignore-unmatch -- /abs/.planning-hub/token /abs/.planning-hub/token.for`
and check that `git ls-files -- /abs/.planning-hub/token /abs/.planning-hub/token.for`
prints nothing: git no longer tracks them. That check doesn't cover the new token, which
git leaves out only while the `.gitignore` ends with the hub's lines, so if the hub warns,
add them first. Old commits keep the old token, which stops working once rotated.

`server.log` records requested paths without their query strings, so tokens stay
out of it. A log
written by an older hub may still hold token links, so keep it private
(`hubctl.py logs` hides the tokens).

## Stopping a share

Stop the tunnel first (see its section), then the hub:

```bash
python3 scripts/hubctl.py stop --state /abs/.planning-hub
# add --persist if the hub was started with --persist
```
