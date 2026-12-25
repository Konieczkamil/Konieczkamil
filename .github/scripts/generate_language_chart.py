import json
import os
import sys
from collections import Counter
from contextlib import closing
from html import escape
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import quote


COLORS = ("#79c0ff", "#56d364", "#d2a8ff", "#e3b341", "#ffa198", "#39c5cf", "#8b949e")
MAX_NAMED_LANGUAGES = len(COLORS) - 1


class ChartError(Exception):
    """An error that can safely be displayed in a public job log."""


def get_json(connection, headers, path, operation):
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise ChartError(f"{operation} failed (HTTP {response.status}).")
        return json.loads(body)
    except (HTTPException, OSError, ValueError) as error:
        raise ChartError(f"{operation} failed. Retry the workflow.") from error


def collect_languages(connection, headers, owner, expected_count):
    repositories = []
    page = 1
    page_size = 100
    while True:
        path = f"/user/repos?visibility=private&affiliation=owner&per_page={page_size}&page={page}"
        batch = get_json(connection, headers, path, "Listing private repositories")
        if not isinstance(batch, list) or len(batch) > page_size:
            raise ChartError("GitHub returned an invalid repository list.")
        for repository in batch:
            name = repository.get("full_name") if isinstance(repository, dict) else None
            if not isinstance(name, str) or name.split("/", 1)[0].casefold() != owner.casefold():
                raise ChartError("The repository list does not belong to the profile owner.")
            if repository.get("private") is not True:
                raise ChartError("GitHub returned a repository outside the private selection.")
            repositories.append(name)
        if len(repositories) > expected_count:
            raise ChartError("The token selection differs from the configured repository count.")
        if len(batch) < page_size:
            break
        page += 1

    if len(repositories) != expected_count:
        raise ChartError("The token selection differs from the configured repository count.")
    if len({name.casefold() for name in repositories}) != expected_count:
        raise ChartError("GitHub returned a duplicate repository.")

    totals = Counter()
    for name in repositories:
        path = f"/repos/{quote(name, safe='/')}/languages"
        stats = get_json(connection, headers, path, "Reading repository language stats")
        if not isinstance(stats, dict) or any(type(size) is not int or size < 0 for size in stats.values()):
            raise ChartError("GitHub returned invalid repository language stats.")
        totals.update(stats)
    if not sum(totals.values()):
        raise ChartError("GitHub returned no measurable language data.")
    return totals


def render_chart(totals):
    total_bytes = sum(totals.values())
    ranked = sorted(((name, size) for name, size in totals.items() if size), key=lambda item: (-item[1], item[0]))
    visible = ranked[:MAX_NAMED_LANGUAGES]
    remaining = sum(size for _, size in ranked[MAX_NAMED_LANGUAGES:])
    if remaining:
        visible.append(("Pozostałe", remaining))

    width = 720
    bar_width = width - 48
    height = 88 + 25 * ((len(visible) + 1) // 2)
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title">',
        '<title id="title">Języki w moich projektach według bajtów kodu</title>',
        f'<rect width="{width}" height="{height}" rx="12" fill="#161b22"/>',
        '<defs>',
        f'<clipPath id="bar"><rect x="24" y="53" width="{bar_width}" height="14" rx="7"/></clipPath>',
        '</defs>',
        '<text x="24" y="35" fill="#e6edf3" font-family="system-ui, sans-serif" font-size="18" font-weight="600">Języki w moich projektach</text>',
        '<g clip-path="url(#bar)">',
    ]
    bar_x = 24
    cumulative = 0
    labels = []
    for index, (name, size) in enumerate(visible):
        cumulative += size
        next_x = round(24 + bar_width * cumulative / total_bytes, 2)
        color = COLORS[index] if index < MAX_NAMED_LANGUAGES else COLORS[-1]
        svg.append(f'<rect x="{bar_x:.2f}" y="53" width="{next_x - bar_x:.2f}" height="14" fill="{color}"/>')
        bar_x = next_x
        label_x = 24 + index % 2 * (width // 2)
        label_y = 94 + index // 2 * 25
        percentage = f"{100 * size / total_bytes:.1f}".replace(".", ",")
        labels.extend((
            f'<circle cx="{label_x + 5}" cy="{label_y - 5}" r="4" fill="{color}"/>',
            f'<text x="{label_x + 17}" y="{label_y}">{escape(name)} {percentage}%</text>',
        ))

    svg.extend(('</g>', '<g fill="#e6edf3" font-family="system-ui, sans-serif" font-size="14">', *labels, '</g>', '</svg>'))
    return "\n".join(svg) + "\n"


def main():
    try:
        token = os.environ.get("LANGUAGE_STATS_TOKEN")
        if not token:
            raise ChartError("Add the LANGUAGE_STATS_TOKEN repository secret to run this workflow.")
        expected = os.environ.get("LANGUAGE_STATS_REPOSITORY_COUNT", "")
        if not expected.isascii() or not expected.isdecimal() or int(expected) < 1:
            raise ChartError("Set the LANGUAGE_STATS_REPOSITORY_COUNT repository secret to a positive integer.")

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "github-profile-language-chart",
            "X-GitHub-Api-Version": "2026-03-10",
        }
        owner = os.environ["PROFILE_OWNER"]
        with closing(HTTPSConnection("api.github.com", timeout=15)) as connection:
            totals = collect_languages(connection, headers, owner, int(expected))
        Path("languages.svg").write_text(render_chart(totals), encoding="utf-8")
    except ChartError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
