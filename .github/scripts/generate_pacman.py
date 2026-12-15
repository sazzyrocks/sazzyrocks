#!/usr/bin/env python3
"""Generate stall-free animated Pac-Man contribution graph SVGs (dark & light)."""

from __future__ import annotations

import json
import math
import os
import sys
import urllib.request
from collections import deque
from datetime import date
from pathlib import Path

CELL_SIZE = 12
CELL_GAP = 3
STEP = CELL_SIZE + CELL_GAP
PAD_X = 16
PAD_TOP = 26
PAD_BOTTOM = 16
FPS = 6

THEMES = {
    "dark": {
        "bg": "#0D1117",
        "border": "#1E293B",
        "text": "#94A3B8",
        "levels": ["#161B22", "#1E3A5F", "#1D4ED8", "#3B82F6", "#60A5FA"],
        "pacman": "#FACC15",
        "eye": "#0D1117",
        "scared": "#2563EB",
    },
    "light": {
        "bg": "#FFFFFF",
        "border": "#E2E8F0",
        "text": "#475569",
        "levels": ["#EBEDF0", "#DBEAFE", "#93C5FD", "#3B82F6", "#1D4ED8"],
        "pacman": "#EAB308",
        "eye": "#0F172A",
        "scared": "#1D4ED8",
    },
}

GHOSTS = [
    {"name": "blinky", "color": "#EF4444", "sx": 48, "sy": 0},
    {"name": "pinky", "color": "#F472B6", "sx": 46, "sy": 6},
    {"name": "inky", "color": "#38BDF8", "sx": 26, "sy": 0},
    {"name": "clyde", "color": "#FB923C", "sx": 24, "sy": 6},
]

DIRS = [(1, 0, "right"), (-1, 0, "left"), (0, 1, "down"), (0, -1, "up")]


