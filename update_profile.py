#!/usr/bin/env python3
"""Builds profile cards and a live README block from the GitHub API (stdlib only).
Private repos count towards totals and languages; only those listed in PRIVATE_PROJECTS are named (no links)."""
import base64, json, os, re, urllib.request
from datetime import datetime, timedelta, timezone
from html import escape

TOKEN = os.environ.get("METRICS_TOKEN", "")
# Optional secret: "owner/repo,owner/repo" for repos that are not picked up automatically
EXTRA = [x.strip().lower() for x in os.environ.get("EXTRA_REPOS", "").split(",") if x.strip()]
# Optional secret, one per line: "repo-name | short intro" (intro optional). "*" shows every private repo.
SHOW = {}
for line in os.environ.get("PRIVATE_PROJECTS", "").splitlines():
    key, _, intro = line.partition("|")
    if key.strip():
        SHOW[key.strip().lower()] = intro.strip()
TODAY = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

def gql(query, **variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        json.dumps({"query": query, "variables": variables}).encode(),
        {"Authorization": f"bearer {TOKEN}", "User-Agent": "profile-updater"})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    if out.get("data") is None:
        raise SystemExit("GitHub API error: check the METRICS_TOKEN secret and its scopes.")
    if out.get("errors"):
        print("Warning: some data was not accessible (org approval or SSO may be needed).")
    return out["data"]

REPOS = """query($cursor:String,$me:ID!){viewer{repositories(first:50,after:$cursor,
 affiliations:[OWNER,COLLABORATOR,ORGANIZATION_MEMBER],
 ownerAffiliations:[OWNER,COLLABORATOR,ORGANIZATION_MEMBER]){
 pageInfo{hasNextPage endCursor}
 nodes{name nameWithOwner isPrivate isFork url description homepageUrl pushedAt stargazerCount
  owner{login}
  languages(first:10,orderBy:{field:SIZE,direction:DESC}){edges{size node{name color}}}
  rm:object(expression:"HEAD:README.md"){... on Blob{text}}
  rml:object(expression:"HEAD:readme.md"){... on Blob{text}}
  pkg:object(expression:"HEAD:package.json"){... on Blob{text}}
  req:object(expression:"HEAD:requirements.txt"){... on Blob{text}}
  defaultBranchRef{target{... on Commit{history(author:{id:$me}){totalCount}}}}}}}}"""

def fetch():
    me = gql("query{viewer{id login createdAt followers{totalCount}}}")["viewer"]
    repos, cursor = [], None
    while True:
        page = gql(REPOS, cursor=cursor, me=me["id"])["viewer"]["repositories"]
        repos += [r for r in page["nodes"] if r]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    days, totals = {}, {"commits": 0, "prs": 0, "issues": 0}
    for year in range(int(me["createdAt"][:4]), TODAY.year + 1):
        c = gql("""query($f:DateTime!,$t:DateTime!){viewer{contributionsCollection(from:$f,to:$t){
          totalCommitContributions totalPullRequestContributions totalIssueContributions
          contributionCalendar{weeks{contributionDays{date contributionCount}}}}}}""",
          f=f"{year}-01-01T00:00:00Z", t=f"{year}-12-31T23:59:59Z")["viewer"]["contributionsCollection"]
        totals["commits"] += c["totalCommitContributions"]
        totals["prs"] += c["totalPullRequestContributions"]
        totals["issues"] += c["totalIssueContributions"]
        for w in c["contributionCalendar"]["weeks"]:
            for d in w["contributionDays"]:
                days[d["date"]] = d["contributionCount"]
    return me, repos, days, totals

def listed(r):
    for key in (r["nameWithOwner"].lower(), r["name"].lower()):
        if key in SHOW:
            return SHOW[key]
    return None

def mine(r, login):
    hist = ((r.get("defaultBranchRef") or {}).get("target") or {}).get("history") or {}
    if r["nameWithOwner"].lower() in EXTRA or listed(r) is not None:
        return True
    if r["isFork"]:
        return False
    return r["owner"]["login"] == login or hist.get("totalCount", 0) > 0

