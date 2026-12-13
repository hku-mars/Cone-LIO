"""Update the Cone-LIO stats branch using GitHub's daily UTC buckets."""

import csv
import json
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO = "hku-mars/Cone-LIO"
HOME = f"https://github.com/{REPO}"
FIELDS = ("date", "stars", "views", "unique_visitors", "clones", "unique_cloners")


def github(path="", token=""):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Cone-LIO-stats"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"https://api.github.com/repos/{REPO}" + path, headers=headers)
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def collect():
    token = os.getenv("GITHUB_TOKEN", "")
    stats_token = os.getenv("TRAFFIC_TOKEN", "").strip()
    metadata = github(token=token)
    if not stats_token:
        print("::warning::TRAFFIC_TOKEN is missing. Set it under Actions repository secrets.")
        return metadata, None
    try:
        traffic = {key: github(f"/traffic/{key}?per=day", stats_token)
                   for key in ("views", "clones")}
    except HTTPError as error:
        if error.code not in (401, 403, 404):
            raise
        # Classify GitHub's response without logging credentials or the response body.
        message = error.read().lower()
        if error.headers.get("X-RateLimit-Remaining") == "0" or b"rate limit" in message:
            reason = "GitHub rate limit reached. Retry after the rate limit resets."
        elif error.code == 401:
            reason = "TRAFFIC_TOKEN is invalid or expired."
        elif b"single sign-on" in message or b"saml" in message:
            reason = "Organization single sign-on authorization is required."
        elif b"personal access token" in message:
            reason = ("GitHub denied the personal access token. Check organization approval, "
                      "repository selection and Administration read permission.")
        else:
            reason = "Verify TRAFFIC_TOKEN access to Cone-LIO and Administration read permission."
        print(f"::warning::GitHub Traffic returned HTTP {error.code}. {reason}")
        traffic = None
    return metadata, traffic


def update(rows, today, metadata, traffic):
    # Today's star count is a snapshot. Older traffic can be revised by GitHub.
    rows.setdefault(today, {})["stars"] = metadata["stargazers_count"]
    if traffic is None:
        return
    created = date.fromisoformat(metadata["created_at"][:10])
    start = max(created, today - timedelta(days=13))
    for key, unique in (("views", "unique_visitors"), ("clones", "unique_cloners")):
        report = traffic[key]
        if sum(item["count"] for item in report[key]) != report["count"]:
            raise ValueError(f"Incomplete {key} response")
        # GitHub can omit days with no activity. Never erase older archived days.
        for i in range((today - start).days + 1):
            row = rows.setdefault(start + timedelta(days=i), {})
            row.setdefault(key, 0)
            row.setdefault(unique, 0)
        padding = []
        for item in report[key]:
            day = date.fromisoformat(item["timestamp"][:10])
            count, uniques = item["count"], item["uniques"]
            in_range = created <= day <= today
            # A new repository can have zero-filled days outside its lifetime.
            if not in_range and count == uniques == 0:
                padding.append(day)
                continue
            if not in_range or not 0 <= uniques <= count:
                message = (f"Invalid {key} bucket for {day} (count={count}, uniques={uniques}, "
                           f"expected dates {created} through {today})")
                print(f"::error::{message}")
                raise ValueError(message)
            row = rows.setdefault(day, {})
            if day >= start or key not in row:
                row[key], row[unique] = count, uniques
        if padding:
            print(f"::notice::Ignored {len(padding)} empty {key} buckets from {min(padding)} "
                  f"to {max(padding)} outside the repository date range.")


