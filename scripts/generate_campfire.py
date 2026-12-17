import html
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

USERNAME = os.environ.get("GH_USERNAME", "leeocomL")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
OUTPUT_PATH = os.environ.get("OUTPUT_PATH", "acampamento.svg")

BOT_KEYWORDS = ("update campfire", "[skip ci]")


def api_request(url: str, data: dict | None = None) -> dict | list:
    headers = {
        "User-Agent": "campfire-svg-generator",
        "Accept": "application/vnd.github+json",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"

    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode("utf-8")

    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def clean_message(message: str, max_len: int = 28) -> str:
    first_line = (message.strip().splitlines() or ["commit"])[0]
    first_line = re.sub(r"[\x00-\x1f\x7f]", "", first_line).strip()
    if len(first_line) > max_len:
        return first_line[: max_len - 1].rstrip() + "…"
    return first_line


def is_bot_commit(message: str, author_login: str = "") -> bool:
    low_msg = message.lower()
    if any(k in low_msg for k in BOT_KEYWORDS):
        return True
    return author_login.lower().endswith("[bot]")


def fetch_public_commits(username: str, limit: int = 2) -> list[dict]:
    found: list[dict] = []
    seen_shas: set[str] = set()
    repos_to_query: list[str] = []

    def add_commit(sha: str, message: str, author_login: str = "") -> None:
        short_sha = sha[:7]
        if not short_sha or short_sha in seen_shas:
            return
        if is_bot_commit(message, author_login):
            return
        seen_shas.add(short_sha)
        found.append({"sha": short_sha, "msg": clean_message(message)})

    # 1. Tenta pegar primeiro pelos eventos públicos recentes (inclui repos de terceiros)
    try:
        events = api_request(
            f"https://api.github.com/users/{username}/events/public?per_page=100"
        )
        for ev in events:
            if ev.get("type") != "PushEvent":
                continue
            repo_name = ev.get("repo", {}).get("name", "")
            payload_commits = ev.get("payload", {}).get("commits") or []
            if payload_commits:
                for c in reversed(payload_commits):
                    add_commit(c.get("sha", ""), c.get("message", ""))
            elif repo_name and repo_name not in repos_to_query:
                repos_to_query.append(repo_name)
            if len(found) >= limit:
                return found[:limit]
    except (urllib.error.URLError, json.JSONDecodeError):
        pass

    # 2. Se o PushEvent vier sem a lista de commits, consulta os repos tocados
    for repo_name in repos_to_query[:4]:
        if len(found) >= limit:
            return found[:limit]
        try:
            commits = api_request(
                f"https://api.github.com/repos/{repo_name}/commits?author={username}&per_page=5"
            )
            for c in commits:
                author = (c.get("author") or {}).get("login", "")
                add_commit(c.get("sha", ""), c.get("commit", {}).get("message", ""), author)
                if len(found) >= limit:
                    return found[:limit]
        except (urllib.error.URLError, json.JSONDecodeError):
            continue

    # 3. Fallback: últimos repositórios públicos próprios ordenados por push
    if len(found) < limit:
        try:
            repos = api_request(
                f"https://api.github.com/users/{username}/repos?type=owner&sort=pushed&per_page=6"
            )
            for repo in repos:
                full_name = repo.get("full_name", "")
                if not full_name:
                    continue
                try:
                    commits = api_request(
                        f"https://api.github.com/repos/{full_name}/commits?per_page=5"
                    )
                    for c in commits:
                        author = (c.get("author") or {}).get("login", "")
                        add_commit(
                            c.get("sha", ""),
                            c.get("commit", {}).get("message", ""),
                            author,
                        )
                        if len(found) >= limit:
                            return found[:limit]
                except (urllib.error.URLError, json.JSONDecodeError):
                    continue
        except (urllib.error.URLError, json.JSONDecodeError):
            pass

    return found[:limit]


def fetch_activity_stats(username: str) -> tuple[int, int]:
    """Retorna (streak_dias, commits_ultimos_7_dias)."""
    if TOKEN:
        query = """
        query($login: String!) {
          user(login: $login) {
            contributionsCollection {
              contributionCalendar {
                weeks {
                  contributionDays {
                    date
                    contributionCount
                  }
                }
              }
            }
          }
        }
        """
        try:
            res = api_request(
                "https://api.github.com/graphql",
                data={"query": query, "variables": {"login": username}},
            )
            weeks = (
                res.get("data", {})
                .get("user", {})
                .get("contributionsCollection", {})
                .get("contributionCalendar", {})
                .get("weeks", [])
            )
            days = [d for w in weeks for d in w.get("contributionDays", [])]
            if days:
                today_str = datetime.now(timezone.utc).date().isoformat()
                days = [d for d in days if d["date"] <= today_str]
                days.sort(key=lambda d: d["date"])

                recent_7d = sum(d["contributionCount"] for d in days[-7:])

                streak = 0
                rev = list(reversed(days))
                if rev and rev[0]["contributionCount"] == 0:
                    rev = rev[1:]  # não zera se ainda não commitou hoje
                for d in rev:
                    if d["contributionCount"] > 0:
                        streak += 1
                    else:
                        break
                return streak, recent_7d
        except (urllib.error.URLError, json.JSONDecodeError, KeyError, TypeError):
            pass

    # Fallback local (sem token): estima pelos eventos públicos recentes
    active_dates: set[str] = set()
    recent_7d = 0
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=6)
    try:
        events = api_request(
            f"https://api.github.com/users/{username}/events/public?per_page=100"
        )
        for ev in events:
            if ev.get("type") != "PushEvent":
                continue
            dt = datetime.fromisoformat(ev["created_at"].replace("Z", "+00:00")).date()
            active_dates.add(dt.isoformat())
            if dt >= cutoff:
                size = ev.get("payload", {}).get("size") or len(
                    ev.get("payload", {}).get("commits") or []
                )
                recent_7d += max(1, size)
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, ValueError):
        return 0, 0

    today = datetime.now(timezone.utc).date()
    check = today if today.isoformat() in active_dates else today - timedelta(days=1)
    streak = 0
    while check.isoformat() in active_dates:
        streak += 1
        check -= timedelta(days=1)
    return streak, recent_7d


