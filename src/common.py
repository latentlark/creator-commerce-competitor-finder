from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

import httpx

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/130.0.0.0 Safari/537.36')
EMAIL_RE = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
URL_RE = re.compile(r'(?:https?://|www\.)[^\s,;)"\']+', re.I)
GENERIC_LABELS = {'www', 'com', 'co', 'io', 'net', 'org', 'de', 'uk', 'shop', 'store', 'get', 'try', 'us'}
SOCIAL_HOSTS = {
    'instagram.com': 'instagram', 'tiktok.com': 'tiktok', 'youtube.com': 'youtube', 'youtu.be': 'youtube',
    'pinterest.com': 'pinterest', 'x.com': 'x', 'twitter.com': 'x', 'facebook.com': 'facebook',
    'substack.com': 'substack', 'linktr.ee': 'linktree', 'beacons.ai': 'beacons', 'stan.store': 'stan',
    'snapchat.com': 'snapchat', 'threads.net': 'threads', 'amazon.com': 'amazon',
}
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRY_EXC = (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def safe_int(v: Any, default: int = 0, minimum: int | None = None) -> int:
    if v is None or isinstance(v, bool):
        n = default
    else:
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            n = default
    return max(minimum, n) if minimum is not None else n


def to_list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = re.split(r'[\n,]', v)
    elif not isinstance(v, (list, tuple, set)):
        return []
    return [x.strip() for x in v if isinstance(x, str) and x.strip()]


def fold(s: str) -> str:
    """Lowercase and drop accents (L'Oreal -> l'oreal) but keep non-Latin letters."""
    s = unicodedata.normalize('NFKD', (s or '').lower())
    return ''.join(ch for ch in s if not unicodedata.combining(ch))


def norm(s: str) -> str:
    return re.sub(r'[\W_]', '', fold(s))


def parse_brand(entry: str) -> dict[str, str]:
    """'glossier.com' / 'https://www.rhodeskin.com/' / '@glossier' / 'Summer Fridays' -> {'input','query','key'}."""
    e = entry.strip()
    low = re.split(r'[/?#]', re.sub(r'^[a-z]+://', '', e.lower()), maxsplit=1)[0]
    if '.' in low and ' ' not in low and re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', low):
        parts = [p for p in low.split('.') if p]
        core = [p for p in parts[:-1] if p not in GENERIC_LABELS] or parts[:1]
        q = core[-1]
        return {'input': e, 'query': q, 'key': norm(q), 'domain': low[4:] if low.startswith('www.') else low}
    q = e.lstrip('@').strip() if e.startswith('@') and ' ' not in e else e
    return {'input': e, 'query': q, 'key': norm(q), 'domain': ''}


def brand_matches(names: list[str], key: str) -> bool:
    """True when any brand/retailer label is the brand itself ('Rhode', 'rhode skin', 'Glossier Inc')."""
    if not key:
        return False
    for n in names:
        if not n:
            continue
        nn = norm(n)
        if nn == key:
            return True
        words = re.findall(r'[^\W_]+', fold(n))
        joined = ''
        for w in words:  # prefix of whole words: 'rhode skin' ok, 'rhodes' not
            joined += w
            if joined == key:
                return True
            if len(joined) >= len(key):
                break
    return False


def split_links(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r'[,\s]+', str(raw or ''))
    out = []
    for x in items:
        x = (x or '').strip().strip('.,')
        if not x or '\u2026' in x:
            continue
        if not x.startswith('http'):
            if '.' not in x:
                continue
            x = 'https://' + x
        if x not in out:
            out.append(x)
    return out


def social_map(links: list[str]) -> dict[str, str]:
    m: dict[str, str] = {}
    for u in links:
        host = re.sub(r'^https?://', '', u.lower()).split('/')[0]
        host = host[4:] if host.startswith('www.') else host
        for h, name in SOCIAL_HOSTS.items():
            if host == h or host.endswith('.' + h):
                m.setdefault(name, u)
                break
        else:
            m.setdefault('website', u)
    return m


def bio_contacts(bio: str | None) -> tuple[list[str], list[str]]:
    bio = bio or ''
    emails = list(dict.fromkeys(e.strip('.') for e in EMAIL_RE.findall(bio)))
    urls = [u if u.lower().startswith('http') else 'https://' + u for u in URL_RE.findall(bio)]
    return emails, list(dict.fromkeys(u.rstrip('.') for u in urls))


async def request_json(
    c: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    params: Any = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    label: str = 'upstream',
    retries: int = 3,
) -> dict[str, Any]:
    """HTTP request returning a JSON dict, with bounded retries on transient 429/5xx/network errors."""
    last_err: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            r = await c.request(method, url, params=params, json=json_body, headers=headers)
            if r.status_code in (401, 403):
                raise PermissionError(f'{label} blocked ({r.status_code})')
            if r.status_code in RETRY_STATUSES:
                last_err = httpx.HTTPStatusError(
                    f'{label} returned HTTP {r.status_code}', request=r.request, response=r
                )
                if attempt + 1 < retries:
                    ra = safe_int(r.headers.get('Retry-After'), 0, minimum=0)
                    delay = min(5.0, float(ra) if ra else (0.8 * (2 ** attempt)))
                    await asyncio.sleep(delay)
                    continue
                raise last_err
            r.raise_for_status()
            try:
                data = r.json()
            except Exception as ex:
                snippet = (r.text or '')[:80].replace('\n', ' ')
                raise RuntimeError(f'{label} returned non-JSON ({r.status_code}): {snippet}') from ex
            if not isinstance(data, dict):
                raise RuntimeError(f'{label} returned unexpected JSON type ({type(data).__name__})')
            return data
        except RETRY_EXC as ex:
            last_err = ex
            if attempt + 1 < retries:
                await asyncio.sleep(0.8 * (2 ** attempt))
                continue
            raise
    assert last_err is not None
    raise last_err
