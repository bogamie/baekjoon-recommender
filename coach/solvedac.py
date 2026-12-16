"""solved.ac API v4 클라이언트 (표준 라이브러리만 사용).

키는 data/solvedac.json {"client_id", "client_secret"} 에서만 읽는다.
한도: 600 units, 초당 2 회복. 문제 조회 1, 문제 검색 3.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://solved.ac"
UA = "kote-coach-local/1.0"
TIER_LETTERS = "BSGPDR"


class SolvedAcError(Exception):
    pass


def load_creds(data_dir: Path):
    try:
        c = json.loads((data_dir / "solvedac.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    cid, sec = str(c.get("client_id", "")).strip(), str(c.get("client_secret", "")).strip()
    return (cid, sec) if cid and sec else None


def get(data_dir: Path, path: str, params=None, retries=2, creds=None):
    """GET from the API with the saved keys, or with `creds` (id, secret) to test keys before saving them."""
    creds = creds or load_creds(data_dir)
    if not creds:
        raise SolvedAcError("solved.ac 앱 키가 없어요. 설정에서 먼저 넣어 주세요")
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={
        "x-client-id": creds[0], "x-client-secret": creds[1],
        "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code == 429 and retries > 0:
            try:
                wait = float(e.headers.get("Retry-After") or 2)
            except ValueError:   # an HTTP date is allowed too
                wait = 2
            if wait <= 30:
                time.sleep(max(wait, 0))
                return get(data_dir, path, params, retries - 1, creds)
        try:
            err = json.loads(body).get("error", {})
            msg = err.get("message") or err.get("code") if isinstance(err, dict) else str(err)
        except (json.JSONDecodeError, AttributeError):
            msg = body[:200]
        raise SolvedAcError(f"solved.ac {e.code}: {msg}") from None
    except urllib.error.URLError as e:
        raise SolvedAcError(f"solved.ac에 연결하지 못했어요: {e.reason}") from None


def level_to_tier(level):
    """1=B5 ... 5=B1, 6=S5 ... 30=R1, 0=미분류."""
    try:
        level = int(level)
    except (TypeError, ValueError):
        return ""
    if level <= 0 or level > 30:
        return ""
    return f"{TIER_LETTERS[(level - 1) // 5]}{5 - (level - 1) % 5}"


def pick_title(problem):
    titles = problem.get("titles") or []
    for t in titles:
        if t.get("language") == "ko":
            return t["title"]
    for t in titles:
        if t.get("isOriginal"):
            return t["title"]
    return titles[0]["title"] if titles else ""


def tag_names(data_dir: Path):
    """태그 key → 한국어 이름. 하루 한 번만 받아온다."""
    cache = data_dir / "cache" / "tags.json"
    try:
        c = json.loads(cache.read_text(encoding="utf-8"))
        if time.time() - c.get("at", 0) < 86400:
            return c["names"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        pass
    names = {}
    for t in get(data_dir, "/api/v4/tags").get("tags", []):
        n = t.get("names") or {}
        names[t["key"]] = n.get("ko") or n.get("en") or t["key"]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"at": time.time(), "names": names}, ensure_ascii=False), encoding="utf-8")
    return names


def problem(data_dir: Path, pid, names=None):
    p = get(data_dir, f"/api/v4/problems/{int(pid)}")
    names = names or {}
    tags = [names.get(t["key"], t["key"]) for t in p.get("tags", []) if not t.get("isMeta")]
    return {"title": pick_title(p), "level": p.get("level", 0), "tier": level_to_tier(p.get("level")),
            "tags": tags, "solved_users": p.get("solvedUserCount")}


def user(data_dir: Path, handle):
    u = get(data_dir, f"/api/v4/users/{urllib.parse.quote(handle)}")
    return {"handle": u.get("handle", handle), "tier": level_to_tier(u.get("tier")), "rating": u.get("rating"),
            "solved_count": u.get("solvedCount"), "class": u.get("class")}


def solved_ids(data_dir: Path, handle, max_pages=40):
    """handle이 맞힌 문제 번호 전부. 50개씩, 페이지당 3 units."""
    ids, page = [], 1
    while page <= max_pages:
        r = get(data_dir, "/api/v4/problems", {"q": f"s@{handle}", "page": page, "sort": "id"})
        errs = [d for d in r.get("diagnostics", []) if d.get("severity") == "error"]
        if errs:
            raise SolvedAcError("검색 오류: " + "; ".join(d.get("message") or d.get("code", "") for d in errs))
        probs = r.get("problems", [])
        ids += [int(x["problemId"]) for x in probs]
        if not probs or page * (r.get("pageSize") or 50) >= (r.get("total") or 0):
            break
        page += 1
    return ids
