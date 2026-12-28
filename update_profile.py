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

BG, GREEN, CYAN, FG, DIM = "#0D1117", "#00FF41", "#00D9FF", "#C9D1D9", "#6E7681"

def card(name, width, height, body, title=""):
    os.makedirs("assets", exist_ok=True)
    head = (f'<text x="25" y="36" fill="{GREEN}" font-size="18" font-weight="700">{title}</text>'
            f'<rect x="25" y="46" width="44" height="3" rx="1.5" fill="url(#g)"/>') if title else ""
    with open(f"assets/{name}.svg", "w", encoding="utf-8") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
                f'font-family="Segoe UI,Ubuntu,Helvetica,Arial,sans-serif">'
                f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{GREEN}"/>'
                f'<stop offset="1" stop-color="{CYAN}"/></linearGradient>'
                f'<linearGradient id="a" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{CYAN}" stop-opacity="0.45"/>'
                f'<stop offset="1" stop-color="{CYAN}" stop-opacity="0"/></linearGradient></defs>'
                f'<style>@keyframes in{{from{{opacity:0}}}} .f{{animation:in .9s ease-in}}</style>'
                f'<rect width="{width}" height="{height}" rx="10" fill="{BG}"/><g class="f">{head}{body}</g></svg>')

def text(x, y, s, color=FG, size=13, anchor="start", weight=400):
    return (f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-weight="{weight}" '
            f'text-anchor="{anchor}">{escape(str(s))}</text>')

ICONS = {  # 16x16 line icons
    "pulse": "M1 8h3l2-5 4 10 2-5h3",
    "commit": "M1 8h4M11 8h4M8 5a3 3 0 1 0 0 6a3 3 0 1 0 0-6",
    "pr": "M4 2a2 2 0 1 0 0 4a2 2 0 1 0 0-4M4 6v8M12 14a2 2 0 1 0 0-4a2 2 0 1 0 0 4M12 10V5H8",
    "issue": "M8 1a7 7 0 1 0 0 14a7 7 0 1 0 0-14M8 7a1 1 0 1 0 0 2a1 1 0 1 0 0-2",
    "repo": "M3 2h10v12H4.5A1.5 1.5 0 0 1 3 12.500V2M3 11h10",
    "star": "M8 1l2 4.500 5 .5-3.800 3.300L12.300 14 8 11.400 3.700 14l1.100-4.700L1 6l5-.5z"}

