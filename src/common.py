from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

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


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def to_list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = re.split(r'[\n,]', v)
    return [x.strip() for x in (v or []) if isinstance(x, str) and x.strip()]


def fold(s: str) -> str:
    """Lowercase and drop accents (L'Oréal -> l'oreal) but keep non-Latin letters (ロート, Ünal -> unal)."""
    s = unicodedata.normalize('NFKD', (s or '').lower())
    return ''.join(ch for ch in s if not unicodedata.combining(ch))


def norm(s: str) -> str:
    return re.sub(r'[\W_]', '', fold(s))


def parse_brand(entry: str) -> dict[str, str]:
    """'glossier.com' / 'https://www.rhodeskin.com/' / 'Summer Fridays' -> {'input','query','key'}."""
    e = entry.strip()
    low = re.sub(r'^[a-z]+://', '', e.lower()).split('/')[0]
    if '.' in low and ' ' not in low and re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', low):
        parts = [p for p in low.split('.') if p]
        core = [p for p in parts[:-1] if p not in GENERIC_LABELS] or parts[:1]
        q = core[-1]
        return {'input': e, 'query': q, 'key': norm(q), 'domain': low[4:] if low.startswith('www.') else low}
    return {'input': e, 'query': e, 'key': norm(e), 'domain': ''}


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
        if not x or '…' in x:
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
