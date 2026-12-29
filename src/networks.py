"""Versioned affiliate network classifier, brand/retailer extraction, promo codes, and SSRF-safe redirect resolver."""
from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

RULE_VERSION = '2026-12-29.1'

# Exact/suffix host matches for affiliate networks.
NETWORK_HOST_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('ltk', ('rstyle.me', 'liketk.it', 'on.ltk.com', 'shopltk.com', 'rewardstyle.com')),
    ('shopmy', ('shopmy.us', 'go.shopmy.us', 'shopmy.co', 'myshlf.us')),
    ('amazon_associates', ('amzn.to', 'amzn.eu', 'amzn.asia', 'a.co', 'amzlink.to')),
    ('impact', ('impact.com', 'sjv.io', 'pxf.io', 'evyy.net', '7eer.net', 'ojrq.net', 'goto.target.com', 'goto.walmart.com')),
    ('awin', ('awin1.com', 'tidd.ly', 'zenaps.com')),
    ('cj', ('anrdoezrs.net', 'dpbolvw.net', 'jdoqocy.com', 'kqzyfj.com', 'tkqlhce.com', 'emjcd.com')),
    ('shareasale', ('shareasale.com', 'shareasale-analytics.com', 'shrsl.com')),
    ('rakuten', ('linksynergy.com', 'click.linksynergy.com')),
    ('skimlinks', ('go.skimresources.com', 'go.redirectingat.com', 'skimlinks.com')),
    ('sovrn', ('redirect.viglink.com', 'viglink.com', 'sovrn.co', 'go.sovrn.co')),
    ('mavely', ('mavely.app.link', 'mave.ly', 'joinmavely.com')),
    ('levanta', ('levanta.io', 'lvnta.com', 'get.levanta.io')),
    ('partnerstack', ('grsm.io', 'partnerstack.com')),
    ('howl', ('shop-links.co', 'howl.me', 'howl.link')),
    ('partnerize', ('prf.hn', 'partnerize.com')),
)

# Query parameter signatures for networks that appear on merchant domains.
NETWORK_PARAM_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('impact', ('irclickid', 'irgwc')),
    ('awin', ('awc',)),
    ('cj', ('cjevent',)),
    ('rakuten', ('ranmid', 'raneaid', 'ransiteid')),
    ('shareasale', ('sscid',)),
    ('partnerstack', ('ps_partner_key', 'ps_xid')),
)

DIRECT_REFERRAL_PARAMS = frozenset({
    'ref', 'aff', 'aff_id', 'affiliate', 'affiliate_id', 'rfsn', 'sca_ref', 'dt_id', 'idev_id', 'discount',
})

# Hosts where ?ref= is organic navigation, never an affiliate link.
NON_COMMERCIAL_HOSTS = frozenset({
    'instagram.com', 'tiktok.com', 'youtube.com', 'youtu.be', 'facebook.com', 'fb.com',
    'twitter.com', 'x.com', 'pinterest.com', 'linkedin.com', 'reddit.com', 'threads.net',
    'snapchat.com', 'discord.gg', 'discord.com', 't.me', 'telegram.me', 'spotify.com',
    'podcasts.apple.com', 'music.apple.com', 'substack.com', 'patreon.com', 'wikipedia.org',
    'github.com', 'google.com', 'docs.google.com', 'forms.gle', 'bit.ly', 'tinyurl.com',
    'linktr.ee', 'beacons.ai', 'stan.store', 'hoo.be', 'bio.site', 'komi.io', 'msha.ke',
    'lnk.bio', 'campsite.bio', 'taplink.cc', 'vimeo.com', 'twitch.tv', 'medium.com',
})

EMBEDDED_DEST_PARAMS = ('u', 'url', 'murl', 'ued', 'dest', 'destination', 'redirect', 'target', 'q')

SHORTENER_HOSTS = frozenset({
    'bit.ly', 'tinyurl.com', 't.co', 'ow.ly', 'buff.ly', 'rebrand.ly', 'cutt.ly', 'shorturl.at',
    'rb.gy', 'is.gd', 'tiny.cc', 'geni.us', 'amzn.to', 'rstyle.me', 'go.shopmy.us', 'shop-links.co',
    'howl.me', 'howl.link', 'shrsl.com', 'sjv.io', 'pxf.io', 'mave.ly', 'lvnta.com',
})