def chart(rows, key, label, color):
    # Cumulative traffic uses daily counts only. Daily uniques cannot be added.
    points, total = [], 0
    for day in sorted(rows):
        if key in rows[day]:
            value = rows[day][key]
            total = value if key == "stars" else total + value
            points.append((day, total))
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 238" width="840" height="238" role="img">',
        f'<title>Cone-LIO · {label}</title>',
        '<style>text{font:14px Arial,sans-serif;fill:#57606a}.bg{fill:#fff}.grid{stroke:#d8dee4}'
        '.head{font-size:18px;font-weight:bold;fill:#1f2328}'
        '@media(prefers-color-scheme:dark){.bg{fill:#0d1117}.grid{stroke:#30363d}'
        'text{fill:#a6aeb8}.head{fill:#f0f6fc}}</style>',
        '<rect class="bg" width="840" height="238" rx="8"/>',
        f'<text class="head" x="22" y="31">{label}</text>',
    ]
    if not points:
        svg.append('<text x="420" y="124" text-anchor="middle">Waiting for GitHub traffic data</text>')
        return "".join(svg) + "</svg>"
    first, last = points[0][0], points[-1][0]
    span = (last - first).days
    top = max(1, max(v for _, v in points))
    scale = 10 ** math.floor(math.log10(top / 4))
    step = max(1, next(n * scale for n in (1, 2, 5, 10) if n * scale >= top / 4))
    ticks = math.ceil(top / step)
    svg.append(f'<text class="head" x="814" y="31" text-anchor="end">{total:,}</text>')
    for k in range(ticks + 1):
        y = 195 - 137 * k / ticks
        svg.append(f'<path class="grid" d="M82 {y:.1f}H810"/>'
                   f'<text x="72" y="{y+5:.1f}" text-anchor="end">{round(k*step):,}</text>')

    def xpos(i):
        return 446 if not span else 82 + 728 * i / span

    intervals = min(5, span)
    for n in range(intervals + 1):
        i = round(span * n / max(intervals, 1))
        day = first + timedelta(days=i)
        x = min(xpos(i), 792)
        svg.append(f'<text x="{x:.1f}" y="224" text-anchor="middle">{day}</text>')
    path = []
    previous = None
    for day, count in points:
        x, y = xpos((day - first).days), 195 - 137 * count / (ticks * step)
        join = previous is not None and (day - previous).days == 1
        path.append(f'{"L" if join else "M"}{x:.1f} {y:.1f}')
        if len(points) <= 30 or not join or day == last:
            svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}"/>')
        previous = day
    svg.append(f'<path d="{" ".join(path)}" stroke="{color}" stroke-width="3" '
               'stroke-linejoin="round" fill="none"/>')
    return "".join(svg) + "</svg>"


def publish(folder, today, metadata, traffic):
    data = folder / "daily.csv"
    rows = {}
    if data.exists():
        with data.open(newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != list(FIELDS):
                raise ValueError("Unexpected statistics CSV columns")
            for record in reader:
                day = date.fromisoformat(record.pop("date"))
                rows[day] = {k: int(v) for k, v in record.items() if v}
    update(rows, today, metadata, traffic)
    with data.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for day in sorted(rows):
            writer.writerow({"date": day, **rows[day]})
    charts = [("stars", "GitHub stars", "#d29922"), ("views", "Cumulative views", "#d34646"),
              ("clones", "Cumulative clones", "#3081ce")]
    for key, label, color in charts:
        (folder / f"{key}.svg").write_text(chart(rows, key, label, color))
    days = sorted(d for d in rows if "views" in rows[d] and "clones" in rows[d])
    lines = ["# Cone-LIO repository statistics", "",
             f"[Project]({HOME}) · [Daily data](daily.csv) · [Workflow]({HOME}/actions/workflows/stats.yml)", "",
             "The README badge counts image requests. The charts below use GitHub repository data.", ""]
    if days:
        lines += [f"Traffic recorded on **{len(days):,} UTC days** from **{days[0]}** to **{days[-1]}**. "
                  "The latest day may be incomplete. Blank entries indicate unavailable data.", ""]
        if traffic is None:
            lines += ["The latest traffic refresh is pending. Previous counts are preserved.", ""]
    else:
        lines += ["GitHub traffic data is pending. No estimates are included.", ""]
    for key, label, _ in charts:
        if key == "stars" or days:
            lines += [f"![{label}]({key}.svg)", ""]
    if days:
        lines += ["## Recent daily activity", "",
                  "| Date (UTC) | Views | Unique visitors | Clones | Unique cloners |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for day in reversed(days[-14:]):
            lines.append(f"| {day} | " + " | ".join(f"{rows[day][k]:,}" for k in FIELDS[2:]) + " |")
        lines += ["", "Visitors and cloners are deduplicated within each day. A returning visitor "
                  "can appear on multiple days.", ""]
    lines += ["Stars are daily snapshots. Views and clones are running totals for recorded days. "
              "All dates use UTC.", ""]
    (folder / "README.md").write_text("\n".join(lines))


if __name__ == "__main__":
    metadata, traffic = collect()
    publish(Path(sys.argv[1]), datetime.now(timezone.utc).date(), metadata, traffic)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"traffic_collected={str(traffic is not None).lower()}", file=output)