def streaks(days):
    dates = sorted(d for d in days if d <= TODAY.isoformat())
    best = run = 0
    for d in dates:
        run = run + 1 if days[d] else 0
        best = max(best, run)
    if dates and not days[dates[-1]]:  # today is not over yet
        dates = dates[:-1]
    cur = 0
    for d in reversed(dates):
        if not days[d]:
            break
        cur += 1
    return cur, best

FRAMEWORKS = {"react": "React", "next": "Next.js", "express": "Express", "tailwindcss": "Tailwind CSS",
              "vite": "Vite", "typescript": "TypeScript", "streamlit": "Streamlit", "flask": "Flask",
              "fastapi": "FastAPI", "django": "Django", "pandas": "Pandas", "google-genai": "Gemini API",
              "ollama": "Ollama"}

def frameworks(repos):
    found = set()
    for r in repos:
        try:
            p = json.loads((r.get("pkg") or {}).get("text") or "{}")
            names = list(p.get("dependencies", {})) + list(p.get("devDependencies", {}))
        except (ValueError, AttributeError):
            names = []
        for line in ((r.get("req") or {}).get("text") or "").splitlines():
            names.append(re.split(r"[<>=~!\[; #]", line.strip())[0])
        found |= {FRAMEWORKS[n.lower()] for n in names if n.lower() in FRAMEWORKS}
    return sorted(found)

def summary(r):
    """First real paragraph of a README, shortened. Used for public repos only."""
    md = ((r.get("rm") or r.get("rml")) or {}).get("text") or ""
    md = re.sub(r"```.*?```|<!--.*?-->", "", md, flags=re.S)
    for block in re.split(r"\n\s*\n|\n(?=#)", md):
        lines = [x.strip() for x in block.splitlines() if x.strip() and not x.lstrip().startswith("#")]
        if not lines or lines[0].startswith(("<", "!", "[!", "|", ">", "-", "*", "---", "Built by", "**Built")):
            continue
        t = " ".join(lines)
        t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
        t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
        t = " ".join(re.sub(r"<[^>]+>|[*`]", "", t).split())
        if len(t) < 30:
            continue
        t = re.split(r"(?<=[.!?])\s", t)[0]
        return t if len(t) <= 170 else t[:170].rsplit(" ", 1)[0] + "…"
    return ""

def card(name, width, height, title, body):
    os.makedirs("assets", exist_ok=True)
    with open(f"assets/{name}.svg", "w", encoding="utf-8") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                f'viewBox="0 0 {width} {height}" font-family="Fira Code,Consolas,monospace">'
                f'<defs><linearGradient id="g" x1="0" x2="1"><stop offset="0" stop-color="#00FF41"/>'
                f'<stop offset="1" stop-color="#00D9FF"/></linearGradient></defs>'
                f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="12" fill="#0D1117" stroke="url(#g)" stroke-width="1.5"/>'
                f'<circle cx="22" cy="24" r="5" fill="#FF5F56"/><circle cx="38" cy="24" r="5" fill="#FFBD2E"/>'
                f'<circle cx="54" cy="24" r="5" fill="#27C93F"/>'
                f'<text x="72" y="29" fill="#00FF41" font-size="14" font-weight="bold">{title}</text>'
                f'<rect x="16" y="42" width="{width - 32}" height="1" fill="url(#g)" opacity="0.5"/>{body}</svg>')

def text(x, y, s, color="#C9D1D9", size=13, anchor="start"):
    return f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" text-anchor="{anchor}">{escape(str(s))}</text>'

