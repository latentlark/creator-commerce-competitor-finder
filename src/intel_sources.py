"""Source collectors for creator_affiliate_intel mode (ShopMy, LTK, YouTube API v3, blogs, best-effort bio pages)."""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

from .common import request_json, split_links
from .ltk import HEADERS as LTK_HEADERS
from .networks import (
    classify_url,
    domain_to_brand_or_retailer,
    extract_promo_codes,
    host_matches,
    host_of,
    is_safe_public_url,
    normalize_brand_label,
)
from .shopmy import API as SM_API
from .shopmy import HEADERS as SM_HEADERS

URL_IN_TEXT_RE = re.compile(r'https?://[^\s<>"\')\\]+', re.IGNORECASE)
HREF_RE = re.compile(r"""href\s*=\s*["'](https?://[^"'\s<>]+|/[^"'\s<>]*)["']""", re.IGNORECASE)
JSON_URL_RE = re.compile(r'"(?:url|href|link)"\s*:\s*"(https?://[^"\\]+)"', re.IGNORECASE)

BLOCK_MARKERS = (
    'just a moment...',
    'cf-browser-verification',
    'challenge-platform',
    'attention required! | cloudflare',
    'verify you are human',
    'enable javascript and cookies to continue',
    'access denied',
)

# Hosts we never treat as creator-owned blogs or profile sources.
EXCLUDED_PROFILE_HOSTS = (
    'amazon.com', 'amazon.co.uk', 'amazon.ca', 'amazon.de', 'amazon.fr', 'amazon.it', 'amazon.es',
    'walmart.com', 'target.com', 'tiktok.com', 'instagram.com', 'lemon8-app.com', 'facebook.com', 'fb.com',
    'twitter.com', 'x.com', 'pinterest.com', 'linkedin.com', 'reddit.com', 'threads.net',
    'snapchat.com', 'discord.gg', 'discord.com', 't.me', 'telegram.me', 'spotify.com',
    'apple.com', 'podcasts.apple.com', 'music.apple.com', 'google.com', 'goo.gl', 'bit.ly',
    'tinyurl.com', 'rstyle.me', 'liketk.it', 'on.ltk.com', 'amzn.to', 'a.co', 'sjv.io',
    'pxf.io', 'awin1.com', 'shareasale.com', 'shrsl.com', 'linksynergy.com', 'skimresources.com',
    'viglink.com', 'mavely.app.link', 'mave.ly', 'levanta.io', 'lvnta.com', 'howl.me',
    'shop-links.co', 'go.shopmy.us', 'sephora.com', 'ulta.com', 'nordstrom.com', 'revolve.com',
    'shopbop.com', 'saksfifthavenue.com', 'bloomingdales.com', 'macys.com', 'bestbuy.com',
    'vimeo.com', 'twitch.tv', 'patreon.com', 'substack.com', 'wikipedia.org', 'github.com',
    'w3.org', 'schema.org', 'googleapis.com', 'gstatic.com', 'cloudflare.com', 'cloudfront.net',
)

MULTI_BRAND_RETAILERS = frozenset({
    'amazon', 'sephora', 'ulta', 'ulta beauty', 'nordstrom', 'target', 'walmart', 'revolve',
    'shopbop', 'net-a-porter', 'saks fifth avenue', 'saks', 'bloomingdales', "bloomingdale's",
    'macys', "macy's", 'best buy', 'b&h photo', 'neiman marcus', 'bergdorf goodman',
    'dermstore', 'bluemercury', 'cult beauty', 'space nk', 'selfridges', 'harrods', 'asos',
    'ssense', 'farfetch', 'mytheresa', 'fwrd', 'kohls', "kohl's", 'dicks sporting goods',
    'wayfair', 'home depot', 'lowes', 'etsy', 'ebay', 'costco', 'chewy', 'cvs', 'walgreens',
})

ASSET_EXT_RE = re.compile(r'\.(?:png|jpe?g|gif|webp|svg|ico|css|js|woff2?|ttf|eot|mp4|mov|pdf|xml|json)(?:\?|$)', re.IGNORECASE)

