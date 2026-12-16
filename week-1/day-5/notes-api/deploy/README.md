# Deploying to one Linux server

Not yet run on a real server: there is none. See "What was tested" below.

## Once, on the server
1. Install Docker Engine with the compose plugin. Open ports 80 and 443. Point your domain at the server.
2. Copy `compose.prod.yaml`, `Caddyfile` and `deploy.sh` to `/opt/notes/`; `chmod +x /opt/notes/deploy.sh`.
3. `notes.env.example` -> `/etc/notes/notes.env`, filled in, `chmod 600`.
4. The image is private by default: `docker login ghcr.io` with a token that may only read packages.
5. Copy the three `notes*` unit files to `/etc/systemd/system/`, then
   `systemctl daemon-reload && systemctl enable notes.service notes-schedule.timer`.

## Each release
Merge to `main`, wait for CI to push the image, then on the server:
`sudo /opt/notes/deploy.sh <commit SHA>`, and once after the first: `sudo systemctl start notes-schedule.timer`.

To go back to an older version, deploy its SHA. Migrations are never undone.

## Not covered
- Database backups. Do this before real users.
- A short gap while containers are replaced (one server, no rolling update).
- Mail servers that need a login or TLS.
- Automatic deploy from CI: a person runs the script.
