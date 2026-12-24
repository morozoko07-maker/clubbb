# Clubbb

A campus club portal with a living, animated front end. Clubs register and get a page
of their own, post events, and collect applications and sign-ups. Students scroll through
every club and event on a moving conveyor of cards.

No build step, no npm, no accounts. Python 3 standard library and SQLite on the server;
plain JavaScript, canvas and WebGL in the browser.

## Run it on your computer

You need **Python 3.9 or newer** ([python.org/downloads](https://www.python.org/downloads/)).
On Windows, tick **"Add python.exe to PATH"** in the installer.

| System | How |
|---|---|
| Windows | Double-click `start.bat` |
| Mac / Linux | Double-click `start.sh`, or in a terminal: `./start.sh` |
| Any (manual) | `cd clubportal`, then `python3 seed.py` (first time only), then `python3 app.py` |

Then open **http://localhost:8770**. The first run fills the site with 8 demo clubs and
14 demo events. Stop the site with `Ctrl + C` in the terminal, or close its window.

- **Admin page**: `/admin`. See its key with `python3 app.py admin-key`. It approves, suspends and resets clubs,
  and shows the **campus code** students need (see Access below).
- **Demo clubs**: the first run prints a password for them, new each time and shown once.
- **Fonts**: run `python3 get_fonts.py` in `clubportal` once for the full look (they may not be shared here).

## Access

Two kinds of access, both free, with no outside services:

| Who | How | What it unlocks |
|---|---|---|
| **Everyone** | nothing | Browsing clubs, events and club pages |
| **Students** | the **campus code**, typed once (the browser remembers it for 6 months) | Saving a seat, applying to a club, reminders, registering a club |
| **Club organisers** | **Club login** with the club email and a password | The club dashboard: edit the page, post events, see who applied and signed up |

- Share the campus code on posters, at orientation and in class groups. First-years can use it
  on day one; no college email or USN needed.
- Change the code from the admin page each semester. Everyone types the new one once.
- Organisers set their password when registering. A one-time backup link is also shown, in case
  they forget it; from the backup link they can set a new password.
- What protects the site and its data: see [docs/DEPLOY.md](docs/DEPLOY.md#what-protects-it).

## What is in it

**Pages**
- **Home**: a portal opens and "Welcome" grows; scrolling blooms a transition into a 3D
  spiral of clubs and events, then two doors: Clubs and Events.
- **Clubs / Events**: one huge word, then the spiral of cards.
- **A club page**: name, description, its events, and an "Apply to join" form.
- **An event page**: details, saving a seat, reminders, and what else is on at the same time.
- **How to register / Contact us**: reached from the menu (three lines, top left).
- **Club dashboard**: edit the page, upload a landscape club photo, post events (with a cover
  photo), and read applications. Photos of any size work: big ones are shrunk in the browser
  (to 2000 px) before upload. A card with a photo shows it as its face in the spiral, wider than
  the other cards, and the photo is shown wide on the club or event page.
- **Admin**: approve clubs.

**Sign-ups, the way each club wants them**
- For every event, and for joining the club, the organiser picks **Here on Clubbb** or **On our own page**
  (a Google Form or any link; students get one button that opens it).
- On Clubbb they choose what to ask: year, course, student ID, phone, age, college, each optional or required,
  plus up to 8 questions of their own (short, long, pick one, pick any, yes or no).
- Answers are listed on the club's **People** page and download as a spreadsheet. Only that club sees them.

**After an event is posted**
- **Edit** any detail. A new time or venue shows on the event page as New time / New place.
- **Cancel** it (and undo that). The event stays up with Cancelled across it and sign-up closes.
- **Waiting list**: when an event is full, students can queue. A freed seat goes to whoever waited longest.
  Everyone gets a private seat page where they can give their seat up.
- **Copy** an event to the next week, with its questions and pictures.
- **Door list**: tick people off as they arrive, from several phones at once. It shows in the spreadsheet too.
- With `SMTP_HOST` set, people are emailed when their seat is saved, when they get one from the waiting
  list, and when an event changes or is cancelled. Without it, the club has to tell them.
- **Calendar** (`/calendar`): every event by month.

**Events-only logins, posters and photos**
- Someone without a club can get a login just for posting events at `/organise`.
- Clubs can upload their own posters, add photos to past events, and add memories to their page.

**Reminders**
- **Add to calendar**: Google Calendar link and an `.ics` file (Apple, Outlook) on every event,
  with alerts a day and an hour before. Each club has a feed at `/c/<club>/calendar.ics`, and
  the whole site at `/calendar.ics`.
- **Remind me on this site**: saved in the visitor's browser; a "Starts in 2 h" card pops up
  on their next visit (and a browser notification if they allow it).
- **Email**: once you connect an email account (see Settings), visitors can type their email
  for a reminder a day and an hour before, and everyone who saves a seat gets them too. Each email
  has a one-click stop link.
- Events today or tomorrow get a **Today / Tomorrow** tag on their card.

**Moments: winners and memories**
- After an event, organisers share up to 8 photos, the winners (1st, 2nd, 3rd, other mentions)
  and a caption from their dashboard. Large phone photos are shrunk in the browser first.
- **Their own event**: on the home page under "Moments" for two weeks, then kept for good on the
  club's page under "Memories" (and on the event's page).
- **An outside event** (say, members winning an inter-college contest): on the home page for one week.
- Photos open full size on tap. Clubs can delete their own posts; the admin page can delete any.

**Clash checking**
- While a club fills in a new event, the form checks every club's events as they type.
  **Same venue at the same time** is flagged red; other events at that time are listed.
- If there is a clash, the event is held back until the club ticks "I have seen the clash"
  and publishes again.
- The club dashboard lists its upcoming events with clash tags, sign-up and reminder counts.
- Event pages show "Also happening at the same time".

**The look**
- Flat neon colour on textured paper, dark by default. Menu → Light / Dark switches it, and the
  choice is remembered on that device.
- The home page opens on a chrome globe, then a glitch-type poster with the next event, then the
  cards. The globe and cards use three.js (WebGL); without WebGL the cards become a plain grid.
- "Reduce motion" on a device stops the movement.

## Settings

Set these as environment variables before starting (all optional):

| Variable | Default | What it does |
|---|---|---|
| `PORT` | `8770` | Port the site listens on |
| `HOST` | `127.0.0.1` | Use `0.0.0.0` to allow other devices on your network |
| `ADMIN_KEY` | random, saved in `clubportal/.admin_key` | Key for the admin page |
| `CAMPUS_CODE` | random, saved in `clubportal/.campus_code` | Fixes the campus code (then it can't be changed from the admin page) |
| `CONTACT_EMAIL` | `hello@clubbb.example` | Address shown on the Contact page |
| `SITE_URL` | `http://localhost:8770` | Public address, used in reminder emails and calendar files |
| `SMTP_HOST` | (empty: email off) | Mail server, e.g. `smtp.gmail.com`. Setting it switches email reminders on |
| `SMTP_PORT` | `587` | Mail server port (STARTTLS) |
| `SMTP_USER` / `SMTP_PASS` | | Login for the mail server. For Gmail, use an [app password](https://support.google.com/accounts/answer/185833) |
| `SMTP_FROM` | `SMTP_USER` | The "from" address on reminder emails |
| `PORTAL_DB` | `clubportal/portal.db` | Where the database file lives |
| `PORTAL_DATA` | `clubportal/data` | Where pictures, daily backups and (when set) the keys live |
| `KEEP_BACKUPS` | `14` | How many daily backups to keep; `0` turns them off |
| `TRUST_PROXY` | off | `1` only when a proxy in front is the sole way in |

Email example (Mac/Linux):

```bash
cd clubportal
SMTP_HOST=smtp.gmail.com SMTP_USER=you@gmail.com SMTP_PASS='app-password' \
SITE_URL=https://clubs.your-college.edu python3 app.py
```

On Windows (Command Prompt), run `set SMTP_HOST=smtp.gmail.com` (and the others) first, then
`python app.py`. Reminders only go out while the site is running.

## Project layout

```
clubbb/
├── start.bat / start.sh      one-click start
├── clubportal/
│   ├── app.py                server, database and every page's HTML
│   ├── seed.py, seed.json    demo clubs and events (dates move with today)
│   ├── static/
│   │   ├── portal.js         light/dark mode, menu, page transitions, form helpers
│   │   ├── neon-hero.js      the chrome globe on the landing page
│   │   ├── neon.js           the card conveyor
│   │   ├── fonts/, media/    typefaces (with licences) and background textures
│   │   ├── vendor/           three.js
│   │   └── style.css         all styles
│   ├── demo_club.py          an example club with a login (python3 demo_club.py --remove deletes it)
│   ├── get_fonts.py          fetches the display fonts
│   ├── test_app.py           the checks
│   └── Dockerfile            container build
├── docker-compose.yml        the site with automatic HTTPS
├── .env.example              settings to fill in
├── deploy/                   Caddy, Nginx and systemd files
├── extras/
│   ├── typegarden.html       standalone Type Garden (type to grow roses)
│   └── vision.html           one-page project pitch
└── docs/                     screenshots and the original build spec
```

## Hosting

[docs/DEPLOY.md](docs/DEPLOY.md) covers a school server step by step: Docker with automatic HTTPS, or a plain
Linux service behind Nginx, plus backups, updates and security.

GitHub Pages will **not** run this: it only serves static files, and Clubbb needs its
Python server for forms and the database.

## Changing it

There is no build step: edit a file and reload (restart after changing `app.py`).

| To change | Look in |
|---|---|
| Colours and fonts | the `--n1` to `--n5` and `--front`, `--headline`, `--display`, `--script` lines in `static/style.css` |
| What clubs can ask students | `ASKS` and `Q_TYPES` in `app.py`: add one line for a new ready-made question |
| Categories, event kinds, menu | `CATEGORIES`, `KINDS` and `MENU` in `app.py` |
| A page's words and layout | the `page_...` function with its name in `app.py` |
| What happens when a form is sent | the `handle_...` function with its name in `app.py` |
| A new database column | `init_db` in `app.py`, which updates older databases by itself |

Before a change goes online, run the checks (about a second, on throw-away data):

```bash
cd clubportal && python3 -m unittest
```

They cover the sign-up flows, privacy between clubs, and the common attacks. Add one when you add a feature.
Scripts must live in files under `static/`: browsers are told to refuse inline ones.

## Credits

- The rose drawing engine in `extras/typegarden.html` is a port of
  **Type Garden** by **Akshat Agarwal** ([type-garden.vercel.app](https://type-garden.vercel.app)).
  If you publish this repository, keep this credit and check with the author about reuse.
- Playfair Display, DM Mono and Unbounded (SIL Open Font Licence). three.js (MIT).
- Paper and star textures come from "Five Posters Free to Edit" on Figma Community.
- Panchang, Chubbo and Gambarino (Indian Type Foundry) and Dirtyline 36 (Daysoftype) have their own
  licences and are not in this repository.
- Demo clubs and events are fictional.