SHOPMY_RESERVED = frozenset({
    'collections', 'shop', 'api', 'login', 'signup', 'sign-up', 'about', 'terms', 'privacy',
    'help', 'support', 'careers', 'brands', 'creators', 'explore', 'search', 'p', 'c', 'home',
})


def clean_url(url: str) -> str:
    return html.unescape((url or '').strip()).rstrip('.,;:!?)')


def parse_profile_url(raw_url: str) -> dict[str, str] | None:
    """Classifies a URL into a supported creator profile source or None if excluded/invalid."""
    u = clean_url(raw_url)
    if not u.startswith(('http://', 'https://')):
        return None
    p = urlparse(u)
    host = host_of(u)
    if not host or ASSET_EXT_RE.search(p.path or ''):
        return None
    segs = [s for s in (p.path or '').split('/') if s]

    # ShopMy
    if host in ('shopmy.us', 'shopmy.co', 'myshlf.us'):
        if not segs:
            return None
        first = segs[0]
        if first.lower() in SHOPMY_RESERVED or first.startswith('_'):
            return None
        handle = first.lstrip('@')
        return {'platform': 'shopmy', 'handle': handle, 'url': f'https://shopmy.us/{handle}',
                'key': f'shopmy:{handle.lower()}'}

    # LTK
    if host in ('shopltk.com', 'liketoknow.it'):
        handle = None
        if len(segs) >= 2 and segs[0].lower() == 'explore':
            handle = segs[1]
        elif len(segs) == 1 and segs[0].lower() not in ('explore', 'home', 'shop', 'login', 'about', 'terms', 'privacy', 'search'):
            handle = segs[0]
        if not handle:
            return None
        handle = handle.replace('%40', '@').lstrip('@')
        if not handle:
            return None
        return {'platform': 'ltk', 'handle': handle, 'url': f'https://www.shopltk.com/explore/{quote(handle, safe="")}',
                'key': f'ltk:{handle.lower()}'}

    # YouTube
    if host in ('youtube.com', 'm.youtube.com'):
        if not segs:
            return None
        if segs[0].startswith('@'):
            h = segs[0]
            return {'platform': 'youtube', 'handle': h, 'url': f'https://www.youtube.com/{h}',
                    'key': f'youtube:{h.lower()}'}
        if len(segs) >= 2 and segs[0].lower() in ('channel', 'c', 'user'):
            ident = segs[1]
            kind = segs[0].lower()
            return {'platform': 'youtube', 'handle': ident, 'url': f'https://www.youtube.com/{kind}/{ident}',
                    'key': f'youtube:{kind}:{ident.lower()}'}
        return None

    # Best-effort bio-link hubs
    if host == 'linktr.ee' and segs:
        h = segs[0]
        if h.lower() in ('s', 'admin', 'login', 'register', 'marketplace', 'blog', 'help'):
            return None
        return {'platform': 'linktree', 'handle': h, 'url': f'https://linktr.ee/{h}',
                'key': f'linktree:{h.lower()}'}

    if host == 'beacons.ai' and segs:
        h = segs[0]
        if h.lower() in ('i', 'login', 'signup', 'pricing', 'about', 'blog', 'terms', 'privacy'):
            return None
        return {'platform': 'beacons', 'handle': h, 'url': f'https://beacons.ai/{h}',
                'key': f'beacons:{h.lower()}'}

    if host == 'stan.store' and segs:
        h = segs[0]
        if h.lower() in ('login', 'signup', 'about', 'pricing', 'terms', 'privacy'):
            return None
        return {'platform': 'stan', 'handle': h, 'url': f'https://stan.store/{h}',
                'key': f'stan:{h.lower()}'}

    # Creator-owned blog/website (exclude social, retail, affiliate redirectors)
    if any(host_matches(host, ex) for ex in EXCLUDED_PROFILE_HOSTS):
        return None
    if classify_url(u)['isCommercial']:
        return None
    base_url = f'{p.scheme}://{p.netloc}{p.path.rstrip("/")}' if p.path and p.path != '/' else f'{p.scheme}://{p.netloc}'
    return {'platform': 'blog', 'handle': host, 'url': base_url, 'key': f'blog:{host}'}


