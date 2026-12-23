"""Generate local badges; CI checks the last-commit date against Git metadata."""

import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

date = subprocess.check_output(["git", "log", "-1", "--format=%cs"], text=True).strip()
badges = {
    "license": ("license", "MIT + No Claude", "#426b27"),
    "python": ("Python", "3.10+", "#3776ab"),
    "docker": ("Docker", "demo", "#14699b"),
    "prs": ("PRs", "welcome", "#426b27"),
    "last-commit": ("last commit", date, "#426b27"),
    "ruff": ("lint", "ruff", "#426b27"),
}
for name, (label, value, color) in badges.items():
    left = len(label) * 7 + 14
    right = len(value) * 7 + 14
    title = escape(f"{label}: {value}")
    Path(f"docs/images/{name}.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{left + right}" height="20" '
        f'role="img" aria-label="{title}"><title>{title}</title>'
        f'<rect width="{left}" height="20" fill="#555"/>'
        f'<rect x="{left}" width="{right}" height="20" fill="{color}"/>'
        '<g fill="white" text-anchor="middle" font-family="Verdana,sans-serif" font-size="11">'
        f'<text x="{left / 2:g}" y="14">{escape(label)}</text>'
        f'<text x="{left + right / 2:g}" y="14">{escape(value)}</text></g></svg>\n',
        encoding="utf-8",
    )
