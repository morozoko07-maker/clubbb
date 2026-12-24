# Putting Clubbb on a school server

What it needs: one Linux machine or VM (1 CPU, 1 GB memory, 10 GB disk is plenty for a college),
an address such as `clubs.your-school.edu` pointing at it, and ports 80 and 443 open.
There is no separate database server and nothing to pay for.

Pick **one** of the two ways.

## A. With Docker (easiest, HTTPS included)

```bash
git clone https://github.com/morozoko07-maker/clubbb.git && cd clubbb
python3 clubportal/get_fonts.py       # display fonts, see "Fonts" below
cp .env.example .env                  # then edit it: address, time zone, contact email
docker compose up -d --build
docker compose exec app python3 app.py admin-key    # your key for https://<address>/admin
```

Update later: `git pull && docker compose up -d --build`. Data is kept in the `data` volume.

## B. Without Docker, behind the school's own Nginx

Needs Python 3.9 or newer.

```bash
sudo useradd --system --home /var/lib/clubbb --shell /usr/sbin/nologin clubbb
sudo git clone https://github.com/morozoko07-maker/clubbb.git /opt/clubbb
sudo python3 /opt/clubbb/clubportal/get_fonts.py
printf 'SITE_URL=https://clubs.your-school.edu\nCONTACT_EMAIL=clubs@your-school.edu\n' | sudo tee /etc/clubbb.env
sudo chmod 600 /etc/clubbb.env
sudo cp /opt/clubbb/deploy/clubbb.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now clubbb
sudo cat /var/lib/clubbb/.admin_key   # your key for the admin page
```

Then use `deploy/nginx.conf` for HTTPS. Update later: `sudo git -C /opt/clubbb pull && sudo systemctl restart clubbb`.

The site must only be reachable through the proxy. Both setups do that. `TRUST_PROXY=1` tells it to
believe the visitor address the proxy sends, so never set it when port 8770 is open to the outside.

## First day

1. Open `/admin`, log in with the admin key, and set a campus code. Share the code on posters.
2. Do **not** run `seed.py` or `demo_club.py` on the real site: they add made-up clubs.
3. Set `CONTACT_EMAIL`. Email reminders need `SMTP_HOST` and an app password or a mailbox made just for this.
4. Clubs register themselves; approve them in `/admin`.

## Backups

A zip with the database and every picture is made daily and the last 14 are kept, in
`backups` inside the data folder. **Copy them to another machine**: a backup on the same disk
does not survive the disk. They hold student details, so keep them private.

- Make one now: `docker compose exec app python3 app.py backup` (Docker), or
  `sudo -u clubbb env PORTAL_DB=/var/lib/clubbb/portal.db PORTAL_DATA=/var/lib/clubbb python3 /opt/clubbb/clubportal/app.py backup`
- Restore: stop the site, delete `portal.db-wal` and `portal.db-shm` if they exist, put `portal.db` and `uploads` from the zip
  in the data folder, make sure the `clubbb` user owns them, and start the site.

## Watching it

`/healthz` answers `ok` when the site and its database work; point an uptime checker at it.
Logs: `docker compose logs -f app` or `journalctl -u clubbb -f`. Private links are blanked out in the site's own log.

## Fonts

Panchang, Chubbo and Gambarino may be used on your site but not passed on, so they are not in the
repository; `get_fonts.py` gets them from Fontshare. Dirtyline 36 (the landing page) has to be added by hand,
as `clubportal/static/fonts/Dirtyline36Daysoftype2022.woff2`. Everything works without them, with plainer headings.

## What protects it

| Risk | What is in place |
|---|---|
| Stolen passwords | Stored only as slow salted hashes (PBKDF2, 600,000 rounds). A new password ends every session |
| Guessing | Limits on club logins, the admin key and the campus code |
| Student details | Shown only to the club they were sent to, after login. Files, database and backups are readable only by the site's account |
| Email account | Reminders go out over a checked, encrypted connection; the password lives in `.env`, never in the code or the database |
| Injected scripts and links | Everything typed is escaped, only `http(s)` links are accepted, and browsers are told to run only this site's own scripts |
| Other websites acting as you | Forms are accepted only from the site's own pages; it cannot be framed |
| Bad uploads | Only real JPG, PNG, WebP and GIF files, 5 MB each, and only from logged-in clubs |
| A hijacked club | `/admin`: Suspend hides it and shuts out its login; New login link locks everyone out and starts again |
| A break-in to the app | Runs as its own account with no rights, on a read-only system |

What it cannot do for you: keep the server's own updates installed, keep the admin key private, and stop a
club from misusing details that students gave it. The campus code proves someone knows the code, not who they are.
Ask your IT team to review it before launch, and only ask students for what you need.