RETAILER_DOMAINS: dict[str, str] = {
    'amazon.com': 'Amazon', 'amazon.co.uk': 'Amazon', 'amazon.ca': 'Amazon', 'amazon.de': 'Amazon',
    'sephora.com': 'Sephora', 'ulta.com': 'Ulta Beauty', 'nordstrom.com': 'Nordstrom',
    'target.com': 'Target', 'walmart.com': 'Walmart', 'revolve.com': 'Revolve',
    'shopbop.com': 'Shopbop', 'net-a-porter.com': 'Net-a-Porter', 'saksfifthavenue.com': 'Saks Fifth Avenue',
    'bloomingdales.com': 'Bloomingdales', 'macys.com': 'Macys', 'anthropologie.com': 'Anthropologie',
    'freepeople.com': 'Free People', 'urbanoutfitters.com': 'Urban Outfitters', 'abercrombie.com': 'Abercrombie',
    'aritzia.com': 'Aritzia', 'lululemon.com': 'Lululemon', 'nike.com': 'Nike', 'adidas.com': 'Adidas',
    'bestbuy.com': 'Best Buy', 'apple.com': 'Apple', 'bhphotovideo.com': 'B&H Photo',
    'glossier.com': 'Glossier', 'rhodeskin.com': 'Rhode Skin', 'rarebeauty.com': 'Rare Beauty',
    'summerfridays.com': 'Summer Fridays', 'tower28beauty.com': 'Tower 28', 'meritbeauty.com': 'Merit',
    'kosas.com': 'Kosas', 'saiehello.com': 'Saie', 'charlottetilbury.com': 'Charlotte Tilbury',
}

PROMO_CODE_RE = re.compile(
    r"""(?:use\s+code|promo\s+code|discount\s+code|coupon\s+code|code)\s*[:\-]?\s*["']?([A-Z0-9]{3,20})["']?""",
    re.IGNORECASE,
)
PROMO_STOPWORDS = frozenset({
    'FOR', 'THE', 'AND', 'WITH', 'OFF', 'HERE', 'LINK', 'BELOW', 'SHOP', 'CODE', 'USE', 'SAVE',
    'HTTP', 'HTTPS', 'WWW', 'COM', 'FREE', 'NEW', 'GET', 'YOUR', 'THIS', 'THAT', 'FROM',
})


def host_of(url: str) -> str:
    try:
        h = (urlparse(url).hostname or '').lower().strip('.')
    except Exception:
        return ''
    return h[4:] if h.startswith('www.') else h


def host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith('.' + suffix)


def is_amazon_host(host: str) -> bool:
    return bool(re.match(r'^(?:[a-z0-9-]+\.)*amazon\.(?:com|co\.uk|ca|de|fr|it|es|co\.jp|com\.au|in|nl|se|pl|com\.mx|com\.br)$', host))


def extract_embedded_destination(url: str) -> str | None:
    """Pulls an embedded merchant URL from affiliate query params without making HTTP requests."""
    try:
        qs = parse_qs(urlparse(url).query, keep_blank_values=False)
    except Exception:
        return None
    for k in EMBEDDED_DEST_PARAMS:
        vals = qs.get(k) or qs.get(k.upper())
        if not vals:
            continue
        raw = unquote(vals[0]).strip()
        if raw.startswith(('http://', 'https://')):
            return raw
    return None


