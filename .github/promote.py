"""Tells search engines and followers when something new is published. Runs daily on GitHub Actions (promote.yml).

  python .github/promote.py indexnow   send pages that changed since the last run to IndexNow (Bing and others)
  python .github/promote.py stats      record public download counts
  python .github/promote.py bluesky    post the new release, or the next unposted item in posts.json (at most one a week)

Standard library only. The Bluesky step does nothing until BSKY_HANDLE and BSKY_APP_PASSWORD are set as secrets.
It never replies to, follows, likes or mentions anyone, and never posts the same text twice.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = "https://kirikoma.pages.dev"
KEY = "2e387b0bd223c9b5b664aa6fe36e1bee"                                        # public by design: the same value is at SITE/<KEY>.txt
REPO = "kirikomastudio/kirikoma-releases"
STATE = Path(os.environ.get("PROMOTE_STATE", "state/promote.json"))
PDS = "https://bsky.social/xrpc/"
EVERY_DAYS = 7
DATED_DAYS = 3             # posts with a "from"/"until" date (announcements for a limited period) may come this soon after the last post
RELEASE_DAYS = 3
NAME = "Etokoma（公式）"
ABOUT = ("動画から絵コンテを作る Windows アプリ「Etokoma」と、配信の「見どころ探し」（無料の試作）を、個人で開発しています。"
         "お知らせは自動で投稿しています。\n" + SITE)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def http(url: str, data=None, headers: dict | None = None, raw: bool = False):
    h = {"User-Agent": "etokoma-promote", **(headers or {})}
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        h.setdefault("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=30) as r:
        b = r.read()
        return (r.status, b) if raw else json.loads(b.decode("utf-8"))


def load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")


def say(text: str) -> None:
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


# ---- IndexNow ----
def changed(sitemap: str, sent: dict) -> dict:
    """URLs whose lastmod differs from what was sent before. Unchanged URLs must not be sent again."""
    found = re.findall(r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", sitemap)
    return {u: d for u, d in found if u.startswith(SITE + "/") and sent.get(u) != d}


def indexnow() -> None:
    s = load()
    sent = s.setdefault("sent", {})
    _, b = http(SITE + "/sitemap.xml", raw=True)
    todo = changed(b.decode("utf-8"), sent)
    if not todo:
        return say("IndexNow: no changed pages")
    _, k = http(f"{SITE}/{KEY}.txt", raw=True)
    if k.decode("utf-8", "replace").strip() != KEY:
        raise SystemExit("IndexNow: the key file on the site is missing or different")
    status, _ = http("https://api.indexnow.org/indexnow",
                     {"host": SITE.split("//")[1], "key": KEY, "urlList": sorted(todo)}, raw=True)
    sent.update(todo)
    save(s)
    say(f"IndexNow: sent {len(todo)} pages (HTTP {status})")


# ---- Download counts ----
def releases() -> list[dict]:
    """Releases of the app. The connector for AI apps (tags mcp-v...) is not a new version of the app, so it is neither announced nor counted."""
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return [r for r in http(f"https://api.github.com/repos/{REPO}/releases?per_page=100", headers=h)
            if not r.get("draft") and not r["tag_name"].startswith("mcp-")]


def counts(rels: list[dict]) -> dict:
    return {r["tag_name"]: sum(a["download_count"] for a in r["assets"] if a["name"] != "SHA256SUMS.txt") for r in rels}


def stats() -> None:
    s = load()
    c = counts(releases())
    hist = s.setdefault("downloads", {})
    hist[now().date().isoformat()] = sum(c.values())
    for d in sorted(hist)[:-120]:
        del hist[d]
    save(s)
    say("\n| Release | Downloads |\n|---|---:|\n" + "\n".join(f"| {t} | {n} |" for t, n in c.items()) + f"\n| **Total** | **{sum(c.values())}** |\n")
    days = sorted(hist)[-14:]
    say("Last days: " + ", ".join(f"{d[5:]}: {hist[d]}" for d in days))


# ---- Bluesky ----
def facets(text: str) -> list[dict]:
    """Links and hashtags become clickable only with byte positions."""
    out = []
    for m in re.finditer(r"https://[^\s、。）)]+|(?<!\S)#([^\s#、。]+)", text):
        a = len(text[:m.start()].encode("utf-8"))
        f = ({"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)} if m.group(1)
             else {"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)})
        out.append({"index": {"byteStart": a, "byteEnd": a + len(m.group(0).encode("utf-8"))}, "features": [f]})
    return out


def release_post(rels: list[dict], at: dt.datetime) -> dict | None:
    for r in rels:
        t = dt.datetime.fromisoformat(r["published_at"].replace("Z", "+00:00"))
        if dt.timedelta(0) <= at - t < dt.timedelta(days=RELEASE_DAYS):
            v = re.sub(r"^\D*", "", r["tag_name"])
            if r["tag_name"].startswith("limited-"):
                return {"lang": "ja", "url": SITE + "/download", "title": f"【期間限定・全機能無料】Etokoma v{v}", "key": f"v{v}（",
                        "text": f"【Etokoma 公式】期間限定・全機能無料版 v{v}（動画から絵コンテを作る Windows アプリ）を公開しました。2027年1月31日まで、解析・分離・文字起こしも含めて全部無料。登録も不要です。期間中に落とした版は、そのあとも使えます。 #絵コンテ #映像制作"}
            kind = "ベータ版" if r.get("prerelease") else "正式版"
            return {"lang": "ja", "url": SITE + "/download", "title": f"Etokoma v{v}", "key": f"v{v}（",
                    "text": f"【Etokoma 公式】v{v}（{kind}）を公開しました。動画から絵コンテを作る Windows アプリです。変更点とダウンロードはこちら。 #絵コンテ"}
    return None


def choose(posts: list[dict], rels: list[dict], mine: list[dict], at: dt.datetime) -> dict | None:
    """A new release goes first. Otherwise the next unposted item, at least EVERY_DAYS after the last post. Never repeats."""
    texts = [p["text"].replace("Kirikoma", "Etokoma") for p in mine]      # posts made before the rename count as the same text
    r = release_post([x for x in rels if x["published_at"] > min((p["at"] for p in mine), default="9")], at)     # only releases newer than the first post
    if r and not any(r["key"] in t for t in texts):
        return r
    last = max((dt.datetime.fromisoformat(p["at"].replace("Z", "+00:00")) for p in mine), default=None)
    gap = at - last if last else dt.timedelta(days=EVERY_DAYS)
    day = (at + dt.timedelta(hours=9)).date().isoformat()               # dates in posts.json are Japan time
    dated = next((p for p in posts if p.get("from") and p["from"] <= day <= p["until"] and p["text"] not in texts), None)
    if dated and gap >= dt.timedelta(days=DATED_DAYS) - dt.timedelta(hours=3):
        return dated
    if gap < dt.timedelta(days=EVERY_DAYS) - dt.timedelta(hours=3):
        return None
    return next((p for p in posts if not p.get("from") and p["text"] not in texts), None)


def bluesky() -> None:
    who, pw = os.environ.get("BSKY_HANDLE"), os.environ.get("BSKY_APP_PASSWORD")
    if not who or not pw:
        return say("Bluesky: not set up (skipped)")
    ses = http(PDS + "com.atproto.server.createSession", {"identifier": who, "password": pw})
    auth, did = {"Authorization": "Bearer " + ses["accessJwt"]}, ses["did"]
    mine, cur = [], ""
    while True:                                        # read every own post, so nothing is ever repeated
        page = http(PDS + f"com.atproto.repo.listRecords?repo={did}&collection=app.bsky.feed.post&limit=100" + (f"&cursor={cur}" if cur else ""), headers=auth)
        mine += [{"text": r["value"].get("text", ""), "at": r["value"]["createdAt"]} for r in page["records"]]
        cur = page.get("cursor")
        if not cur or not page["records"]:
            break
    set_profile(did, auth)
    p = choose(json.loads((HERE / "posts.json").read_text(encoding="utf-8"))["posts"], releases(), mine, now())
    if not p:
        return say("Bluesky: nothing to post today")
    card = {"uri": p["url"], "title": p["title"], "description": p.get("desc", "Etokoma — kirikoma.pages.dev")}
    img = (HERE / p["image"]).read_bytes() if p.get("image") else http(f"{SITE}/img/og-{p['lang']}.png", raw=True)[1]
    card["thumb"] = http(PDS + "com.atproto.repo.uploadBlob", img, {**auth, "Content-Type": "image/png"})["blob"]
    rec = {"$type": "app.bsky.feed.post", "text": p["text"], "langs": [p["lang"]], "createdAt": now().isoformat().replace("+00:00", "Z"),
           "facets": facets(p["text"]), "embed": {"$type": "app.bsky.embed.external", "external": card}}
    http(PDS + "com.atproto.repo.createRecord", {"repo": did, "collection": "app.bsky.feed.post", "record": rec}, auth)
    say("Bluesky: posted — " + p["text"][:40])


def set_profile(did: str, auth: dict) -> None:
    """Marks the account as automated, as Bluesky's guide for bots recommends. Fills in the name, text and icon only while the name is empty."""
    try:
        cur = http(PDS + f"com.atproto.repo.getRecord?repo={did}&collection=app.bsky.actor.profile&rkey=self", headers=auth)
    except urllib.error.HTTPError as e:
        if e.code != 400:
            raise
        cur = {"value": {"$type": "app.bsky.actor.profile"}}
    v = cur["value"]
    vals = (v.get("labels") or {}).get("values", [])
    bot = any(x.get("val") == "bot" for x in vals)
    if bot and v.get("displayName"):
        return
    if not bot:
        v["labels"] = {"$type": "com.atproto.label.defs#selfLabels", "values": vals + [{"val": "bot"}]}
    if not v.get("displayName"):
        v["displayName"], v["description"] = NAME, v.get("description") or ABOUT
        _, icon = http(SITE + "/icon.png", raw=True)
        v["avatar"] = http(PDS + "com.atproto.repo.uploadBlob", icon, {**auth, "Content-Type": "image/png"})["blob"]
    body = {"repo": did, "collection": "app.bsky.actor.profile", "rkey": "self", "record": v}
    if cur.get("cid"):
        body["swapRecord"] = cur["cid"]
    http(PDS + "com.atproto.repo.putRecord", body, auth)


if __name__ == "__main__":
    jobs = {"indexnow": indexnow, "stats": stats, "bluesky": bluesky}
    if len(sys.argv) != 2 or sys.argv[1] not in jobs:
        raise SystemExit(__doc__)
    try:
        jobs[sys.argv[1]]()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{sys.argv[1]}: HTTP {e.code} from {e.url.split('?')[0]}")      # never print the body or headers