def icon(name, x, y):
    return (f'<path transform="translate({x} {y})" d="{ICONS[name]}" fill="none" stroke="{CYAN}" '
            f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>')

def nice(d):
    return datetime.fromisoformat(d).strftime("%d %b %Y")

def runs(days):
    """(length, start, end) of the current and the longest streak."""
    best, run, cur_run = (0, "", ""), [], []
    dates = sorted(d for d in days if d <= TODAY.isoformat())
    for d in dates:
        run = run + [d] if days[d] else []
        if len(run) > best[0]:
            best = (len(run), run[0], run[-1])
    if dates and not days[dates[-1]]:
        dates = dates[:-1]
    for d in reversed(dates):
        if not days[d]:
            break
        cur_run.insert(0, d)
    cur = (len(cur_run), cur_run[0], cur_run[-1]) if cur_run else (0, "", "")
    return cur, best

def build_cards(me, repos, days, totals):
    total = sum(days.values())
    rows = [("pulse", "Total contributions", total), ("commit", "Commits", totals["commits"]),
            ("pr", "Pull requests", totals["prs"]), ("issue", "Issues", totals["issues"]),
            ("star", "Stars earned", sum(r["stargazerCount"] for r in repos))]
    body = "".join(icon(i, 25, 66 + n * 26) + text(52, 79 + n * 26, k, size=14)
                   + text(262, 79 + n * 26, v, size=14, anchor="end", weight=700)
                   for n, (i, k, v) in enumerate(rows))
    year = sum(1 for d, c in days.items() if c and d > (TODAY - timedelta(days=365)).isoformat() and d <= TODAY.isoformat())
    ring = 2 * 3.14159 * 48
    body += (f'<circle cx="345" cy="116" r="48" fill="none" stroke="#21262D" stroke-width="8"/>'
             f'<circle cx="345" cy="116" r="48" fill="none" stroke="url(#g)" stroke-width="8" stroke-linecap="round" '
             f'stroke-dasharray="{max(1, ring * year / 365):.1f} {ring:.1f}" transform="rotate(-90 345 116)"/>'
             + text(345, 122, year, "#FFFFFF", 24, "middle", 700) + text(345, 186, "active days / year", DIM, 11, "middle"))
    card("stats", 420, 210, body, "GitHub Statistics")

    sizes, colors = {}, {}
    for r in repos:
        for e in r["languages"]["edges"]:
            n = e["node"]["name"]
            sizes[n] = sizes.get(n, 0) + e["size"]
            colors[n] = e["node"]["color"] or "#888888"
    top = sorted(sizes.items(), key=lambda x: -x[1])[:8]
    shown = sum(s for _, s in top) or 1
    body = '<clipPath id="c"><rect x="25" y="68" width="370" height="12" rx="6"/></clipPath><g clip-path="url(#c)">'
    x = 25.0
    for n, s in top:
        w = 370 * s / shown
        body += f'<rect x="{x:.1f}" y="68" width="{w:.1f}" height="12" fill="{colors[n]}"/>'
        x += w
    body += "</g>"
    for i, (n, s) in enumerate(top):
        cx, cy = 30 + (i % 2) * 190, 108 + (i // 2) * 27
        body += (f'<circle cx="{cx}" cy="{cy - 4}" r="5" fill="{colors[n]}"/>' + text(cx + 14, cy, n)
                 + text(cx + 165, cy, f"{s / shown:.1%}", DIM, 12, "end"))
    card("languages", 420, 210, body, "Most Used Languages")

    cur, best = runs(days)
    first = min((d for d, c in days.items() if c), default=TODAY.isoformat())
    span = lambda r: f"{nice(r[1])} - {nice(r[2])}" if r[0] else "-"
    body = ""
    for x, value, label, sub in [(142, total, "Total Contributions", f"{nice(first)} - Present"),
                                 (708, best[0], "Longest Streak", span(best))]:
        body += (text(x, 90, value, CYAN, 36, "middle", 700) + text(x, 124, label, FG, 15, "middle")
                 + text(x, 148, sub, DIM, 12, "middle"))
    body += ('<path d="M283 35v130M567 35v130" stroke="#30363D"/>'
             f'<circle cx="425" cy="76" r="44" fill="none" stroke="url(#g)" stroke-width="6"/>'
             f'<circle cx="425" cy="32" r="15" fill="{BG}"/>'
             f'<path d="M425 18c2 8 11 10 11 19a11 11 0 0 1-22 0c0-5 3-8 5-10 0 4 2 6 4 6 0-6-1-9 2-15z" fill="#FF8C00"/>'
             + text(425, 87, cur[0], "#FFFFFF", 32, "middle", 700) + text(425, 147, "Current Streak", GREEN, 15, "middle", 700)
             + text(425, 170, span(cur), DIM, 12, "middle"))
    card("streak", 850, 190, body)

    last = [(TODAY - timedelta(days=i)).isoformat() for i in range(30, -1, -1)]
    vals = [days.get(d, 0) for d in last]
    peak = max(4, -(-max(vals) // 4) * 4)
    pts = [(60 + i * 25.3, 230 - 160 * v / peak) for i, v in enumerate(vals)]
    body = ""
    for k in range(5):
        y = 230 - 40 * k
        body += f'<path d="M60 {y}H820" stroke="#21262D" stroke-dasharray="3 4"/>' + text(48, y + 4, peak * k // 4, DIM, 11, "end")
    line = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in pts)
    body += (f'<path d="{line} L{pts[-1][0]:.1f} 230 L60 230Z" fill="url(#a)"/>'
             f'<path d="{line}" fill="none" stroke="{CYAN}" stroke-width="2.5" stroke-linejoin="round"/>')
    body += "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#FFFFFF"/>' for x, y in pts)
    body += "".join(text(f"{pts[i][0]:.1f}", 252, datetime.fromisoformat(last[i]).strftime("%d %b"), DIM, 11, "middle")
                    for i in range(0, 31, 5))
    body += text(825, 36, f"{sum(vals)} contributions", DIM, 12, "end")
    card("activity", 850, 270, body, "Contribution Activity")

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
    main()