def classify_url(url: str) -> dict[str, Any]:
    """Classifies a URL against the versioned affiliate rule table.

    Returns {'isCommercial': bool, 'network': str|None, 'ruleVersion': str, 'domain': str,
             'embeddedUrl': str|None, 'destinationDomain': str|None}.
    """
    u = (url or '').strip()
    if not u.startswith(('http://', 'https://')):
        return {'isCommercial': False, 'network': None, 'ruleVersion': RULE_VERSION,
                'domain': '', 'embeddedUrl': None, 'destinationDomain': None}
    parsed = urlparse(u)
    host = host_of(u)
    if not host:
        return {'isCommercial': False, 'network': None, 'ruleVersion': RULE_VERSION,
                'domain': '', 'embeddedUrl': None, 'destinationDomain': None}

    qs_lower = {k.lower(): [v for v in vs if v] for k, vs in parse_qs(parsed.query).items()}
    embedded = extract_embedded_destination(u)
    dest_domain = host_of(embedded) if embedded else host

    # 1. Explicit network hosts
    for net, suffixes in NETWORK_HOST_RULES:
        if any(host_matches(host, s) for s in suffixes):
            return {'isCommercial': True, 'network': net, 'ruleVersion': RULE_VERSION,
                    'domain': host, 'embeddedUrl': embedded, 'destinationDomain': dest_domain}

    # 2. Amazon Associates requires tag= on amazon.* domains (bare amazon links are organic)
    if is_amazon_host(host):
        if qs_lower.get('tag'):
            return {'isCommercial': True, 'network': 'amazon_associates', 'ruleVersion': RULE_VERSION,
                    'domain': host, 'embeddedUrl': None, 'destinationDomain': host}
        return {'isCommercial': False, 'network': None, 'ruleVersion': RULE_VERSION,
                'domain': host, 'embeddedUrl': None, 'destinationDomain': host}

    # 3. Network-specific query parameters on merchant domains
    for net, params in NETWORK_PARAM_RULES:
        if any(qs_lower.get(p) for p in params):
            return {'isCommercial': True, 'network': net, 'ruleVersion': RULE_VERSION,
                    'domain': host, 'embeddedUrl': embedded, 'destinationDomain': dest_domain}

    # 4. Direct referral / affiliate parameters (skip known non-commercial social/tool hosts)
    if not any(host_matches(host, nh) for nh in NON_COMMERCIAL_HOSTS):
        utm_med = (qs_lower.get('utm_medium') or [''])[0].lower()
        utm_src = (qs_lower.get('utm_source') or [''])[0].lower()
        if any(qs_lower.get(p) for p in DIRECT_REFERRAL_PARAMS) or utm_med in ('affiliate', 'affiliates', 'influencer', 'creator') or utm_src in ('shopmy', 'ltk', 'rewardstyle', 'mavely', 'impact', 'awin', 'cj', 'shareasale', 'rakuten', 'levanta'):
            # Avoid false positive on ?ref=nav / ?ref=home / ?ref=header
            ref_val = (qs_lower.get('ref') or [''])[0].lower()
            if list(k for k in DIRECT_REFERRAL_PARAMS if qs_lower.get(k)) == ['ref'] and ref_val in (
                'nav', 'home', 'header', 'footer', 'menu', 'logo', 'search', 'share', 'copy',
            ):
                pass
            else:
                return {'isCommercial': True, 'network': 'direct_referral', 'ruleVersion': RULE_VERSION,
                        'domain': host, 'embeddedUrl': embedded, 'destinationDomain': dest_domain}

    return {'isCommercial': False, 'network': None, 'ruleVersion': RULE_VERSION,
            'domain': host, 'embeddedUrl': embedded, 'destinationDomain': dest_domain}


def normalize_brand_label(name: str | None) -> str | None:
    if not name:
        return None
    s = re.sub(r'\s+', ' ', str(name)).strip(' -|:;,/')
    if not s or len(s) < 2 or len(s) > 80:
        return None
    if s.lower() in ('unknown', 'none', 'n/a', 'other', 'shop', 'store', 'home', 'link', 'click here'):
        return None
    return s


def brand_key(name: str | None) -> str:
    if not name:
        return ''
    s = str(name).lower().strip()
    s = re.sub(r'^https?://', '', s)
    s = re.sub(r'^www\.', '', s)
    s = s.split('/', 1)[0]
    s = re.sub(r'\.(com|co\.uk|co|net|org|io|shop|store|us|ca|de|fr)$', '', s)
    return re.sub(r'[^a-z0-9]+', '', s)


