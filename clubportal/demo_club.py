#!/usr/bin/env python3
"""Example club for presenting the site: Signal Studio, with a login, posters, history and sign-ups.

  python3 demo_club.py            create or refresh it, and print a new password
  python3 demo_club.py --remove   delete it and everything it holds

Everyone in it is made up. Use --remove when you no longer need it.
"""
import json
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path

from app import UPLOADS, connect, drop_upload, hash_password, init_db, now, token_hash

SLUG, EMAIL = "signal-studio", "demo@clubbb.example"
HERE = Path(__file__).parent / "demo"


def remove(con) -> None:
    club = con.execute("select * from clubs where slug=? and email=?", (SLUG, EMAIL)).fetchone()
    if not club:
        return
    for e in con.execute("select id, cover, poster from events where club_id=?", (club["id"],)).fetchall():
        drop_upload(e["cover"]); drop_upload(e["poster"])
        con.execute("delete from rsvps where event_id=?", (e["id"],))
        con.execute("delete from reminders where event_id=?", (e["id"],))
    for h in con.execute("select photos from highlights where club_id=?", (club["id"],)).fetchall():
        for url in json.loads(h["photos"] or "[]"):
            drop_upload(url)
    drop_upload(club["cover"]); drop_upload(club["poster"])
    for table in ("events", "highlights", "applications"):
        con.execute(f"delete from {table} where club_id=?", (club["id"],))
    con.execute("delete from clubs where id=?", (club["id"],))


def upload(name: str) -> str:
    out = secrets.token_hex(10) + ".jpg"
    (UPLOADS / out).write_bytes((HERE / name).read_bytes())
    return f"/uploads/{out}"


def demo_answers(i: int) -> str:
    return json.dumps([["Year", ["1st", "2nd", "3rd"][i % 3]], ["Course or branch", ["Computer Science", "Design", "Mechanical", "Electronics"][i % 4]],
                       ["Laptop or lab computer?", ["My laptop", "Lab computer"][i % 2]], ["Tools you know", ["Figma", "Pen and paper", "Figma, Photoshop"][i % 3]]])


def create(con) -> str:
    password = f"signal-{secrets.randbelow(9000) + 1000}-{secrets.token_hex(3)}"
    day = lambda n, h, m=0: (datetime.now() + timedelta(days=n)).replace(hour=h, minute=m, second=0, microsecond=0)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M")
    club = con.execute(
        "insert into clubs(slug,name,category,tagline,about,accent,banner,email,instagram,website,join_open,status,manage_hash,created_at,"
        "pw_hash,roles,offers,recruit_until,poster) values(?,?,?,?,?,?,?,?,?,?,1,'approved',?,?,?,?,?,?,?)",
        (SLUG, "Signal Studio", "media", "Posters, type and screens, made loud.",
         "Signal Studio is the design club: posters, lettering, motion and anything that ends up on a wall or a screen. "
         "Most of the posters you see around campus started on our table.\n\n"
         "We meet on Thursday evenings. Beginners sit next to people who have done it for years, and everybody pins their work up at the end.",
         "#ff3ea5", "solid", EMAIL, "", "", token_hash(secrets.token_urlsafe(24)), iso(day(-120, 18)), hash_password(password),
         "People who draw, letter or doodle\nSomeone who likes motion and video\nA printer whisperer",
         "Weekly studio nights with feedback\nFree printing for club projects\nYour work up around campus",
         day(30, 0).strftime("%Y-%m-%d"), upload("hiring-poster.jpg"))).lastrowid
    event = lambda title, kind, a, b, venue, text, cap, poster="": con.execute(
        "insert into events(club_id,title,kind,starts_at,ends_at,venue,description,link,capacity,cover,created_at,poster) values(?,?,?,?,?,?,?,'',?,'',?,?)",
        (club, title, kind, iso(a), iso(b), venue, text, cap, now(), poster)).lastrowid
    dark = event("Type After Dark", "workshop", day(9, 18), day(9, 21), "Design Lab, Block B",
                 "A night of posters, projectors and very large letters. Make one poster in three hours and see it on the wall before you leave.", 40, upload("event-poster.jpg"))
    event("Print Swap", "meetup", day(24, 16), day(24, 18), "Design Lab, Block B", "Bring a print, take a print.", 0)
    jam = event("Poster Jam", "hackathon", day(-20, 10), day(-20, 18), "Design Lab, Block B", "Eight hours, one brief, forty posters.", 60)
    event("First Letters", "workshop", day(-62, 17), day(-62, 19), "Design Lab, Block B", "Lettering for people who think they cannot draw.", 30)
    con.execute("insert into highlights(club_id,event_id,kind,title,caption,winners,photos,created_at,home_until) values(?,?,?,?,?,?,?,?,?)",
                (club, jam, "event", "Poster Jam", "Forty posters in eight hours, and only one paper cut.",
                 json.dumps([{"place": "1st", "name": "Loud Quiet (Isha, Dev)"}, {"place": "2nd", "name": "Ink Thieves"}, {"place": "3rd", "name": "Team Kerning"}]),
                 "[]", iso(day(-19, 10)), iso(day(-5, 10))))
    con.execute("update events set signup=? where id=?", (json.dumps(
        {"mode": "site", "link": "", "asks": {"year": 2, "course": 2, "phone": 1},
         "own": [{"q": "Laptop or lab computer?", "type": "one", "options": ["My laptop", "Lab computer"], "must": True},
                 {"q": "Tools you know", "type": "many", "options": ["Figma", "Photoshop", "Pen and paper"], "must": False}]}), dark))
    con.execute("update events set signup=? where club_id=? and title='Print Swap'", (json.dumps(
        {"mode": "link", "link": "https://docs.google.com/forms/", "asks": {}, "own": []}), club))
    for i, (name, year, why) in enumerate([
            ("Aarav Demo", "1st", "I redraw film posters for fun and want people to do it with."),
            ("Meera Demo", "2nd", "I edit video for two other clubs and would like to learn lettering."),
            ("Kabir Demo", "3rd", "I know how to fix the Block B printer."),
            ("Sana Demo", "1st", "Complete beginner, very keen.")]):
        con.execute("insert into applications(club_id,name,email,year,message,created_at) values(?,?,?,?,?,?)",
                    (club, name, f"{name.split()[0].lower()}@example.com", year, why, iso(day(-i - 1, 12))))
    for i, name in enumerate(("Aarav", "Meera", "Kabir", "Sana", "Ritu", "Joel", "Farah")):
        con.execute("insert into rsvps(event_id,name,email,answers,created_at) values(?,?,?,?,?)", (dark, name + " Demo", name.lower() + "@example.com", demo_answers(i), now()))
    return password


if __name__ == "__main__":
    init_db()
    con = connect()
    remove(con)
    if "--remove" in sys.argv:
        print("Removed Signal Studio.")
    else:
        print(f"Club login  ->  {EMAIL}  /  {create(con)}")
    con.commit()
    con.close()