def get_fire_profile(recent_7d: int) -> dict:
    if recent_7d >= 7:
        return {
            "outer_y": "124;118;126;122;96;112;124",
            "outer_h": "28;34;26;30;56;40;28",
            "mid_y": "114;106;118;112;84;102;114",
            "mid_h": "38;46;34;40;68;50;38",
            "inner_y": "126;120;128;124;100;116;126",
            "inner_h": "26;32;24;28;52;36;26",
            "core_y": "136;130;138;134;116;128;136",
            "core_h": "16;22;14;18;36;24;16",
            "glow_colors": "#2b193d;#2b193d;#7e22ce;#2b193d;#2b193d",
            "stone_dark": "#30363d;#30363d;#a855f7;#30363d;#30363d",
            "stone_light": "#484f58;#484f58;#c084fc;#484f58;#484f58",
            "face_glow": "#eab696;#eab696;#fde68a;#eab696;#eab696",
            "drop_block": True,
            "smoke_dur": 4.4,
            "sparks_opacity": "1",
        }
    if recent_7d >= 1:
        return {
            "outer_y": "130;126;132;128;108;122;130",
            "outer_h": "22;26;20;24;44;30;22",
            "mid_y": "124;118;126;122;100;114;124",
            "mid_h": "28;34;26;30;52;38;28",
            "inner_y": "134;130;136;132;116;128;134",
            "inner_h": "18;22;16;20;36;24;18",
            "core_y": "142;138;142;140;130;136;142",
            "core_h": "10;14;10;12;22;16;10",
            "glow_colors": "#21152f;#21152f;#581c87;#21152f;#21152f",
            "stone_dark": "#30363d;#30363d;#6e36a8;#30363d;#30363d",
            "stone_light": "#484f58;#484f58;#a855f7;#484f58;#484f58",
            "face_glow": "#eab696;#eab696;#f5d0a9;#eab696;#eab696",
            "drop_block": True,
            "smoke_dur": 5.0,
            "sparks_opacity": "0.85",
        }
    return {
        "outer_y": "142;140;144;142;138;142;142",
        "outer_h": "10;12;8;10;14;10;10",
        "mid_y": "144;142;146;144;140;144;144",
        "mid_h": "8;10;6;8;12;8;8",
        "inner_y": "146;146;148;146;144;146;146",
        "inner_h": "6;6;4;6;8;6;6",
        "core_y": "148;148;148;148;146;148;148",
        "core_h": "4;4;4;4;6;4;4",
        "glow_colors": "#1a1423;#1a1423;#2b193d;#1a1423;#1a1423",
        "stone_dark": "#30363d;#30363d;#3b1d5e;#30363d;#30363d",
        "stone_light": "#484f58;#484f58;#6e36a8;#484f58;#484f58",
        "face_glow": "#eab696;#eab696;#eab696;#eab696;#eab696",
        "drop_block": False,
        "smoke_dur": 6.4,
        "sparks_opacity": "0.35",
    }