def build_cards(me, repos, days, totals):
    cur, best = streaks(days)
    rows = [("Total contributions", sum(days.values())), ("Commits", totals["commits"]),
            ("Pull requests", totals["prs"]), ("Issues", totals["issues"]),
            ("Repositories", len(repos)), ("Stars", sum(r["stargazerCount"] for r in repos))]
    card("stats", 420, 220, "GitHub Stats", "".join(
        text(20, 68 + i * 26, k) + text(400, 68 + i * 26, v, "#00D9FF", anchor="end")
        for i, (k, v) in enumerate(rows)))

    sizes, colors = {}, {}
    for r in repos:
        for e in r["languages"]["edges"]:
            n = e["node"]["name"]
            sizes[n] = sizes.get(n, 0) + e["size"]
            colors[n] = e["node"]["color"] or "#888888"
    total = sum(sizes.values()) or 1
    body = ""
    for i, (n, s) in enumerate(sorted(sizes.items(), key=lambda x: -x[1])[:6]):
        y = 68 + i * 26
        body += (text(20, y, n) + f'<rect x="140" y="{y - 9}" width="{max(3, 190 * s / total):.1f}" '
                 f'height="9" rx="4" fill="{colors[n]}"/>' + text(400, y, f"{s / total:.1%}", anchor="end"))
    card("languages", 420, 220, "Languages Used", body)

    body = ""
    for x, value, label in [(150, sum(days.values()), "Total"), (425, cur, "Current streak"),
                            (700, best, "Longest streak")]:
        body += text(x, 104, value, "#00D9FF", 34, "middle") + text(x, 136, label, anchor="middle")
    card("streak", 850, 160, "Contribution Streak", body)

    last = [(TODAY - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
    peak = max([days.get(d, 0) for d in last] + [1])
    pts = " ".join(f"{30 + i * 27.2:.1f},{180 - 110 * days.get(d, 0) / peak:.1f}" for i, d in enumerate(last))
    card("activity", 850, 210, "Last 30 Days",
         f'<polyline points="{pts}" fill="none" stroke="#00D9FF" stroke-width="2"/>'
         + text(30, 200, last[0]) + text(820, 200, last[-1], anchor="end")
         + text(830, 29, f"peak: {peak}/day", anchor="end"))

def build_block(repos):
    public = sorted((r for r in repos if not r["isPrivate"]), key=lambda r: r["pushedAt"] or "", reverse=True)
    private = sum(r["isPrivate"] for r in repos)
    def img(name, alt, width):
        return f'  <img src="./assets/{name}.svg" alt="{alt}" width="{width}"/>'
    badges = " ".join(
        f'<img src="https://img.shields.io/badge/{f.replace(" ", "_")}-0D1117?style=for-the-badge&logoColor=00FF41" alt="{f}"/>'
        for f in frameworks(repos))
    out = ["## 📈 GitHub Activity", "", '<p align="center">',
           img("stats", "GitHub stats", "49%"), img("languages", "Languages used", "49%"), "</p>", "",
           '<p align="center">', img("streak", "Contribution streak", "99%"), "</p>", "",
           '<p align="center">', img("activity", "Last 30 days", "99%"), "</p>", "",
           "### 🧩 Frameworks detected in my work", "",
           f'<p align="center">{badges}</p>' if badges else "_None detected yet_", "",
           "### 🕒 Recently updated public projects", "", "<table>"]
    shown = [r for r in public if r["name"].lower() != r["owner"]["login"].lower()]
    for i in range(0, len(shown), 2):
        if i == 6:
            out += ["</table>", "", f"<details><summary><b>More projects ({len(shown) - 6})</b></summary>", "", "<table>"]
        out.append("<tr>")
        for r in shown[i:i + 2]:
            desc = escape(" ".join((r["description"] or summary(r)).split()))
            stack = " · ".join(frameworks([r]) or [e["node"]["name"] for e in r["languages"]["edges"][:3]])
            home = r["homepageUrl"] or ""
            live = f' · <a href="{escape(home)}">🚀 Live</a>' if home.startswith("https://") else ""
            out.append(f'<td width="50%" valign="top"><b>📁 {escape(r["name"])}</b><br/>'
                       + (f"{desc}<br/>" if desc else "")
                       + f'<sub>{escape(stack)}</sub><br/><a href="{r["url"]}">Repository</a>{live}</td>')
        out.append("</tr>")
    out.append("</table>")
    if len(shown) > 6:
        out += ["", "</details>"]
    named = []
    for r in repos:
        intro = listed(r)
        if r["isPrivate"] and (intro is not None or "*" in SHOW):
            stack = ", ".join(frameworks([r]))
            intro = intro or r["description"] or (f"Built with {stack}" if stack else "Private project")
            named.append(f"- **{escape(r['name'])}**: {escape(' '.join(intro.split()))}")
    if named:
        out += ["", "### 🔒 Private projects", ""] + named
    if private > len(named):
        out += ["", f"🔒 Plus {private - len(named)} other private project(s)."]
    out += ["", f"<sub>Auto-updated on {TODAY:%d %b %Y}</sub>"]
    return "<!--AUTO:START-->\n" + "\n".join(out) + "\n<!--AUTO:END-->"

def patch_readme(block):
    with open("README.md", encoding="utf-8") as f:
        readme = f.read()
    marked = r"<!--AUTO:START-->.*?<!--AUTO:END-->"
    old_section = r"## 📈 GitHub Activity.*?(?=\n---)"
    for pattern in (marked, old_section):
        readme, n = re.subn(pattern, lambda m: block, readme, count=1, flags=re.S)
        if n:
            break
    else:
        readme += "\n\n" + block + "\n"
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(readme)

def main():
    if not TOKEN:
        raise SystemExit("METRICS_TOKEN is not set.")
    me, repos, days, totals = fetch()
    repos = [r for r in repos if mine(r, me["login"])]
    build_cards(me, repos, days, totals)
    build_block_text = build_block(repos)
    patch_readme(build_block_text)
    print("Profile updated.")

if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Builds profile cards and a live README block from the GitHub API (stdlib only).
Private repos count towards totals and languages; only those listed in PRIVATE_PROJECTS are named (no links)."""
import base64, json, os, re, urllib.request
from datetime import datetime, timedelta, timezone
from html import escape

TOKEN = os.environ.get("METRICS_TOKEN", "")
# Optional secret: "owner/repo,owner/repo" for repos that are not picked up automatically
EXTRA = [x.strip().lower() for x in os.environ.get("EXTRA_REPOS", "").split(",") if x.strip()]
# Optional secret, one per line: "repo-name | short intro" (intro optional). "*" shows every private repo.
SHOW = {}
for line in os.environ.get("PRIVATE_PROJECTS", "").splitlines():
    key, _, intro = line.partition("|")
    if key.strip():
        SHOW[key.strip().lower()] = intro.strip()
TODAY = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

def gql(query, **variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        json.dumps({"query": query, "variables": variables}).encode(),
        {"Authorization": f"bearer {TOKEN}", "User-Agent": "profile-updater"})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    if out.get("data") is None:
        raise SystemExit("GitHub API error: check the METRICS_TOKEN secret and its scopes.")
    if out.get("errors"):
        print("Warning: some data was not accessible (org approval or SSO may be needed).")
    return out["data"]

REPOS = """query($cursor:String,$me:ID!){viewer{repositories(first:50,after:$cursor,
 affiliations:[OWNER,COLLABORATOR,ORGANIZATION_MEMBER],
 ownerAffiliations:[OWNER,COLLABORATOR,ORGANIZATION_MEMBER]){
 pageInfo{hasNextPage endCursor}
 nodes{name nameWithOwner isPrivate isFork url description homepageUrl pushedAt stargazerCount
  owner{login}
  languages(first:10,orderBy:{field:SIZE,direction:DESC}){edges{size node{name color}}}
  pkg:object(expression:"HEAD:package.json"){... on Blob{text}}
  req:object(expression:"HEAD:requirements.txt"){... on Blob{text}}
  defaultBranchRef{target{... on Commit{history(author:{id:$me}){totalCount}}}}}}}}"""

def fetch():
    me = gql("query{viewer{id login createdAt followers{totalCount}}}")["viewer"]
    repos, cursor = [], None
    while True:
        page = gql(REPOS, cursor=cursor, me=me["id"])["viewer"]["repositories"]
        repos += [r for r in page["nodes"] if r]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    days, totals = {}, {"commits": 0, "prs": 0, "issues": 0}
    for year in range(int(me["createdAt"][:4]), TODAY.year + 1):
        c = gql("""query($f:DateTime!,$t:DateTime!){viewer{contributionsCollection(from:$f,to:$t){
          totalCommitContributions totalPullRequestContributions totalIssueContributions
          contributionCalendar{weeks{contributionDays{date contributionCount}}}}}}""",
          f=f"{year}-01-01T00:00:00Z", t=f"{year}-12-31T23:59:59Z")["viewer"]["contributionsCollection"]
        totals["commits"] += c["totalCommitContributions"]
        totals["prs"] += c["totalPullRequestContributions"]
        totals["issues"] += c["totalIssueContributions"]
        for w in c["contributionCalendar"]["weeks"]:
            for d in w["contributionDays"]:
                days[d["date"]] = d["contributionCount"]
    return me, repos, days, totals

def listed(r):
    for key in (r["nameWithOwner"].lower(), r["name"].lower()):
        if key in SHOW:
            return SHOW[key]
    return None

def mine(r, login):
    hist = ((r.get("defaultBranchRef") or {}).get("target") or {}).get("history") or {}
    if r["nameWithOwner"].lower() in EXTRA or listed(r) is not None:
        return True
    if r["isFork"]:
        return False
    return r["owner"]["login"] == login or hist.get("totalCount", 0) > 0

def streaks(days):
    dates = sorted(d for d in days if d <= TODAY.isoformat())
    best = run = 0
    for d in dates:
        run = run + 1 if days[d] else 0
        best = max(best, run)
    if dates and not days[dates[-1]]:  # today is not over yet
        dates = dates[:-1]
    cur = 0
    for d in reversed(dates):
        if not days[d]:
            break
        cur += 1
    return cur, best

FRAMEWORKS = {"react": "React", "next": "Next.js", "express": "Express", "tailwindcss": "Tailwind CSS",
              "vite": "Vite", "typescript": "TypeScript", "streamlit": "Streamlit", "flask": "Flask",
              "fastapi": "FastAPI", "django": "Django", "pandas": "Pandas", "google-genai": "Gemini API",
              "ollama": "Ollama"}

def frameworks(repos):
    found = set()
    for r in repos:
        try:
            p = json.loads((r.get("pkg") or {}).get("text") or "{}")
            names = list(p.get("dependencies", {})) + list(p.get("devDependencies", {}))
        except (ValueError, AttributeError):
            names = []
        for line in ((r.get("req") or {}).get("text") or "").splitlines():
            names.append(re.split(r"[<>=~!\[; #]", line.strip())[0])
        found |= {FRAMEWORKS[n.lower()] for n in names if n.lower() in FRAMEWORKS}
    return sorted(found)

def card(name, width, height, title, body):
    os.makedirs("assets", exist_ok=True)
    with open(f"assets/{name}.svg", "w", encoding="utf-8") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                f'viewBox="0 0 {width} {height}" font-family="Segoe UI,Ubuntu,sans-serif">'
                f'<rect width="100%" height="100%" rx="8" fill="#0D1117"/>'
                f'<text x="20" y="30" fill="#00FF41" font-size="16" font-weight="bold">{title}</text>{body}</svg>')

def text(x, y, s, color="#C9D1D9", size=13, anchor="start"):
    return f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" text-anchor="{anchor}">{escape(str(s))}</text>'

def build_cards(me, repos, days, totals):
    cur, best = streaks(days)
    rows = [("Total contributions", sum(days.values())), ("Commits", totals["commits"]),
            ("Pull requests", totals["prs"]), ("Issues", totals["issues"]),
            ("Repositories", len(repos)), ("Stars", sum(r["stargazerCount"] for r in repos))]
    card("stats", 400, 200, "GitHub Stats", "".join(
        text(20, 60 + i * 24, k) + text(380, 60 + i * 24, v, "#00D9FF", anchor="end")
        for i, (k, v) in enumerate(rows)))

    sizes, colors = {}, {}
    for r in repos:
        for e in r["languages"]["edges"]:
            n = e["node"]["name"]
            sizes[n] = sizes.get(n, 0) + e["size"]
            colors[n] = e["node"]["color"] or "#888888"
    total = sum(sizes.values()) or 1
    body = ""
    for i, (n, s) in enumerate(sorted(sizes.items(), key=lambda x: -x[1])[:6]):
        y = 58 + i * 24
        body += (text(20, y, n) + f'<rect x="140" y="{y - 9}" width="{max(3, 190 * s / total):.1f}" '
                 f'height="9" rx="4" fill="{colors[n]}"/>' + text(380, y, f"{s / total:.1%}", anchor="end"))
    card("languages", 400, 200, "Languages Used", body)

    body = ""
    for x, value, label in [(135, sum(days.values()), "Total"), (400, cur, "Current streak"),
                            (665, best, "Longest streak")]:
        body += text(x, 80, value, "#00D9FF", 34, "middle") + text(x, 108, label, anchor="middle")
    card("streak", 800, 130, "Contribution Streak", body)

    last = [(TODAY - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
    peak = max([days.get(d, 0) for d in last] + [1])
    pts = " ".join(f"{30 + i * 25.5:.1f},{160 - 100 * days.get(d, 0) / peak:.1f}" for i, d in enumerate(last))
    card("activity", 800, 190, "Last 30 Days",
         f'<polyline points="{pts}" fill="none" stroke="#00D9FF" stroke-width="2"/>'
         + text(30, 180, last[0]) + text(770, 180, last[-1], anchor="end")
         + text(770, 30, f"peak: {peak}/day", anchor="end"))

def build_block(repos):
    public = sorted((r for r in repos if not r["isPrivate"]), key=lambda r: r["pushedAt"] or "", reverse=True)
    private = sum(r["isPrivate"] for r in repos)
    out = ["## 📈 GitHub Activity", "", '<p align="center">',
           '  <img src="./assets/stats.svg" alt="GitHub stats"/>',
           '  <img src="./assets/languages.svg" alt="Languages used"/>',
           '  <img src="./assets/streak.svg" alt="Contribution streak"/>',
           '  <img src="./assets/activity.svg" alt="Last 30 days"/>', "</p>", "",
           "### 🧩 Frameworks detected in my work", "",
           " ".join(f"`{f}`" for f in frameworks(repos)) or "_None detected yet_", "",
           "### 🕒 Recently updated public projects", ""]
    for r in [r for r in public if r["name"].lower() != r["owner"]["login"].lower()][:6]:
        desc = escape(" ".join((r["description"] or "No description yet").split()))
        home = r["homepageUrl"] or ""
        live = f" · [Live]({home})" if home.startswith("https://") else ""
        out.append(f"- [{r['name']}]({r['url']}){live}: {desc}")
    named = []
    for r in repos:
        intro = listed(r)
        if r["isPrivate"] and (intro is not None or "*" in SHOW):
            stack = ", ".join(frameworks([r]))
            intro = intro or r["description"] or (f"Built with {stack}" if stack else "Private project")
            named.append(f"- **{escape(r['name'])}**: {escape(' '.join(intro.split()))}")
    if named:
        out += ["", "### 🔒 Private projects", ""] + named
    if private > len(named):
        out += ["", f"🔒 Plus {private - len(named)} other private project(s)."]
    out += ["", f"<sub>Auto-updated on {TODAY:%d %b %Y}</sub>"]
    return "<!--AUTO:START-->\n" + "\n".join(out) + "\n<!--AUTO:END-->"

def patch_readme(block):
    with open("README.md", encoding="utf-8") as f:
        readme = f.read()
    marked = r"<!--AUTO:START-->.*?<!--AUTO:END-->"
    old_section = r"## 📈 GitHub Activity.*?(?=\n---)"
    for pattern in (marked, old_section):
        readme, n = re.subn(pattern, lambda m: block, readme, count=1, flags=re.S)
        if n:
            break
    else:
        readme += "\n\n" + block + "\n"
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(readme)

def main():
    if not TOKEN:
        raise SystemExit("METRICS_TOKEN is not set.")
    me, repos, days, totals = fetch()
    repos = [r for r in repos if mine(r, me["login"])]
    build_cards(me, repos, days, totals)
    build_block_text = build_block(repos)
    patch_readme(build_block_text)
    print("Profile updated.")

if __name__ == "__main__":
    main()
