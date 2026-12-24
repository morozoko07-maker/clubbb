#!/usr/bin/env python3
"""Checks for the whole site. Run before you put a change online:

  python3 -m unittest -v

Uses a throw-away copy on a spare port; your own data is never touched.
"""
import http.client
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ.update(PORTAL_DB=TMP.name + "/t.db", PORTAL_DATA=TMP.name + "/data", ADMIN_KEY="test-admin-key",
                  CAMPUS_CODE="ROSE-1", SITE_URL="http://clubs.test", TRUST_PROXY="1", SMTP_HOST="")
import app  # noqa: E402

PW = "correct horse 1"


class Browser:
    """A small browser: keeps cookies, sends forms."""
    ip = 0

    def __init__(self):
        Browser.ip += 1
        self.cookies, self.addr = {}, f"10.0.{Browser.ip // 250}.{Browser.ip % 250}"

    def go(self, path, form=None, files=None, **head):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
        head = {"Host": "clubs.test", "X-Forwarded-For": "6.6.6.6, " + self.addr, **{k.replace("_", "-"): v for k, v in head.items()}}
        if self.cookies:
            head["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        body = None
        if files:
            head["Content-Type"] = "multipart/form-data; boundary=XX"
            body = b"".join(b'--XX\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (k.encode(), v.encode()) for k, v in (form or {}).items())
            body += b"".join(b'--XX\r\nContent-Disposition: form-data; name="%s"; filename="a.jpg"\r\nContent-Type: image/jpeg\r\n\r\n%s\r\n' % (k.encode(), v) for k, v in files) + b"--XX--\r\n"
        elif form is not None:
            head["Content-Type"] = "application/x-www-form-urlencoded"
            body = urllib.parse.urlencode(form).encode()
        c.request("GET" if body is None else "POST", path, body, head)
        r = c.getresponse()
        self.head, self.status, self.text = r.headers, r.status, r.read().decode("utf-8", "replace")
        for line in r.headers.get_all("Set-Cookie") or []:
            k, v = line.split(";")[0].split("=", 1)
            self.cookies.pop(k, None) if "Max-Age=0" in line else self.cookies.update({k: v})
        c.close()
        return self


def one(sql, *args):
    con = app.connect()
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


def admin():
    return Browser().go("/admin/login", {"key": "test-admin-key"})


def club(name, approve=True):
    b = Browser().go("/register", {"campus_code": "rose-1", "name": name, "email": app.slugify(name) + "@x.edu", "password": PW, "password2": PW, "category": "technical", "join_open": "1"})
    assert b.status == 201, b.text
    b.link = re.search(r"/manage/([\w-]+)", b.text)[1]
    b.id = one("select id from clubs where name=?", name)[0]
    if approve:
        admin().go(f"/admin/club/{b.id}/approve", {})
    return b


def event(b, title, **more):
    at = datetime.now() + timedelta(days=30 + one("select count(*) from events")[0])
    b.go("/club/event", {"title": title, "kind": "talk", "starts_at": f"{at:%Y-%m-%dT%H:%M}", **more})
    row = one("select id from events where title=?", title)
    return row[0] if row else None


def setUpModule():
    global PORT, SERVER
    app.HASH_ROUNDS = 1000
    app.App.log_message = lambda *a: None
    app.init_db()
    SERVER = app.Server(("127.0.0.1", 0), app.App)
    PORT = SERVER.server_address[1]
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()
    TMP.cleanup()


class Pages(unittest.TestCase):
    def test_open_pages(self):
        for path in ("/", "/clubs", "/events", "/registrations", "/register", "/organise", "/contact", "/login", "/calendar", "/calendar.ics", "/healthz", "/static/style.css"):
            self.assertEqual(Browser().go(path).status, 200, path)
        self.assertEqual(Browser().go("/nope").status, 404)

    def test_safety_headers(self):
        b = Browser().go("/contact", X_Forwarded_Proto="https")
        self.assertIn("script-src 'self';", b.head["Content-Security-Policy"])
        self.assertIn("max-age", b.head["Strict-Transport-Security"])
        self.assertNotIn("Python", b.head["Server"])
        self.assertNotRegex(b.text, r"<script(?![^>]*src=)|\son\w+=")


class LoginAndRegister(unittest.TestCase):
    def test_apart(self):
        login, reg = Browser().go("/login").text, Browser().go("/register").text
        self.assertNotIn('href="/organise"', login)
        self.assertIn('href="/organise"', reg)
        self.assertIn('action="/register"', reg)


class OwnClub(unittest.TestCase):
    def test_dashboard_link(self):
        b = club("Mine Club")
        self.assertIn('action="/login"', b.go("/login").text)          # the login page is only ever the login
        for path in ("/", "/clubs", "/registrations", "/club"):
            self.assertIn('<span class="m-label">Mine Club</span>', b.go(path).text, path)
        self.assertNotIn('href="/club"', Browser().go("/registrations").text)
        b.go("/logout", {})
        self.assertNotIn('<span class="m-label">Mine Club', b.go("/").text)


class Dashboard(unittest.TestCase):
    def test_parts(self):
        b = club("Parts Club")
        here = lambda page: re.search(r'aria-current=page>([^<]+)</a>', page.text[page.text.index('class="dash-nav"'):])[1]
        for tab, name in (("", "Page"), ("events", "Events"), ("new", "Add event"), ("page", "Page"), ("apply", "Applications"), ("photos", "Photos"), ("login", "Password"), ("<x>", "Page")):
            self.assertEqual(here(b.go("/club?tab=" + tab)), name)
        self.assertEqual(here(b.go("/club/people")), "People")
        bad = b.go("/club/event", {"title": "Backwards", "starts_at": "2031-01-02T10:00", "ends_at": "2031-01-02T09:00"})
        self.assertEqual(here(bad), "Add event")
        self.assertIn('value="Backwards"', bad.text)
        self.assertEqual(here(b.go("/club/event", {"title": "Forwards", "starts_at": "2031-01-02T10:00", "go_next": "1"})), "Events")
        self.assertEqual(here(b.go("/club/profile", {"name": "Parts Club", "email": "p@x.edu"})), "Page")
        self.assertEqual(here(b.go("/club/profile", {"name": "Parts Club", "email": "p@x.edu", "go_next": "1"})), "Applications")
        self.assertEqual(here(b.go("/club/signup", {"su_mode": "link", "su_link": "", "go_next": "1"})), "Applications")     # wrong: stay
        self.assertEqual(here(b.go("/club/signup", {"su_mode": "site", "go_next": "1"})), "Add event")


class Calendar(unittest.TestCase):
    def test_months(self):
        for month, days in (("2027-01", 31), ("2028-02", 29), ("2026-12", 31)):
            page = Browser().go("/calendar?m=" + month)
            self.assertEqual((page.status, page.text.count('class="cal-day')), (200, days))
        for bad in ("", "?m=", "?m=2027-13", "?m=<b>", "?m=2099-12", "?m=2000-01"):
            self.assertEqual(Browser().go("/calendar" + bad).status, 200, bad)

    def test_event_shows(self):
        eid = event(club("Dates Club"), "Marked Down")
        self.assertIn(f'href="/e/{eid}"', Browser().go("/calendar?m=" + one("select starts_at from events where id=?", eid)[0][:7]).text)


class BusyDay(unittest.TestCase):
    def test_many_on_one_day(self):
        b = club("Busy Club")
        for n in range(7):
            b.go("/club/event", {"title": f"Busy {n}", "kind": "talk", "starts_at": f"2031-05-05T{9 + n:02}:00", "ends_at": f"2031-05-05T{9 + n:02}:50"})
        page = Browser().go("/calendar?m=2031-05").text
        self.assertIn("<span>7</span> events", page)
        tones = re.findall(r'<a class="(t\d)" href="/e/\d+" data-bloom><time>\d', page)
        self.assertEqual(len(tones), 7)
        self.assertTrue(all(x != y for x, y in zip(tones, tones[1:])), tones)


class Editing(unittest.TestCase):
    def test_edit(self):
        b = club("Edit Club")
        eid = event(b, "Typo Nite", capacity="5", venue="Room 1", description="Old words")
        at = one("select starts_at from events where id=?", eid)[0]
        url = f"/club/event/{eid}/edit"
        self.assertIn("Old words", b.go(url).text)
        for i in range(2):
            Browser().go(f"/e/{eid}/rsvp", {"campus_code": "ROSE-1", "name": "N", "email": f"e{i}@x.edu"})
        app_con = app.connect()
        app_con.execute("insert or ignore into reminders(event_id,email,token,created_at) values(?,'z@x.edu','tz','x')", (eid,))
        app_con.execute("update reminders set sent_day=1 where event_id=?", (eid,))
        app_con.commit(), app_con.close()
        good = {"title": "Typo Night", "kind": "talk", "starts_at": at[:11] + "03:15", "venue": "Room 2", "capacity": "9", "description": "New words"}
        for wrong in ({"title": ""}, {"starts_at": "soon"}, {"starts_at": "2020-01-01T10:00"}, {"ends_at": "2020-01-01T10:00"}, {"capacity": "1"}):
            self.assertEqual(b.go(url, {**good, **wrong}).status, 400, wrong)
        self.assertEqual(one("select title from events where id=?", eid)[0], "Typo Nite")
        self.assertIn("Changes saved", b.go(url, good).text)
        self.assertEqual(tuple(one("select title,starts_at,venue,capacity,description from events where id=?", eid)),
                         ("Typo Night", at[:11] + "03:15", "Room 2", 9, "New words"))
        self.assertEqual(one("select max(sent_day) from reminders where event_id=?", eid)[0], 0)
        self.assertEqual(one("select count(*) from rsvps where event_id=?", eid)[0], 2)

    def test_clash_and_strangers(self):
        b = club("Clash Club")
        a, c = event(b, "First Thing", venue="Hall"), event(b, "Second Thing", venue="Hall")
        at = one("select starts_at from events where id=?", a)[0]
        move = {"title": "Second Thing", "starts_at": at, "venue": "Hall"}
        self.assertEqual(b.go(f"/club/event/{c}/edit", move).status, 409)
        self.assertEqual(b.go(f"/club/event/{c}/edit", {**move, "confirm_clash": "1"}).status, 200)
        self.assertIn("Edit this event", b.go(f"/e/{a}").text)
        other = club("Nosy Club")
        self.assertNotIn("Edit this event", other.go(f"/e/{a}").text)
        self.assertEqual(other.go(f"/club/event/{a}/edit").status, 404)
        self.assertEqual(other.go(f"/club/event/{a}/edit", {"title": "Hacked", "starts_at": at}).status, 404)
        Browser().go(f"/club/event/{a}/edit", {"title": "Hacked", "starts_at": at})
        self.assertEqual(one("select title from events where id=?", a)[0], "First Thing")


def seat(eid, n):
    """Someone saves a seat: (their browser, what they saw, their private link)."""
    s = Browser().go(f"/e/{eid}/rsvp", {"campus_code": "ROSE-1", "name": f"Person {n}", "email": f"p{n}@x.edu"})
    row = one("select token, waiting from rsvps where event_id=? and email=?", eid, f"p{n}@x.edu")
    return s, row["token"], row["waiting"]


def mails():
    con = app.connect()
    out = [tuple(r) for r in con.execute("select email, subject, body from outbox order by id")]
    con.execute("delete from outbox")
    con.commit(), con.close()
    return out


class Running(unittest.TestCase):
    """What happens to an event after it is posted."""
    def setUp(self):
        app.EMAIL_ON = True
        mails()

    def tearDown(self):
        app.EMAIL_ON = False

    def test_waiting_list(self):
        b = club("Queue Club")
        eid = event(b, "Queue Night", capacity="1")
        got = [seat(eid, n) for n in (1, 2, 3, 4)]
        self.assertEqual([g[2] for g in got], [0, 1, 1, 1])
        self.assertIn("number 2 on the waiting list", got[2][0].text)
        self.assertIn("Join the waiting list", Browser().go(f"/e/{eid}").text)
        self.assertIn("Number 1 on the waiting list", Browser().go("/seat/" + got[1][1]).text)
        mails()
        Browser().go(f"/seat/{got[0][1]}/leave", {})
        self.assertIn("You have a seat", Browser().go("/seat/" + got[1][1]).text)
        self.assertEqual([(m[0], m[1]) for m in mails()], [("p2@x.edu", "You have a seat: Queue Night")])
        self.assertEqual(Browser().go("/seat/" + got[0][1]).status, 404)
        at = one("select starts_at from events where id=?", eid)[0]
        self.assertIn("1 from the waiting list got a seat", b.go(f"/club/event/{eid}/edit", {"title": "Queue Night", "starts_at": at, "capacity": "2"}).text)
        self.assertEqual(one("select count(*) from rsvps where event_id=? and waiting=0", eid)[0], 2)
        for bad in ("/seat/", "/seat/x", "/seat/%27"):
            self.assertEqual(Browser().go(bad).status, 404, bad)

    def test_cancel_and_restore(self):
        b = club("Off Club")
        eid = event(b, "Rainy Night", venue="Roof")
        seat(eid, 1)
        mails()
        b.go(f"/club/event/{eid}/cancel", {"cancel_note": "Too wet <b>"})
        told = mails()
        self.assertEqual([m[:2] for m in told], [("p1@x.edu", "Cancelled: Rainy Night")])
        page = Browser().go(f"/e/{eid}").text
        self.assertIn("Too wet &lt;b&gt;", page)
        self.assertNotIn('id="seat"', page)
        self.assertEqual(Browser().go(f"/e/{eid}/rsvp", {"campus_code": "ROSE-1", "name": "L", "email": "late@x.edu"}).status, 400)
        self.assertIn("STATUS:CANCELLED", Browser().go(f"/e/{eid}.ics").text)
        self.assertNotIn("Rainy Night", Browser().go("/").text)
        self.assertIn("Rainy Night", Browser().go("/events").text)
        self.assertTrue(json.loads(Browser().go(f"/api/events?ids={eid},x,999999").text)[str(eid)]["off"])
        b.go(f"/club/event/{eid}/restore", {})
        self.assertEqual([m[1] for m in mails()], ["Back on: Rainy Night"])
        self.assertIn('id="seat"', Browser().go(f"/e/{eid}").text)

    def test_change_is_told(self):
        b = club("Move Club")
        eid = event(b, "Moving Night", venue="Room 1")
        seat(eid, 1)
        mails()
        at = one("select starts_at from events where id=?", eid)[0]
        form = {"title": "Moving Night", "starts_at": at, "venue": "Room 9"}
        b.go(f"/club/event/{eid}/edit", {**form, "description": "typo"}), mails()
        self.assertNotIn("New place", Browser().go(f"/e/{eid}").text)
        b.go(f"/club/event/{eid}/edit", {**form, "venue": "Room 2", "tell": "1"})
        self.assertEqual([m[1] for m in mails()], ["New place: Moving Night"])
        self.assertIn("New place", Browser().go(f"/e/{eid}").text)
        b.go(f"/club/event/{eid}/edit", {**form, "venue": "Room 9", "tell": "1"})
        self.assertNotIn("New place", Browser().go(f"/e/{eid}").text)

    def test_door(self):
        b = club("Door Club")
        eid = event(b, "Door Night", capacity="1")
        seat(eid, 1), seat(eid, 2)
        a, w = [r[0] for r in (one("select id from rsvps where event_id=? and waiting=?", eid, k) for k in (0, 1))]
        at = f"/club/event/{eid}"
        self.assertEqual(b.go(f"{at}/person/{a}/in", {}).status, 303)
        self.assertIn("<b>1</b> of 1 here", b.go(at + "/door").text)
        self.assertIn("Came ", b.go(f"/club/people/{eid}.csv").text)
        b.go(f"{at}/person/{w}/in", {}), b.go(f"{at}/person/{a}/out", {})
        self.assertIn("<b>1</b> of 2 here", b.go(at + "/door").text)
        other = club("Peeking Club")
        self.assertEqual(other.go(at + "/door").status, 404)
        for does in ("in", "remove"):
            self.assertEqual(other.go(f"{at}/person/{a}/{does}", {"who": a}).status, 404)
        self.assertEqual(Browser().go(at + "/door").status, 303)
        self.assertEqual(other.go(f"{at}/cancel", {}).status, 404)
        self.assertEqual(one("select count(*) from rsvps where event_id=?", eid)[0], 2)
        b.go(f"{at}/person/0/remove", {"who": a})
        self.assertEqual(one("select count(*) from rsvps where event_id=?", eid)[0], 1)

    def test_copy(self):
        b = club("Weekly Club")
        eid = event(b, "Weekly Meet", venue="Lab", description="Same words", su_mode="site", su_q0="Bring snacks?", su_t0="text")
        page = b.go(f"/club?copy={eid}").text
        for bit in ("Copied from Weekly Meet", "Same words", "Bring snacks?", f'name="copy_of" value="{eid}"'):
            self.assertIn(bit, page)
        self.assertNotIn("Copied from", club("Copycat Club").go(f"/club?copy={eid}").text)
        app.UPLOADS.joinpath("aa.jpg").write_bytes(b"\xff\xd8\xffx")
        con = app.connect()
        con.execute("update events set cover='/uploads/aa.jpg' where id=?", (eid,)), con.commit(), con.close()
        new = event(b, "Weekly Meet 2", copy_of=str(eid))
        cover = one("select cover from events where id=?", new)[0]
        self.assertNotIn(cover, ("", "/uploads/aa.jpg"))
        self.assertEqual(Browser().go(cover).status, 200)

    def test_outbox(self):
        con = app.connect()
        app.queue_mail(con, "ok@x.edu", "Hi", "There"), app.queue_mail(con, "bad@x.edu", "Hi", "There")
        con.commit(), con.close()
        sent, real = [], app.send_mail
        def fake(to, *_):
            if to.startswith("bad"):
                raise OSError("no")
            sent.append(to)
        app.send_mail = fake
        try:
            [app.outbox_pass() for _ in range(6)]
        finally:
            app.send_mail = real
        self.assertEqual((sent, mails()), (["ok@x.edu"], []))


class SignUps(unittest.TestCase):
    def test_questions(self):
        b = club("Asks Club")
        eid = event(b, "Asking Night", su_mode="site", su_ask_year="2", su_ask_age="1", su_q0="Food", su_t0="one", su_o0="Veg, Non-veg", su_m0="1",
                    su_q1="Tools", su_t1="many", su_o1="Pen, Ink, Clay")
        s = Browser().go(f"/e/{eid}")
        for bit in ('name="a_year"', 'name="a_age"', "Food", "Clay"):
            self.assertIn(bit, s.text)
        self.assertNotIn("rsvp<", s.text.lower())
        ok = {"campus_code": "ROSE-1", "name": "Asha", "email": "asha@x.edu", "a_year": "2nd", "q0": "Veg", "q1_0": "1", "q1_2": "1"}
        for wrong in ({"a_year": ""}, {"a_year": "9th"}, {"q0": "Beef"}, {"a_age": "abc"}, {"email": "nope"}):
            self.assertEqual(s.go(f"/e/{eid}/rsvp", {**ok, **wrong}).status, 400, wrong)
        self.assertIn("Your seat is saved", s.go(f"/e/{eid}/rsvp", ok).text)
        self.assertIn("already has a seat", s.go(f"/e/{eid}/rsvp", ok).text)
        self.assertEqual(json.loads(one("select answers from rsvps where event_id=?", eid)[0]), [["Year", "2nd"], ["Food", "Veg"], ["Tools", "Pen, Clay"]])
        self.assertIn("Pen, Clay", b.go("/club/people").text)
        self.assertIn("asha@x.edu", b.go(f"/club/people/{eid}.csv").text)

    def test_link_to_own_page(self):
        b = club("Link Club")
        eid = event(b, "Link Night", su_mode="link", su_link="forms.gle/abc")
        s = Browser().go(f"/e/{eid}")
        self.assertIn('href="https://forms.gle/abc"', s.text)
        self.assertNotIn("/rsvp", s.text)
        for bad in ("javascript:alert(1)", "data:text/html,x", 'https://a.b/"onclick=x', "http://", ""):
            self.assertEqual(b.go(f"/club/event/{eid}/signup", {"su_mode": "link", "su_link": bad}).status, 400, bad)
        b.go("/club/signup", {"su_mode": "link", "su_link": "https://club.example.org/join"})
        self.assertIn('href="https://club.example.org/join"', Browser().go("/c/link-club").text)
        self.assertIn('href="https://club.example.org/join"', Browser().go("/registrations").text)

    def test_apply(self):
        b = club("Join Club")
        s = Browser().go("/c/join-club/apply", {"campus_code": "ROSE-1", "name": "Ravi", "email": "ravi@x.edu", "a_year": "1st", "a_why": "Fun"})
        self.assertIn("Application sent", s.text)
        self.assertIn("Fun", b.go("/club/people").text)

    def test_last_seat(self):
        eid = event(club("Tiny Club"), "Tiny Night", capacity="1")
        go = lambda i: Browser().go(f"/e/{eid}/rsvp", {"campus_code": "ROSE-1", "name": "N", "email": f"n{i}@x.edu"})
        ts = [threading.Thread(target=go, args=(i,)) for i in range(12)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(one("select count(*) from rsvps where waiting=0 and event_id=?", eid)[0], 1)
        self.assertEqual(one("select count(*) from rsvps where waiting=1 and event_id=?", eid)[0], 11)


class Attacks(unittest.TestCase):
    def test_other_clubs_data(self):
        a, b = club("Mine Club"), club("Yours Club")
        eid = event(a, "Private Night")
        Browser().go(f"/e/{eid}/rsvp", {"campus_code": "ROSE-1", "name": "Secret", "email": "secret@x.edu"})
        self.assertEqual(b.go(f"/club/people/{eid}.csv").status, 404)
        self.assertEqual(b.go(f"/club/event/{eid}/signup", {"su_mode": "site"}).status, 404)
        self.assertEqual(Browser().go(f"/club/people/{eid}.csv").status, 303)
        self.assertEqual(Browser().go("/club/people").status, 303)
        for path in ("/", "/events", f"/e/{eid}", "/c/mine-club", "/registrations"):
            self.assertNotIn("secret@x.edu", Browser().go(path).text)

    def test_forged_sessions(self):
        b = club("Forge Club")
        good = b.cookies["cb_club"]
        cid, until, sig = good.split(".")
        for bad in (f"{cid}.{int(until) + 9}.{sig}", f"1.{until}.{sig}", f"{cid}.{until}.{'0' * 64}", "x", "1.1.1"):
            t = Browser()
            t.cookies["cb_club"] = bad
            self.assertEqual(t.go("/club").status, 303, bad)
        b.go("/club/password", {"current": PW, "password": PW + "2", "password2": PW + "2"})
        t = Browser()
        t.cookies["cb_club"] = good
        self.assertEqual(t.go("/club").status, 303, "a new password must end old sessions")
        t = Browser()
        t.cookies["cb_admin"] = "x"
        self.assertNotIn("Campus code", t.go("/admin").text)

    def test_forms_from_other_sites(self):
        b = club("Csrf Club")
        for origin in ("https://evil.test", "null", "http://clubs.test.evil.test"):
            self.assertEqual(b.go("/club/profile", {"name": "Hacked"}, Origin=origin).status, 403)
        self.assertEqual(b.go("/club/profile", {"name": "Hacked"}, Sec_Fetch_Site="cross-site").status, 403)
        self.assertEqual(one("select name from clubs where id=?", b.id)[0], "Csrf Club")
        self.assertEqual(b.go("/club/profile", {"name": "Csrf Club"}, Origin="http://clubs.test").status, 200)

    def test_password_guessing(self):
        club("Guess Club")
        codes = [Browser().go("/login", {"email": "guess-club@x.edu", "password": f"no{i}"}).status for i in range(12)]
        self.assertEqual(codes[:10] + codes[-1:], [401] * 10 + [429])

    def test_admin_guessing(self):
        b = Browser()
        self.assertEqual([b.go("/admin/login", {"key": "x"}).status for _ in range(11)][-1], 429)
        self.assertEqual(Browser().go("/admin/club/1/approve", {}).status, 303)
        self.assertNotIn("Campus code", Browser().go("/admin?key=test-admin-key").text)

    def test_campus_code(self):
        eid = event(club("Code Club"), "Code Night")
        b = Browser()
        f = {"name": "N", "email": "n@x.edu", "campus_code": "WRONG"}
        for _ in range(60):
            self.assertEqual(b.go(f"/e/{eid}/rsvp", f).status, 403)
        self.assertEqual(b.go(f"/e/{eid}/rsvp", {**f, "campus_code": "ROSE-1"}).status, 403)

    def test_unapproved_and_suspended(self):
        b = club("Hidden Club", approve=False)
        eid = event(b, "Hidden Night")
        for path in (f"/e/{eid}", f"/e/{eid}.ics", "/c/hidden-club"):
            self.assertEqual(Browser().go(path).status, 404, path)
        self.assertEqual(b.go(f"/e/{eid}").status, 200)
        a = admin()
        a.go(f"/admin/club/{b.id}/approve", {})
        self.assertEqual(Browser().go(f"/e/{eid}").status, 200)
        a.go(f"/admin/club/{b.id}/suspend", {})
        self.assertEqual(Browser().go(f"/e/{eid}").status, 404)
        self.assertEqual(b.go("/club").status, 303)
        self.assertEqual(Browser().go("/manage/" + b.link).status, 404)
        a.go(f"/admin/club/{b.id}/approve", {})
        new = re.search(r"/manage/([\w-]+)", a.go(f"/admin/club/{b.id}/reset", {}).text)[1]
        self.assertEqual(Browser().go("/manage/" + b.link).status, 404)
        self.assertEqual(Browser().go("/manage/" + new).status, 200)

    def test_injected_text(self):
        x = "<script>alert(1)</script>\"'><img src=x onerror=alert(1)>"
        b = club("Xss Club")
        b.go("/club/profile", {"name": "Xss Club", "tagline": x, "about": x, "instagram": '"><b>', "website": "javascript:alert(1)", "email": "xss-club@x.edu", "roles": x, "offers": x, "join_open": "1"})
        eid = event(b, "Xss " + x, venue=x, description=x, su_mode="site", su_q0=x, su_t0="one", su_o0=x + ",b")
        Browser().go("/c/xss-club/apply", {"campus_code": "ROSE-1", "name": x, "email": "a@x.edu", "a_year": "1st", "a_why": x})
        for path in ("/", "/clubs", "/events", "/registrations", "/c/xss-club", f"/e/{eid}", "/club", "/club/people"):
            t = b.go(path).text
            self.assertNotIn("<script>alert", t, path)
            self.assertNotIn("<img src=x", t, path)
            self.assertNotIn("javascript:", t, path)
        self.assertEqual(Browser().go("/c/xss-club' or '1'='1".replace(" ", "%20")).status, 404)

    def test_spreadsheet_formulas(self):
        b = club("Sheet Club")
        Browser().go("/c/sheet-club/apply", {"campus_code": "ROSE-1", "name": "=HYPERLINK(1)", "email": "a@x.edu", "a_year": "1st"})
        self.assertIn("'=HYPERLINK", b.go("/club/people/applications.csv").text)

    def test_files(self):
        for path in ("/static/../app.py", "/static/%2e%2e/app.py", "/uploads/../t.db", "/uploads/../../t.db", "/uploads/../backups", "/portal.db", "/.admin_key", "/static/../.secret_key"):
            self.assertEqual(Browser().go(path).status, 404, path)
        b = club("File Club")
        b.go("/club/profile", {"name": "File Club"}, [("cover", b"<html><script>x</script>")])
        self.assertEqual(one("select cover from clubs where id=?", b.id)[0], "")
        b.go("/club/profile", {"name": "File Club"}, [("cover", b"\xff\xd8\xff" + b"0" * 400_000)])
        b.go(one("select cover from clubs where id=?", b.id)[0])
        self.assertEqual((b.status, b.head["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(Browser().go("/login", {"email": "a@b.co", "password": "x" * 400_000}).status, 413)

    def test_club_poster(self):
        jpg = b"\xff\xd8\xff" + b"0" * 400_000
        b = club("Poster Club")
        self.assertIn("Poster saved", b.go("/club/poster", {}, [("poster", jpg)]).text)
        url = one("select poster from clubs where id=?", b.id)[0]
        for path in ("/clubs", "/c/poster-club", "/registrations"):
            self.assertIn(url, Browser().go(path).text, path)
        b.go("/club/poster", {"poster_remove": "1"})
        self.assertEqual(Browser().go(url).status, 404)
        self.assertEqual(Browser().go("/club/poster", {}).status, 303)
        n = Browser().go("/register", {"campus_code": "ROSE-1", "name": "Early Poster", "email": "e@x.edu", "password": PW, "password2": PW}, [("poster", jpg)])
        self.assertEqual(n.status, 201)
        self.assertTrue(one("select poster from clubs where name='Early Poster'")[0])

    def test_mail_headers(self):
        sent = []

        class Box:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def starttls(self, context=None): sent.append(context.check_hostname)
            def send_message(self, m): sent.append(m)
        real, app.smtplib.SMTP = app.smtplib.SMTP, Box
        try:
            app.send_mail("a@x.edu", "Hi\r\nBcc: all@x.edu", "text")
        finally:
            app.smtplib.SMTP = real
        self.assertTrue(sent[0])
        self.assertIsNone(sent[1]["Bcc"])


class Upkeep(unittest.TestCase):
    def test_backup(self):
        with zipfile.ZipFile(app.make_backup(Path(TMP.name) / "b")) as z:
            self.assertIn("portal.db", z.namelist())
            self.assertIsNone(z.testzip())


if __name__ == "__main__":
    unittest.main()