def _extract_urls_from_text(text: str | None) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in URL_IN_TEXT_RE.findall(text):
        u = clean_url(m)
        if u and u not in seen and not ASSET_EXT_RE.search(urlparse(u).path or ''):
            seen.add(u)
            out.append(u)
    return out


def _extract_urls_from_html(body: str, base_url: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in HREF_RE.findall(body) + JSON_URL_RE.findall(body):
        u = clean_url(urljoin(base_url, raw))
        if not u.startswith(('http://', 'https://')):
            continue
        if ASSET_EXT_RE.search(urlparse(u).path or ''):
            continue
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _is_blocked_html(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    low = (body or '')[:8000].lower()
    return any(m in low for m in BLOCK_MARKERS)


def _split_brand_retailer(merchant_name: str | None, title: str | None, dest_domain: str | None) -> tuple[str | None, str | None]:
    """Separates multi-brand retailers from DTC brands conservatively."""
    m = normalize_brand_label(merchant_name)
    brand, retailer = None, None
    if m:
        m_base = re.sub(r'\s*(?:\((?:us|uk|ca|au|eu|global)\)|\b(?:us|uk|canada|australia)\b)\s*$', '', m, flags=re.IGNORECASE).strip()
        if m.lower() in MULTI_BRAND_RETAILERS or m_base.lower() in MULTI_BRAND_RETAILERS:
            retailer = m
        else:
            brand = m
            retailer = m
    if not brand and title and '|' in title:
        prefix = normalize_brand_label(title.split('|', 1)[0])
        if prefix and len(prefix) <= 35 and prefix.lower() not in MULTI_BRAND_RETAILERS:
            brand = prefix
    if not brand and not retailer and dest_domain:
        b2, r2 = domain_to_brand_or_retailer(dest_domain)
        brand, retailer = b2, r2
    return brand, retailer


async def fetch_shopmy_creator(c: httpx.AsyncClient, profile: dict[str, str], max_items: int) -> dict[str, Any]:
    handle = profile['handle']
    res: dict[str, Any] = {
        'source': 'shopmy', 'url': profile['url'], 'status': 'ok', 'note': None,
        'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [],
        'truncated': False, 'itemsFound': 0,
    }
    try:
        d = await request_json(c, 'GET', f'{SM_API}/Users/username/{quote(handle, safe="")}',
                               headers=SM_HEADERS, label=f'ShopMy user {handle}')
    except RuntimeError as ex:
        msg = str(ex)
        if 'HTTP 404' in msg:
            res['status'] = 'not_found'
            res['note'] = 'ShopMy profile not found'
            return res
        if 'HTTP 403' in msg or 'HTTP 429' in msg:
            res['status'] = 'blocked'
            res['note'] = msg[:200]
            return res
        res['status'] = 'error'
        res['note'] = msg[:200]
        return res
    except Exception as ex:
        res['status'] = 'error'
        res['note'] = f'{type(ex).__name__}: {ex}'[:200]
        return res

    u = d.get('user') if isinstance(d, dict) else None
    if not isinstance(u, dict) or not d.get('exists', True):
        res['status'] = 'not_found'
        res['note'] = 'ShopMy profile does not exist'
        return res

    res['creatorName'] = (u.get('name') or '').strip() or None

    # Explicit profile links from social_links + bio (never emails/phones)
    raw_links = split_links(u.get('social_links')) + _extract_urls_from_text(u.get('description'))
    for rl in raw_links:
        parsed_p = parse_profile_url(rl)
        if parsed_p and parsed_p['key'] != profile['key']:
            res['discoveredProfiles'].append(parsed_p)
        else:
            cl = classify_url(rl)
            if cl['isCommercial']:
                b, ret = _split_brand_retailer(None, None, cl['destinationDomain'])
                res['links'].append({
                    'url': rl, 'domain': cl['domain'], 'network': cl['network'],
                    'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
                    'sourcePlatform': 'shopmy', 'sourceUrl': profile['url'], 'title': None,
                })

    # Promo codes from user.codes + description
    for code_obj in (u.get('codes') or []):
        if isinstance(code_obj, dict):
            code = (code_obj.get('code') or '').strip().upper()
            brand = normalize_brand_label(code_obj.get('brand') or code_obj.get('merchant') or code_obj.get('title'))
            if code and len(code) >= 3:
                res['promoCodes'].append({'code': code, 'brand': brand, 'sourcePlatform': 'shopmy'})
    for code in extract_promo_codes(u.get('description')):
        res['promoCodes'].append({'code': code, 'brand': None, 'sourcePlatform': 'shopmy'})

    # Public collections -> pins (capped by max_items and at most 6 collections per creator)
    cols = [col for col in (u.get('collections') or [])
            if isinstance(col, dict) and col.get('id') and not col.get('private') and not col.get('isArchived')]
    seen_urls: set[str] = {x['url'] for x in res['links']}
    for col in cols[:6]:
        if len(res['links']) >= max_items:
            res['truncated'] = True
            break
        try:
            cd = await request_json(c, 'GET', f'{SM_API}/Collections/{col["id"]}',
                                    headers=SM_HEADERS, label=f'ShopMy collection {col["id"]}')
        except Exception:
            continue
        pins = cd.get('pins') or []
        for pin in pins:
            if len(res['links']) >= max_items:
                res['truncated'] = True
                break
            if not isinstance(pin, dict) or pin.get('isHidden'):
                continue
            url = clean_url(pin.get('affiliate_link') or pin.get('link') or '')
            if not url or not url.startswith(('http://', 'https://')) or url in seen_urls:
                continue
            seen_urls.add(url)
            cl = classify_url(url)
            net = cl['network'] if cl['isCommercial'] else 'shopmy'
            md = pin.get('merchant_data') if isinstance(pin.get('merchant_data'), dict) else {}
            b, ret = _split_brand_retailer(md.get('name'), pin.get('title'), cl['destinationDomain'] or pin.get('domain'))
            res['links'].append({
                'url': url, 'domain': cl['domain'] or host_of(url), 'network': net,
                'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
                'sourcePlatform': 'shopmy', 'sourceUrl': profile['url'],
                'title': (pin.get('title') or '').strip()[:160] or None,
            })
            # Also record storefront network 'shopmy' if the pin itself used another network (e.g. amazon_associates)
            if net != 'shopmy':
                res['links'][-1]['storefrontNetwork'] = 'shopmy'
            for code in extract_promo_codes(pin.get('description')):
                res['promoCodes'].append({'code': code, 'brand': b, 'sourcePlatform': 'shopmy'})

    res['itemsFound'] = len(res['links'])
    return res


async def fetch_ltk_creator(c: httpx.AsyncClient, profile: dict[str, str], max_items: int) -> dict[str, Any]:
    handle = profile['handle']
    res: dict[str, Any] = {
        'source': 'ltk', 'url': profile['url'], 'status': 'ok', 'note': None,
        'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [],
        'truncated': False, 'itemsFound': 0,
    }
    try:
        d = await request_json(
            c, 'GET', 'https://api-gateway.rewardstyle.com/api/ltk/v2/ltks/',
            params={'display_name': handle, 'limit': min(max_items, 20)},
            headers=LTK_HEADERS, label=f'LTK creator {handle}',
        )
    except RuntimeError as ex:
        msg = str(ex)
        if 'HTTP 404' in msg or 'HTTP 400' in msg:
            res['status'] = 'not_found'
            res['note'] = 'LTK profile not found'
            return res
        if 'HTTP 403' in msg or 'HTTP 429' in msg:
            res['status'] = 'blocked'
            res['note'] = msg[:200]
            return res
        res['status'] = 'error'
        res['note'] = msg[:200]
        return res
    except Exception as ex:
        res['status'] = 'error'
        res['note'] = f'{type(ex).__name__}: {ex}'[:200]
        return res

    profiles = d.get('profiles') or []
    prof = profiles[0] if profiles and isinstance(profiles[0], dict) else None
    if not prof:
        try:
            pd = await request_json(
                c, 'GET', 'https://api-gateway.rewardstyle.com/api/ltk/v2/profiles/',
                params=[('display_names[]', handle)], headers=LTK_HEADERS, label=f'LTK profile {handle}',
            )
            pl = pd.get('profiles') or []
            prof = pl[0] if pl and isinstance(pl[0], dict) else None
        except Exception:
            prof = None
    if not prof and not (d.get('products') or []):
        res['status'] = 'not_found'
        res['note'] = 'LTK profile not found'
        return res

    if prof:
        res['creatorName'] = (prof.get('full_name') or prof.get('display_name') or '').strip() or None
        raw_links: list[str] = []
        blog = (prof.get('blog_url') or '').strip()
        if blog.startswith(('http://', 'https://')):
            raw_links.append(blog)
        raw_links.extend(_extract_urls_from_text(prof.get('bio')))
        for rl in raw_links:
            parsed_p = parse_profile_url(rl)
            if parsed_p and parsed_p['key'] != profile['key']:
                res['discoveredProfiles'].append(parsed_p)
        for code in extract_promo_codes(prof.get('bio')):
            res['promoCodes'].append({'code': code, 'brand': None, 'sourcePlatform': 'ltk'})

    ltk_by_id = {x.get('id'): x for x in (d.get('ltks') or []) if isinstance(x, dict) and x.get('id')}
    for post in ltk_by_id.values():
        for code in extract_promo_codes(post.get('caption')):
            res['promoCodes'].append({'code': code, 'brand': None, 'sourcePlatform': 'ltk'})

    products = [p for p in (d.get('products') or []) if isinstance(p, dict)]
    if len(products) > max_items:
        res['truncated'] = True
    seen_urls: set[str] = set()
    for p in products[:max_items]:
        url = clean_url((p.get('hyperlink') or '').replace('\u0026', '\\u0026'))
        if not url or not url.startswith(('http://', 'https://')) or url in seen_urls:
            continue
        seen_urls.add(url)
        cl = classify_url(url)
        net = cl['network'] if cl['isCommercial'] else 'ltk'
        b, ret = _split_brand_retailer(p.get('retailer_display_name'), None, cl['destinationDomain'])
        post_id = p.get('ltk_id')
        post_url = f'https://www.shopltk.com/explore/{quote(handle, safe="")}/posts/{post_id}' if post_id else profile['url']
        res['links'].append({
            'url': url, 'domain': cl['domain'] or host_of(url), 'network': net,
            'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
            'sourcePlatform': 'ltk', 'sourceUrl': post_url, 'title': None,
        })

    res['itemsFound'] = len(res['links'])
    return res


def _redact_key(msg: str, api_key: str) -> str:
    if api_key and api_key in msg:
        return msg.replace(api_key, '[REDACTED]')
    return msg


async def fetch_youtube_creator(c: httpx.AsyncClient, profile: dict[str, str], max_items: int,
                                api_key: str | None) -> dict[str, Any]:
    res: dict[str, Any] = {
        'source': 'youtube', 'url': profile['url'], 'status': 'ok', 'note': None,
        'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [],
        'truncated': False, 'itemsFound': 0,
    }
    if not api_key:
        res['status'] = 'skipped'
        res['note'] = 'No youtubeApiKey provided; skipped YouTube Data API v3'
        return res

    handle = profile['handle']
    p = urlparse(profile['url'])
    segs = [s for s in (p.path or '').split('/') if s]
    params: dict[str, Any] = {'part': 'snippet,contentDetails', 'key': api_key}
    if segs and segs[0].startswith('@'):
        params['forHandle'] = segs[0].lstrip('@')
    elif len(segs) >= 2 and segs[0] == 'channel':
        params['id'] = segs[1]
    else:
        params['forUsername'] = handle.lstrip('@')

    try:
        r = await c.get('https://www.googleapis.com/youtube/v3/channels', params=params, timeout=15)
        if r.status_code in (401, 403):
            res['status'] = 'blocked'
            res['note'] = f'YouTube API HTTP {r.status_code} (check API key or quota)'
            return res
        if r.status_code != 200:
            res['status'] = 'error'
            res['note'] = f'YouTube API HTTP {r.status_code}'
            return res
        cd = r.json()
    except Exception as ex:
        res['status'] = 'error'
        res['note'] = _redact_key(f'{type(ex).__name__}: {ex}', api_key)[:200]
        return res

    items = cd.get('items') or []
    if not items:
        res['status'] = 'not_found'
        res['note'] = 'YouTube channel not found'
        return res

    ch = items[0]
    snip = ch.get('snippet') or {}
    res['creatorName'] = (snip.get('title') or '').strip() or None
    uploads = ((ch.get('contentDetails') or {}).get('relatedPlaylists') or {}).get('uploads')

    texts: list[tuple[str, str]] = [(profile['url'], snip.get('description') or '')]
    if uploads:
        try:
            vr = await c.get(
                'https://www.googleapis.com/youtube/v3/playlistItems',
                params={'part': 'snippet', 'playlistId': uploads, 'maxResults': min(max_items, 30), 'key': api_key},
                timeout=15,
            )
            if vr.status_code == 200:
                vd = vr.json()
                for vi in (vd.get('items') or []):
                    vsn = vi.get('snippet') or {}
                    vid = (vsn.get('resourceId') or {}).get('videoId')
                    vurl = f'https://www.youtube.com/watch?v={vid}' if vid else profile['url']
                    texts.append((vurl, vsn.get('description') or ''))
        except Exception as ex:
            res['note'] = _redact_key(f'playlistItems error: {type(ex).__name__}', api_key)

    seen_urls: set[str] = set()
    for src_url, text in texts:
        for code in extract_promo_codes(text):
            res['promoCodes'].append({'code': code, 'brand': None, 'sourcePlatform': 'youtube'})
        for u in _extract_urls_from_text(text):
            parsed_p = parse_profile_url(u)
            if parsed_p and parsed_p['key'] != profile['key']:
                res['discoveredProfiles'].append(parsed_p)
                continue
            cl = classify_url(u)
            if cl['isCommercial'] and u not in seen_urls:
                if len(res['links']) >= max_items:
                    res['truncated'] = True
                    break
                seen_urls.add(u)
                b, ret = _split_brand_retailer(None, None, cl['destinationDomain'])
                res['links'].append({
                    'url': u, 'domain': cl['domain'], 'network': cl['network'],
                    'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
                    'sourcePlatform': 'youtube', 'sourceUrl': src_url, 'title': None,
                })

    res['itemsFound'] = len(res['links'])
    return res


async def fetch_biolink_page(c: httpx.AsyncClient, profile: dict[str, str], max_items: int,
                             blocked_sources: set[str]) -> dict[str, Any]:
    """Best-effort collector for Linktree, Beacons, Stan. Stops source on 403/challenge."""
    src = profile['platform']
    res: dict[str, Any] = {
        'source': src, 'url': profile['url'], 'status': 'ok', 'note': None,
        'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [],
        'truncated': False, 'itemsFound': 0, 'blockedNow': False,
    }
    if src in blocked_sources:
        res['status'] = 'blocked'
        res['note'] = f'{src} stopped earlier in this run after block/challenge'
        return res
    if not is_safe_public_url(profile['url']):
        res['status'] = 'error'
        res['note'] = 'Blocked unsafe URL'
        return res
    try:
        r = await c.get(profile['url'], headers={'Accept': 'text/html'}, timeout=12)
    except Exception as ex:
        res['status'] = 'error'
        res['note'] = f'{type(ex).__name__}: {ex}'[:180]
        return res

    if r.status_code == 404:
        res['status'] = 'not_found'
        res['note'] = f'{src} page not found'
        return res
    if _is_blocked_html(r.status_code, r.text):
        blocked_sources.add(src)
        res['status'] = 'blocked'
        res['blockedNow'] = True
        res['note'] = f'{src} returned HTTP {r.status_code} or bot challenge; stopped {src} for this run'
        return res
    if r.status_code >= 400:
        res['status'] = 'error'
        res['note'] = f'{src} HTTP {r.status_code}'
        return res

    seen_urls: set[str] = set()
    for u in _extract_urls_from_html(r.text, profile['url']):
        if host_of(u) == host_of(profile['url']):
            continue
        parsed_p = parse_profile_url(u)
        if parsed_p and parsed_p['key'] != profile['key']:
            res['discoveredProfiles'].append(parsed_p)
            continue
        cl = classify_url(u)
        if cl['isCommercial'] and u not in seen_urls:
            if len(res['links']) >= max_items:
                res['truncated'] = True
                break
            seen_urls.add(u)
            b, ret = _split_brand_retailer(None, None, cl['destinationDomain'])
            res['links'].append({
                'url': u, 'domain': cl['domain'], 'network': cl['network'],
                'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
                'sourcePlatform': src, 'sourceUrl': profile['url'], 'title': None,
            })

    res['itemsFound'] = len(res['links'])
    return res


async def fetch_blog_creator(c: httpx.AsyncClient, profile: dict[str, str], max_items: int) -> dict[str, Any]:
    """Capped creator-owned blog collector (homepage + up to 2 shop/links/post pages on same host)."""
    res: dict[str, Any] = {
        'source': 'blog', 'url': profile['url'], 'status': 'ok', 'note': None,
        'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [],
        'truncated': False, 'itemsFound': 0,
    }
    if not is_safe_public_url(profile['url']):
        res['status'] = 'error'
        res['note'] = 'Blocked unsafe or private URL'
        return res
    try:
        r = await c.get(profile['url'], headers={'Accept': 'text/html'}, timeout=12)
    except Exception as ex:
        res['status'] = 'error'
        res['note'] = f'{type(ex).__name__}: {ex}'[:180]
        return res

    if r.status_code == 404:
        res['status'] = 'not_found'
        res['note'] = 'Blog page not found'
        return res
    if _is_blocked_html(r.status_code, r.text):
        res['status'] = 'blocked'
        res['note'] = f'Blog returned HTTP {r.status_code} or challenge'
        return res
    if r.status_code >= 400:
        res['status'] = 'error'
        res['note'] = f'Blog HTTP {r.status_code}'
        return res

    base_host = host_of(profile['url'])
    pages = [(profile['url'], r.text)]
    # Follow at most 2 same-host shop/links/favorites pages
    sub_urls: list[str] = []
    for u in _extract_urls_from_html(r.text, profile['url']):
        if host_of(u) == base_host and u.rstrip('/') != profile['url'].rstrip('/'):
            path_low = (urlparse(u).path or '').lower()
            if any(k in path_low for k in ('/shop', '/links', '/favorites', '/favourites', '/ltk', '/affiliate', '/picks')):
                if u not in sub_urls and is_safe_public_url(u):
                    sub_urls.append(u)
            if len(sub_urls) >= 2:
                break
    for su in sub_urls:
        try:
            sr = await c.get(su, headers={'Accept': 'text/html'}, timeout=10)
            if sr.status_code == 200 and not _is_blocked_html(sr.status_code, sr.text):
                pages.append((su, sr.text))
        except Exception:
            continue

    seen_urls: set[str] = set()
    for page_url, body in pages:
        for code in extract_promo_codes(re.sub(r'<[^>]+>', ' ', body[:50000])):
            res['promoCodes'].append({'code': code, 'brand': None, 'sourcePlatform': 'blog'})
        for u in _extract_urls_from_html(body, page_url):
            if host_of(u) == base_host:
                continue
            parsed_p = parse_profile_url(u)
            if parsed_p and parsed_p['key'] != profile['key']:
                res['discoveredProfiles'].append(parsed_p)
                continue
            cl = classify_url(u)
            if cl['isCommercial'] and u not in seen_urls:
                if len(res['links']) >= max_items:
                    res['truncated'] = True
                    break
                seen_urls.add(u)
                b, ret = _split_brand_retailer(None, None, cl['destinationDomain'])
                res['links'].append({
                    'url': u, 'domain': cl['domain'], 'network': cl['network'],
                    'networkRuleVersion': cl['ruleVersion'], 'brand': b, 'retailer': ret,
                    'sourcePlatform': 'blog', 'sourceUrl': page_url, 'title': None,
                })

    res['itemsFound'] = len(res['links'])
    return res