def domain_to_brand_or_retailer(domain: str | None) -> tuple[str | None, str | None]:
    """Returns (brand, retailer) inferred conservatively from a merchant domain."""
    d = (domain or '').lower().strip('.')
    if d.startswith('www.'):
        d = d[4:]
    if not d:
        return None, None
    # Do not treat affiliate network redirector hosts as brands/retailers
    for _, suffixes in NETWORK_HOST_RULES:
        if any(host_matches(d, s) for s in suffixes):
            return None, None
    if any(host_matches(d, nh) for nh in NON_COMMERCIAL_HOSTS) or d in SHORTENER_HOSTS:
        return None, None
    if d in RETAILER_DOMAINS:
        lbl = RETAILER_DOMAINS[d]
        if d in ('amazon.com', 'amazon.co.uk', 'amazon.ca', 'amazon.de', 'sephora.com', 'ulta.com',
                 'nordstrom.com', 'target.com', 'walmart.com', 'revolve.com', 'shopbop.com',
                 'net-a-porter.com', 'saksfifthavenue.com', 'bloomingdales.com', 'macys.com',
                 'bestbuy.com', 'bhphotovideo.com'):
            return None, lbl
        return lbl, lbl
    parts = d.split('.')
    if len(parts) >= 2:
        root = parts[-2] if not (len(parts) >= 3 and parts[-2] in ('co', 'com', 'org')) else parts[-3]
        if len(root) >= 3 and root not in ('shop', 'store', 'get', 'try', 'buy', 'app', 'link', 'go'):
            lbl = root.capitalize()
            return lbl, d
    return None, d


def extract_promo_codes(text: str | None) -> list[str]:
    """Extracts explicit promo/discount codes from public text (never emails or phones)."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in PROMO_CODE_RE.finditer(text):
        code = m.group(1).strip().upper()
        if code in PROMO_STOPWORDS or code.isdigit() or len(code) < 3:
            continue
        if code not in seen:
            seen.add(code)
            found.append(code)
    return found


def is_safe_public_url(url: str) -> bool:
    """Blocks non-HTTP(S), credentials in URL, localhost, and any non-global IP (SSRF protection)."""
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme not in ('http', 'https'):
        return False
    if p.username or p.password:
        return False
    host = (p.hostname or '').strip().lower()
    if not host or host in ('localhost', 'localhost.localdomain') or host.endswith(('.local', '.internal', '.localhost')):
        return False
    # Direct IP literal check
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved)
    except ValueError:
        pass
    # DNS resolution check
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    except Exception:
        return False
    if not infos:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False
    return True


async def resolve_redirect_safe(c: httpx.AsyncClient, url: str, max_hops: int = 4) -> str | None:
    """Follows redirects manually with SSRF check on every hop. Never follows private IPs."""
    cur = url
    for _ in range(max_hops):
        if not is_safe_public_url(cur):
            return None
        try:
            r = await c.head(cur, follow_redirects=False, timeout=8)
            if r.status_code in (405, 501):
                r = await c.get(cur, follow_redirects=False, timeout=8)
        except Exception:
            return None
        if r.status_code in (301, 302, 303, 307, 308):
            loc = (r.headers.get('location') or '').strip()
            if not loc:
                return cur
            if loc.startswith('/'):
                p = urlparse(cur)
                loc = f'{p.scheme}://{p.netloc}{loc}'
            if not loc.startswith(('http://', 'https://')):
                return cur
            cur = loc
            continue
        return cur
    return cur if is_safe_public_url(cur) else None


VOLATILE_QUERY_PARAMS = frozenset({
    'clickid', 'cid', 'li', 'sms_click_id', 'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_referrer',
})


def canonical_link_for_diff(url: str) -> str:
    """Normalizes a commercial URL for monitoring diffs by stripping volatile per-fetch click IDs."""
    u = (url or '').strip()
    emb = extract_embedded_destination(u)
    target = emb or u
    try:
        p = urlparse(target)
        host = (p.hostname or '').lower()
        path = (p.path or '').rstrip('/')
        qs = parse_qs(p.query, keep_blank_values=False)
        kept = sorted((k.lower(), v[0]) for k, v in qs.items() if k.lower() not in VOLATILE_QUERY_PARAMS and v)
        qstr = '&'.join(f'{k}={v}' for k, v in kept)
        return f'{host}{path}?{qstr}' if qstr else f'{host}{path}'
    except Exception:
        return u
