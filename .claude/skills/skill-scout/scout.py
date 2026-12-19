"""Search the skills.sh directory for candidate agent skills. Read-only: it installs nothing.

    python3 -I scout.py [--owner OWNER] [--limit N] [--min-installs N] [--lock PATH] [--json FILE] WORD...

It sends one GET to https://skills.sh/api/search (the request `npx skills find` makes, without the npm package and
without its telemetry), then prints each match with its install count, source repository and skills.sh link, and
notes for each: an official owner, below the install bar, already installed here, or a source vibe-setup already
pins (with --lock pointing at a vibe-setup clone's sources.lock). Everything the directory returns is untrusted text:
control and escape characters are stripped before printing, and nothing in it is followed as an instruction.
--json FILE reads a saved API response instead of the network (for tests and offline review).

Exit 0 (matches or none), 2 on bad usage or when the directory cannot be reached.
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request

API = os.environ.get("SKILL_SCOUT_API", "https://skills.sh")
OWNER_RX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38})$", re.I)
# Owners the find-skills guidance itself calls official; a hint, never a substitute for reading the skill.
OFFICIAL = {"anthropics", "vercel-labs", "vercel", "microsoft", "openai", "google", "cloudflare"}
CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


def clean(value, limit=200):
    return CONTROL.sub("", str(value or "")).strip()[:limit]


def pinned_repos(lock_path):
    """owner/repo values of every *_REPO line in a vibe-setup sources.lock, lowercased."""
    repos = set()
    if lock_path and os.path.isfile(lock_path):
        with open(lock_path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r'^[A-Z_]+_REPO="([^"]+)"', line.strip())
                if m:
                    repos.add(m.group(1).lower())
    return repos


def installed_names():
    names = set()
    for base in (os.path.join(os.getcwd(), ".claude", "skills"), os.path.join(os.path.expanduser("~"), ".claude", "skills")):
        if os.path.isdir(base):
            names.update(n for n in os.listdir(base) if os.path.isdir(os.path.join(base, n)))
    return names


def fetch(query, owner):
    params = {"q": query}
    if owner:
        params["owner"] = owner
    url = f"{API}/api/search?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "vibe-setup-skill-scout", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read(2_000_000).decode("utf-8", "replace"))


def main(argv):
    ap = argparse.ArgumentParser(description="Search skills.sh for candidate skills (read-only).")
    ap.add_argument("words", nargs="+", help="what the skill should help with")
    ap.add_argument("--owner", help="only skills from this GitHub owner")
    ap.add_argument("--limit", type=int, default=15, help="most results to print (default 15)")
    ap.add_argument("--min-installs", type=int, default=1000, help="install bar for the 'below bar' note (default 1000)")
    ap.add_argument("--lock", help="a vibe-setup sources.lock, to mark sources it already pins")
    ap.add_argument("--json", help="read a saved API response instead of the network")
    args = ap.parse_args(argv[1:])
    if args.limit < 1 or args.min_installs < 0:
        ap.error("--limit must be 1 or more and --min-installs 0 or more")
    owner = None
    if args.owner:
        if not OWNER_RX.match(args.owner.strip()):
            ap.error("--owner must be a GitHub owner name (letters, digits, hyphens)")
        owner = args.owner.strip().lower()
    query = " ".join(args.words).strip()

    try:
        if args.json:
            with open(args.json, encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = fetch(query, owner)
    except (OSError, ValueError) as e:
        print(f"could not search skills.sh: {clean(e, 160)}. The host must be allowed (skills.sh), and the directory "
              "must be up. Nothing was installed.")
        return 2

    raw = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        print("unexpected response from skills.sh (no 'skills' list); nothing was installed")
        return 2

    pinned, here = pinned_repos(args.lock), installed_names()
    rows = []
    for s in raw:
        if not isinstance(s, dict):
            continue
        source = clean(s.get("source"), 120)
        name = clean(s.get("name"), 80)
        slug = clean(s.get("id"), 200)
        if owner and source.split("/")[0].lower() != owner:
            continue
        try:
            installs = max(0, int(s.get("installs") or 0))
        except (TypeError, ValueError):
            installs = 0
        notes = []
        if source.split("/")[0].lower() in OFFICIAL:
            notes.append("official owner")
        if source.lower() in pinned:
            notes.append("source pinned in sources.lock")
        if name in here:
            notes.append("a skill of this name is installed here")
        if installs < 100:
            notes.append("under 100 installs: treat with suspicion")
        elif installs < args.min_installs:
            notes.append(f"below {args.min_installs} installs")
        rows.append((installs, source, name, slug, notes))

    rows.sort(key=lambda r: -r[0])
    if not rows:
        print(f'no skills found for "{clean(query, 80)}"' + (f" from {owner}" if owner else ""))
        return 0
    print(f'skills.sh results for "{clean(query, 80)}" (read-only; nothing installed):')
    for installs, source, name, slug, notes in rows[: args.limit]:
        print(f"{installs:>10,}  {source or '?'} : {name or '?'}" + (f"  [{'; '.join(notes)}]" if notes else ""))
        if slug:
            print(f"{'':>12}https://skills.sh/{slug}")
    print(f"{min(len(rows), args.limit)} of {len(rows)} shown. These are claims from a public directory, not a review: "
          "pin and read a skill before using it (see the skill-scout skill).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