def render_svg(commits: list[dict], streak: int, recent_7d: int) -> str:
    fire = get_fire_profile(recent_7d)
    smoke_dur = fire["smoke_dur"]
    half_dur = round(smoke_dur / 2, 2)

    sign_label = html.escape(f"streak: {streak}d", quote=True)

    if len(commits) == 0:
        line1 = "esperando próximo push"
        line2 = None
    elif len(commits) == 1:
        line1 = f"#{commits[0]['sha']} · {commits[0]['msg']}"
        line2 = None
    else:
        line1 = f"#{commits[0]['sha']} · {commits[0]['msg']}"
        line2 = f"#{commits[1]['sha']} · {commits[1]['msg']}"

    esc1 = html.escape(line1, quote=True)
    smoke_block = f"""  <text x="348" y="132" class="hash">{esc1}
    <animate attributeName="y" values="132;28" dur="{smoke_dur}s" begin="0s" repeatCount="indefinite" />
    <animate attributeName="x" values="348;354;346;352" dur="{smoke_dur}s" begin="0s" repeatCount="indefinite" />
    <animate attributeName="opacity" values="0;1;1;0" keyTimes="0;0.15;0.80;1" dur="{smoke_dur}s" begin="0s" repeatCount="indefinite" />
  </text>"""

    if line2:
        esc2 = html.escape(line2, quote=True)
        smoke_block += f"""
  <text x="356" y="138" class="meta">{esc2}
    <animate attributeName="y" values="138;34" dur="{smoke_dur}s" begin="{half_dur}s" repeatCount="indefinite" />
    <animate attributeName="x" values="356;350;358;352" dur="{smoke_dur}s" begin="{half_dur}s" repeatCount="indefinite" />
    <animate attributeName="opacity" values="0;1;1;0" keyTimes="0;0.15;0.80;1" dur="{smoke_dur}s" begin="{half_dur}s" repeatCount="indefinite" />
  </text>"""

    drop_block_svg = ""
    if fire["drop_block"]:
        drop_block_svg = """  <rect x="316" y="14" width="8" height="8" fill="#f0abfc">
    <animate attributeName="y" values="14;146;146" keyTimes="0;0.45;1" dur="4.0s" repeatCount="indefinite" />
    <animate attributeName="opacity" values="1;1;0;0" keyTimes="0;0.45;0.48;1" dur="4.0s" repeatCount="indefinite" />
  </rect>"""

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 210" width="100%" shape-rendering="crispEdges">
  <style>
    .sign {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 10px; fill: #e2b887; }}
    .hash {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 11px; fill: #d8b4fe; }}
    .meta {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 10px; fill: #8b949e; }}
    .zzz  {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 9px; fill: #8b949e; }}
  </style>

  <!-- ==================== CÉU: ESTRELAS & CONSTELAÇÃO SINÁPTICA ==================== -->
  <rect x="44" y="24" width="2" height="2" fill="#484f58">
    <animate attributeName="opacity" values="0.2;1;0.2" dur="3.1s" repeatCount="indefinite" />
  </rect>
  <rect x="132" y="36" width="4" height="4" fill="#6e36a8">
    <animate attributeName="opacity" values="0.3;0.9;0.3" dur="4.2s" repeatCount="indefinite" />
  </rect>
  <rect x="228" y="18" width="2" height="2" fill="#8b949e">
    <animate attributeName="opacity" values="0.8;0.2;0.8" dur="2.7s" repeatCount="indefinite" />
  </rect>
  <rect x="418" y="26" width="2" height="2" fill="#6e36a8">
    <animate attributeName="opacity" values="0.2;1;0.2" dur="3.6s" repeatCount="indefinite" />
  </rect>
  <rect x="636" y="30" width="4" height="4" fill="#484f58">
    <animate attributeName="opacity" values="0.3;0.8;0.3" dur="3.9s" repeatCount="indefinite" />
  </rect>

  <g>
    <rect x="492" y="48" width="4" height="4" fill="#4c2882">
      <animate attributeName="fill" values="#4c2882;#e879f9;#4c2882;#4c2882" keyTimes="0;0.15;0.35;1" dur="5.0s" repeatCount="indefinite" />
    </rect>
    <rect x="548" y="30" width="4" height="4" fill="#4c2882">
      <animate attributeName="fill" values="#4c2882;#4c2882;#e879f9;#4c2882;#4c2882" keyTimes="0;0.25;0.40;0.60;1" dur="5.0s" repeatCount="indefinite" />
    </rect>
    <rect x="606" y="44" width="4" height="4" fill="#4c2882">
      <animate attributeName="fill" values="#4c2882;#4c2882;#e879f9;#4c2882" keyTimes="0;0.50;0.68;1" dur="5.0s" repeatCount="indefinite" />
    </rect>
    <g opacity="0">
      <animate attributeName="opacity" values="0;0.85;0.85;0;0" keyTimes="0;0.20;0.55;0.75;1" dur="5.0s" repeatCount="indefinite" />
      <rect x="500" y="46" width="6" height="2" fill="#a855f7" />
      <rect x="512" y="42" width="6" height="2" fill="#a855f7" />
      <rect x="524" y="38" width="6" height="2" fill="#a855f7" />
      <rect x="536" y="34" width="8" height="2" fill="#a855f7" />
      <rect x="558" y="32" width="8" height="2" fill="#a855f7" />
      <rect x="572" y="36" width="8" height="2" fill="#a855f7" />
      <rect x="586" y="40" width="8" height="2" fill="#a855f7" />
      <rect x="598" y="42" width="6" height="2" fill="#a855f7" />
    </g>
  </g>

  <!-- ==================== CHÃO, GRAMA E COGUMELOS ==================== -->
  <rect x="20" y="176" width="640" height="4" fill="#21262d" />
  <rect x="36" y="180" width="608" height="4" fill="#161b22" />
  <rect x="248" y="176" width="144" height="4" fill="#2b193d">
    <animate attributeName="fill" values="{fire['glow_colors']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>

  <rect x="116" y="172" width="2" height="4" fill="#2d333b" />
  <rect x="120" y="170" width="2" height="6" fill="#30363d" />
  <rect x="244" y="172" width="2" height="4" fill="#3b1d5e" />
  <rect x="248" y="170" width="2" height="6" fill="#4c2882" />

  <rect x="568" y="168" width="4" height="8" fill="#6e7681" />
  <rect x="564" y="162" width="12" height="6" fill="#6e36a8" />
  <rect x="566" y="160" width="8" height="2" fill="#a855f7" />
  <rect x="582" y="170" width="4" height="6" fill="#6e7681" />
  <rect x="580" y="166" width="8" height="4" fill="#a855f7" />

  <!-- ==================== PLAQUINHA DE MADEIRA + PASSARINHO ==================== -->
  <rect x="74" y="138" width="8" height="38" fill="#3b261d" />
  <rect x="74" y="138" width="4" height="38" fill="#4f3428" />
  <rect x="34" y="110" width="90" height="28" fill="#3b261d" />
  <rect x="34" y="110" width="90" height="2" fill="#694636" />
  <rect x="34" y="136" width="90" height="2" fill="#271812" />
  <text x="42" y="128" class="sign">{sign_label}</text>

  <g>
    <animateTransform attributeName="transform" type="translate" values="0,0; 0,-2; 0,0" keyTimes="0;0.5;1" dur="2.4s" repeatCount="indefinite" />
    <rect x="50" y="100" width="10" height="8" fill="#8b6f5c" />
    <rect x="52" y="96" width="8" height="4" fill="#a68872" />
    <rect x="60" y="98" width="4" height="2" fill="#e2b887" />
    <rect x="46" y="104" width="4" height="4" fill="#5c473a" />
    <rect x="52" y="108" width="2" height="2" fill="#8b949e" />
    <rect x="56" y="108" width="2" height="2" fill="#8b949e" />
  </g>

  <!-- ==================== TRONCO & PERSONAGEM (CABELO CACHEADO + ÓCULOS) ==================== -->
  <rect x="148" y="156" width="46" height="20" fill="#3b261d" />
  <rect x="148" y="156" width="46" height="4" fill="#573a2d" />
  <rect x="150" y="158" width="14" height="16" fill="#694636" />
  <rect x="154" y="162" width="6" height="8" fill="#3b261d" />

  <rect x="184" y="156" width="14" height="8" fill="#1f2937" />
  <rect x="190" y="164" width="8" height="10" fill="#1f2937" />
  <rect x="190" y="172" width="12" height="4" fill="#484f58" />
  <rect x="198" y="174" width="4" height="2" fill="#c9d1d9" />

  <rect x="162" y="134" width="24" height="24" fill="#2d1b4e" />
  <rect x="164" y="134" width="18" height="22" fill="#3f266e" />
  <rect x="158" y="134" width="8" height="12" fill="#241540" />

  <rect x="172" y="130" width="8" height="4" fill="#b5795a" />
  <rect x="168" y="114" width="16" height="16" fill="#d49a7a" />
  <rect x="178" y="116" width="6" height="14" fill="#eab696">
    <animate attributeName="fill" values="{fire['face_glow']}" keyTimes="0;0.44;0.50;0.70;1" dur="4.0s" repeatCount="indefinite" />
  </rect>

  <!-- Cabelo cacheado -->
  <rect x="164" y="106" width="22" height="10" fill="#1c1427" />
  <rect x="162" y="110" width="8" height="16" fill="#1c1427" />
  <rect x="164" y="122" width="6" height="8" fill="#1c1427" />
  <rect x="166" y="104" width="6" height="4" fill="#2e2040" />
  <rect x="174" y="102" width="8" height="6" fill="#2e2040" />
  <rect x="182" y="106" width="6" height="6" fill="#2e2040" />
  <rect x="176" y="112" width="10" height="4" fill="#2e2040" />
  <rect x="182" y="114" width="4" height="4" fill="#1c1427" />
  <rect x="160" y="114" width="4" height="6" fill="#2e2040" />
  <rect x="162" y="120" width="4" height="6" fill="#3d2b54" />
  <rect x="168" y="108" width="4" height="4" fill="#3d2b54" />

  <!-- Óculos -->
  <rect x="172" y="120" width="12" height="2" fill="#8b949e" />
  <rect x="176" y="120" width="6" height="6" fill="#161b22" />
  <rect x="178" y="122" width="4" height="2" fill="#d8b4fe" />

  <g>
    <animateTransform attributeName="transform" type="translate" values="0,0; 0,-1; 0,0; 0,-1; 0,0" dur="1.4s" repeatCount="indefinite" />
    <rect x="174" y="140" width="14" height="6" fill="#4f3285" />
    <rect x="186" y="144" width="8" height="4" fill="#d49a7a" />
  </g>

  <polygon points="184,120 206,136 206,148 184,132" fill="#c084fc" opacity="0.16">
    <animate attributeName="opacity" values="0.12;0.26;0.10;0.22;0.12" dur="1.8s" repeatCount="indefinite" />
  </polygon>
  <rect x="190" y="148" width="18" height="4" fill="#8b949e" />
  <rect x="204" y="134" width="4" height="14" fill="#c9d1d9" />
  <rect x="206" y="140" width="2" height="2" fill="#a855f7" />

  <!-- ==================== FOGUEIRA CENTRAL & COMMITS ==================== -->
{drop_block_svg}

  <rect x="292" y="160" width="56" height="8" fill="#3b261d" />
  <rect x="300" y="152" width="40" height="8" fill="#573a2d" />

  <rect x="276" y="168" width="12" height="8" fill="#30363d">
    <animate attributeName="fill" values="{fire['stone_dark']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="294" y="170" width="14" height="6" fill="#484f58">
    <animate attributeName="fill" values="{fire['stone_light']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="314" y="168" width="12" height="8" fill="#30363d">
    <animate attributeName="fill" values="{fire['stone_dark']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="332" y="170" width="14" height="6" fill="#484f58">
    <animate attributeName="fill" values="{fire['stone_light']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="352" y="168" width="12" height="8" fill="#30363d">
    <animate attributeName="fill" values="{fire['stone_dark']}" keyTimes="0;0.44;0.50;0.68;1" dur="4.0s" repeatCount="indefinite" />
  </rect>

  <rect x="300" y="124" width="40" height="28" fill="#6e36a8">
    <animate attributeName="y" values="{fire['outer_y']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
    <animate attributeName="height" values="{fire['outer_h']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="306" y="114" width="28" height="38" fill="#a855f7">
    <animate attributeName="y" values="{fire['mid_y']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
    <animate attributeName="height" values="{fire['mid_h']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="312" y="126" width="16" height="26" fill="#ec4899">
    <animate attributeName="y" values="{fire['inner_y']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
    <animate attributeName="height" values="{fire['inner_h']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
  </rect>
  <rect x="316" y="136" width="8" height="16" fill="#fde68a">
    <animate attributeName="y" values="{fire['core_y']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
    <animate attributeName="height" values="{fire['core_h']}" keyTimes="0;0.15;0.30;0.44;0.50;0.65;1" dur="4.0s" repeatCount="indefinite" />
  </rect>

  <g opacity="{fire['sparks_opacity']}">
    <rect x="316" y="100" width="4" height="4" fill="#f0abfc">
      <animate attributeName="y" values="104;26" dur="2.6s" repeatCount="indefinite" />
      <animate attributeName="x" values="316;324;312;322;314" dur="2.6s" repeatCount="indefinite" />
      <animate attributeName="opacity" values="1;0" dur="2.6s" repeatCount="indefinite" />
    </rect>
    <rect x="326" y="108" width="4" height="4" fill="#fde68a">
      <animate attributeName="y" values="110;32" dur="3.1s" begin="1.1s" repeatCount="indefinite" />
      <animate attributeName="x" values="326;318;332;322;328" dur="3.1s" begin="1.1s" repeatCount="indefinite" />
      <animate attributeName="opacity" values="1;0" dur="3.1s" begin="1.1s" repeatCount="indefinite" />
    </rect>
  </g>

{smoke_block}

  <!-- ==================== GATO DORMINDO NO TAPETINHO ==================== -->
  <g>
    <rect x="396" y="174" width="48" height="2" fill="#573a2d" />
    <rect x="404" y="162" width="26" height="12" fill="#6e7681">
      <animate attributeName="y" values="162;160;162" dur="3.2s" repeatCount="indefinite" />
      <animate attributeName="height" values="12;14;12" dur="3.2s" repeatCount="indefinite" />
    </rect>
    <rect x="410" y="162" width="4" height="6" fill="#30363d" />
    <rect x="418" y="162" width="4" height="6" fill="#30363d" />
    <rect x="400" y="160" width="12" height="12" fill="#8b949e" />
    <rect x="400" y="156" width="4" height="4" fill="#6e7681" />
    <rect x="408" y="156" width="4" height="4" fill="#6e7681" />
    <rect x="430" y="170" width="10" height="4" fill="#6e7681" />
    <text x="406" y="150" class="zzz">z
      <animate attributeName="y" values="150;134" dur="2.8s" repeatCount="indefinite" />
      <animate attributeName="opacity" values="0;0.9;0" dur="2.8s" repeatCount="indefinite" />
    </text>
  </g>
</svg>
"""


def main() -> None:
    commits = fetch_public_commits(USERNAME, limit=2)
    streak, recent_7d = fetch_activity_stats(USERNAME)
    svg = render_svg(commits, streak, recent_7d)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        f.write(svg)
    print(f"SVG gerado em {OUTPUT_PATH} | streak={streak}d | 7d={recent_7d} | commits={commits}")


if __name__ == "__main__":
    main()