def fetch_contributions(username: str, token: str | None) -> tuple[list[list[dict]], list[tuple[int, str]]]:
    """Fetch 52-week GitHub contribution grid via GraphQL (with public JSON fallback)."""
    if token:
        query = """
        query($login: String!) {
          user(login: $login) {
            contributionsCollection {
              contributionCalendar {
                weeks {
                  contributionDays {
                    contributionCount
                    contributionLevel
                    date
                  }
                }
              }
            }
          }
        }
        """
        level_map = {
            "NONE": 0,
            "FIRST_QUARTILE": 1,
            "SECOND_QUARTILE": 2,
            "THIRD_QUARTILE": 3,
            "FOURTH_QUARTILE": 4,
        }
        req = urllib.request.Request(
            "https://api.github.com/graphql",
            data=json.dumps({"query": query, "variables": {"login": username}}).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "sazzyrocks-pacman-generator",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode())
        weeks = payload["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
        grid: list[list[dict]] = []
        for week in weeks:
            col = []
            for day in week["contributionDays"]:
                col.append({
                    "count": day["contributionCount"],
                    "level": level_map.get(day["contributionLevel"], 0),
                    "date": day["date"],
                })
            while len(col) < 7:
                col.append({"count": 0, "level": 0, "date": ""})
            grid.append(col)
    else:
        url = f"https://github-contributions-api.jogruber.de/v4/{username}?y=last"
        req = urllib.request.Request(url, headers={"User-Agent": "sazzyrocks-pacman-generator"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode())
        days = payload["contributions"]
        grid = []
        if days:
            first_wd = (date.fromisoformat(days[0]["date"]).weekday() + 1) % 7  # Sun=0..Sat=6
            padded = ([{"count": 0, "level": 0, "date": ""}] * first_wd) + [
                {"count": d["count"], "level": d["level"], "date": d["date"]} for d in days
            ]
            for i in range(0, len(padded), 7):
                col = padded[i : i + 7]
                while len(col) < 7:
                    col.append({"count": 0, "level": 0, "date": ""})
                grid.append(col)

    months: list[tuple[int, str]] = []
    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    last_m = None
    for x, col in enumerate(grid):
        for cell in col:
            if cell["date"]:
                m = int(cell["date"].split("-")[1])
                if m != last_m:
                    if not months or (x - months[-1][0]) >= 3:
                        months.append((x, month_names[m - 1]))
                    last_m = m
                break
    return grid, months


def bfs_next_step(
    start: tuple[int, int],
    remaining: set[tuple[int, int]],
    width: int,
    height: int,
    avoid: set[tuple[int, int]],
    recent: deque[tuple[int, int]],
) -> tuple[int, int, str] | None:
    """BFS to the nearest remaining food cell, avoiding ghosts unless blocked."""
    for use_avoid in (True, False):
        q = deque([(start, None, None)])
        visited = {start}
        while q:
            (cx, cy), first_step, first_dir = q.popleft()
            if (cx, cy) in remaining and first_step is not None:
                return first_step[0], first_step[1], first_dir

            # Prefer unvisited cells not in recent oscillation window
            candidates = []
            for dx, dy, dname in DIRS:
                nx, ny = cx + dx, cy + dy
                if 0 <= nx < width and 0 <= ny < height and (nx, ny) not in visited:
                    if use_avoid and (nx, ny) in avoid and (nx, ny) not in remaining:
                        continue
                    penalty = 1 if (first_step is None and (nx, ny) in recent) else 0
                    candidates.append((penalty, nx, ny, dname))
            candidates.sort(key=lambda item: item[0])

            for _, nx, ny, dname in candidates:
                visited.add((nx, ny))
                step = (nx, ny) if first_step is None else first_step
                d = dname if first_dir is None else first_dir
                q.append(((nx, ny), step, d))
    return None


def move_ghost(
    gx: int,
    gy: int,
    px: int,
    py: int,
    width: int,
    height: int,
    scared: bool,
    step_idx: int,
    ghost_idx: int,
) -> tuple[int, int]:
    """Deterministic, non-blocking ghost patrol/chase movement."""
    if step_idx % 2 == 1 and scared:
        return gx, gy  # scared ghosts move at half speed
    best = (gx, gy)
    best_score = -1e9 if scared else 1e9
    for idx, (dx, dy, _) in enumerate(DIRS):
        nx, ny = gx + dx, gy + dy
        if 0 <= nx < width and 0 <= ny < height:
            dist = abs(nx - px) + abs(ny - py)
            # Small deterministic tie-breaker so ghosts spread smoothly
            jitter = ((step_idx + ghost_idx + idx) % 4) * 0.05
            score = dist + jitter
            if scared:
                if score > best_score:
                    best_score = score
                    best = (nx, ny)
            else:
                if score < best_score:
                    best_score = score
                    best = (nx, ny)
    return best


def simulate(grid: list[list[dict]]) -> dict:
    """Simulate full sweep until every active contribution square is eaten."""
    width = len(grid)
    height = 7
    remaining = {(x, y) for x in range(width) for y in range(height) if grid[x][y]["level"] > 0}
    total_food = len(remaining)

    px, py = 0, 3
    pdir = "right"
    if (px, py) in remaining:
        remaining.remove((px, py))

    ghosts = [{"x": min(g["sx"], width - 1), "y": g["sy"], "color": g["color"]} for g in GHOSTS]
    recent: deque[tuple[int, int]] = deque(maxlen=4)
    recent.append((px, py))

    pac_frames: list[tuple[int, int, str]] = [(px, py, pdir)]
    ghost_frames: list[list[tuple[int, int, bool]]] = [
        [(g["x"], g["y"], False) for g in ghosts]
    ]
    eaten_at: dict[tuple[int, int], int] = {}
    if grid[px][py]["level"] > 0:
        eaten_at[(px, py)] = 0

    power_left = 0
    max_steps = max(400, total_food * 4 + 40)

    for step in range(1, max_steps):
        if not remaining:
            break

        # Avoid exact ghost cells + adjacent cells only when not powered up
        avoid: set[tuple[int, int]] = set()
        if power_left == 0:
            for g in ghosts:
                avoid.add((g["x"], g["y"]))
                for dx, dy, _ in DIRS:
                    avoid.add((g["x"] + dx, g["y"] + dy))

        nxt = bfs_next_step((px, py), remaining, width, height, avoid, recent)
        if nxt is None:
            # Fallback: pure shortest path ignoring ghosts so Pac-Man never stalls
            nxt = bfs_next_step((px, py), remaining, width, height, set(), deque())
        if nxt is None:
            break

        px, py, pdir = nxt
        recent.append((px, py))

        if (px, py) in remaining:
            remaining.remove((px, py))
            eaten_at[(px, py)] = step
            if grid[px][py]["level"] == 4:
                power_left = 10

        scared = power_left > 0
        if power_left > 0:
            power_left -= 1

        # Move ghosts every 2nd step so Pac-Man cleanly outruns and sweeps smoothly
        if step % 2 == 0:
            for gi, g in enumerate(ghosts):
                gx, gy = move_ghost(g["x"], g["y"], px, py, width, height, scared, step, gi)
                g["x"], g["y"] = gx, gy

        pac_frames.append((px, py, pdir))
        ghost_frames.append([(g["x"], g["y"], scared) for g in ghosts])

    # Hold final cleared frame briefly before loop restarts
    for _ in range(6):
        pac_frames.append(pac_frames[-1])
        ghost_frames.append(ghost_frames[-1])

    return {
        "pac_frames": pac_frames,
        "ghost_frames": ghost_frames,
        "eaten_at": eaten_at,
        "remaining_count": len(remaining),
        "total_food": total_food,
    }


def build_svg(grid: list[list[dict]], months: list[tuple[int, str]], sim: dict, theme_name: str) -> str:
    """Render compact, smooth SMIL-animated Pac-Man SVG."""
    theme = THEMES[theme_name]
    width_cols = len(grid)
    svg_w = PAD_X * 2 + width_cols * STEP - CELL_GAP
    svg_h = PAD_TOP + 7 * STEP - CELL_GAP + PAD_BOTTOM

    pac_frames = sim["pac_frames"]
    ghost_frames = sim["ghost_frames"]
    eaten_at = sim["eaten_at"]
    n_frames = len(pac_frames)
    dur_s = round(n_frames / FPS, 2)
    key_times = ";".join(f"{i / (n_frames - 1):.4f}" for i in range(n_frames))

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {svg_w} {svg_h}" width="{svg_w}" height="{svg_h}" fill="none" role="img" aria-label="Animated Pac-Man eating GitHub contributions">',
        f'  <rect width="{svg_w}" height="{svg_h}" rx="10" fill="{theme["bg"]}" stroke="{theme["border"]}" stroke-width="1" />',
    ]

    # Month labels
    for col_x, label in months:
        lx = PAD_X + col_x * STEP
        parts.append(
            f'  <text x="{lx}" y="17" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif" font-size="10" font-weight="600" fill="{theme["text"]}">{label}</text>'
        )

    # Contribution grid squares
    for x in range(width_cols):
        for y in range(7):
            lvl = grid[x][y]["level"]
            cx = PAD_X + x * STEP
            cy = PAD_TOP + y * STEP
            color = theme["levels"][lvl]
            empty_color = theme["levels"][0]
            if (x, y) in eaten_at:
                t_eat = eaten_at[(x, y)]
                kt = min(0.999, max(0.001, t_eat / max(1, n_frames - 1)))
                parts.append(
                    f'  <rect x="{cx}" y="{cy}" width="{CELL_SIZE}" height="{CELL_SIZE}" rx="2.5" fill="{color}">'
                    f'<animate attributeName="fill" values="{color};{empty_color};{empty_color}" keyTimes="0;{kt:.4f};1" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
                    f'</rect>'
                )
            else:
                parts.append(
                    f'  <rect x="{cx}" y="{cy}" width="{CELL_SIZE}" height="{CELL_SIZE}" rx="2.5" fill="{color}" />'
                )

    # Ghosts
    for gi, gmeta in enumerate(GHOSTS):
        g_vals = ";".join(
            f"{PAD_X + gf[gi][0] * STEP + CELL_SIZE / 2:.1f},{PAD_TOP + gf[gi][1] * STEP + CELL_SIZE / 2:.1f}"
            for gf in ghost_frames
        )
        g_colors = ";".join(
            theme["scared"] if gf[gi][2] else gmeta["color"] for gf in ghost_frames
        )
        parts.append(
            f'  <g>'
            f'<animateTransform attributeName="transform" type="translate" values="{g_vals}" keyTimes="{key_times}" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
            f'<path d="M -5.5 5.5 L -5.5 -1 A 5.5 5.5 0 0 1 5.5 -1 L 5.5 5.5 L 3.2 3.5 L 0 5.5 L -3.2 3.5 Z" fill="{gmeta["color"]}">'
            f'<animate attributeName="fill" values="{g_colors}" keyTimes="{key_times}" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
            f'</path>'
            f'<circle cx="-2" cy="-1.2" r="1.4" fill="#FFFFFF" />'
            f'<circle cx="2" cy="-1.2" r="1.4" fill="#FFFFFF" />'
            f'<circle cx="-1.6" cy="-1.2" r="0.7" fill="#0F172A" />'
            f'<circle cx="2.4" cy="-1.2" r="0.7" fill="#0F172A" />'
            f'</g>'
        )

    # Pac-Man (directional rotation + smooth chomp)
    dir_angle = {"right": 0, "down": 90, "left": 180, "up": 270}
    p_trans = ";".join(
        f"{PAD_X + pf[0] * STEP + CELL_SIZE / 2:.1f},{PAD_TOP + pf[1] * STEP + CELL_SIZE / 2:.1f}"
        for pf in pac_frames
    )
    p_rot = ";".join(str(dir_angle[pf[2]]) for pf in pac_frames)
    # 2-frame alternating mouth path
    r = 6.2
    open_ang = math.radians(34)
    ox = r * math.cos(open_ang)
    oy = r * math.sin(open_ang)
    mouth_open = f"M 0 0 L {ox:.2f} {-oy:.2f} A {r} {r} 0 1 0 {ox:.2f} {oy:.2f} Z"
    mouth_closed = f"M 0 0 L {r} -0.6 A {r} {r} 0 1 0 {r} 0.6 Z"
    mouth_vals = ";".join(mouth_open if i % 2 == 0 else mouth_closed for i in range(n_frames))

    parts.append(
        f'  <g>'
        f'<animateTransform attributeName="transform" type="translate" values="{p_trans}" keyTimes="{key_times}" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
        f'<g>'
        f'<animateTransform attributeName="transform" type="rotate" values="{p_rot}" keyTimes="{key_times}" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
        f'<path d="{mouth_open}" fill="{theme["pacman"]}">'
        f'<animate attributeName="d" values="{mouth_vals}" keyTimes="{key_times}" calcMode="discrete" dur="{dur_s}s" repeatCount="indefinite" />'
        f'</path>'
        f'<circle cx="0.5" cy="-3.2" r="0.95" fill="{theme["eye"]}" />'
        f'</g>'
        f'</g>'
    )

    parts.append("</svg>")
    return "\n".join(parts)


def main() -> int:
    username = os.environ.get("GITHUB_USER", "sazzyrocks")
    token = os.environ.get("GITHUB_TOKEN") or None
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
    out_dir.mkdir(parents=True, exist_ok=True)

    grid, months = fetch_contributions(username, token)
    sim = simulate(grid)
    if sim["remaining_count"] != 0:
        raise RuntimeError(f"Pac-Man left {sim['remaining_count']} cells uneaten!")

    dark_svg = build_svg(grid, months, sim, "dark")
    light_svg = build_svg(grid, months, sim, "light")

    (out_dir / "pacman-contribution-graph-dark.svg").write_text(dark_svg, encoding="utf-8")
    (out_dir / "pacman-contribution-graph.svg").write_text(light_svg, encoding="utf-8")

    print(
        f"Generated Pac-Man SVGs for {username}: "
        f"{sim['total_food']} active cells eaten in {len(sim['pac_frames'])} frames, "
        f"remaining={sim['remaining_count']}, dark={len(dark_svg)}B, light={len(light_svg)}B"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
