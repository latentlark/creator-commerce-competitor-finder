"""LTK (LIKEtoKNOW.it / shopltk.com) public consumer endpoints, no login.

- product search:  POST api-gateway.rewardstyle.com/api/consumer_search/v1/search  (types post+product)
- posts by id:     GET  api-gateway.rewardstyle.com/api/ltk/v2/ltks/?ids[]=...      (dates + side-loaded profiles)
- followers:       SSR page www.shopltk.com/explore/<name> ("follower-statistics" state, optional)
"""
from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .common import bio_contacts, brand_matches, request_json, social_map

SEARCH = 'https://api-gateway.rewardstyle.com/api/consumer_search/v1/search'
LTKS = 'https://api-gateway.rewardstyle.com/api/ltk/v2/ltks/'
HEADERS = {'Origin': 'https://www.shopltk.com', 'Referer': 'https://www.shopltk.com/', 'Accept': 'application/json'}
PAGE_SIZE = 50
MAX_PAGES = 8  # the search caps results at 400
IDS_BATCH = 20
FOLLOWERS_RE = re.compile(r'followerStatistics:\{"([0-9a-f-]{36})":(\d+)\}')


async def search(c: httpx.AsyncClient, query: str, max_pages: int = MAX_PAGES):
    seen: set[Any] = set()
    for page in range(1, max_pages + 1):
        d = await request_json(
            c, 'POST', SEARCH,
            json_body={'query': query, 'types': ['post', 'product'], 'page': page, 'limit': PAGE_SIZE},
            headers=HEADERS, label='LTK search',
        )
        items = [i for i in d.get('items') or [] if isinstance(i, dict) and i.get('type') == 'product'
                 and i.get('product_id') not in seen]
        seen |= {i.get('product_id') for i in items}
        if not items:
            return
        yield items


def product_link(i: dict[str, Any], name: str) -> dict[str, Any]:
    safe_name = quote(name, safe='')
    return {
        'title': i.get('name'),
        'url': (i.get('rstyle_link') or '').replace('\\u0026', '&') or None,
        'price': i.get('price'),
        'currency': i.get('currency'),
        'imageUrl': i.get('image_url'),
        'retailer': (i.get('retailers') or [None])[0],
        'postUrl': f'https://www.shopltk.com/explore/{safe_name}/posts/{i["post_id"]}' if i.get('post_id') else None,
        'postId': i.get('post_id'),
    }


async def collect(c: httpx.AsyncClient, brand: dict[str, str], max_creators: int, max_products: int,
                  log: Callable[[str], Any] = print) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    creators: dict[str, dict[str, Any]] = {}
    info: dict[str, Any] = {'platform': 'ltk', 'input': brand['input'], 'productsScanned': 0, 'brandProducts': 0}
    try:
        async for items in search(c, brand['query']):
            for i in items:
                info['productsScanned'] += 1
                labels = (i.get('brands') or []) + (i.get('retailers') or [])
                if not brand_matches(labels, brand['key']):
                    continue
                info['brandProducts'] += 1
                pid, name = i.get('profile_id'), i.get('profile_display_name')
                if not pid or not name:
                    continue
                row = creators.setdefault(pid, {'creatorId': pid, 'handle': name, 'productsCount': 0, 'products': [],
                                                'postIds': [], 'brandMatched': next((b for b in labels if
                                                                                     brand_matches([b], brand['key'])), None)})
                row['productsCount'] += 1
                if i.get('post_id') and i['post_id'] not in row['postIds']:
                    row['postIds'].append(i['post_id'])
                link = product_link(i, name)
                if len(row['products']) < max_products and (link['title'] or link['url']) not in {
                        x['title'] or x['url'] for x in row['products']}:
                    row['products'].append(link)
    except Exception as ex:
        if not creators:
            raise
        info['partialError'] = f'{type(ex).__name__}: {ex}'[:240]
        log(f'LTK "{brand["query"]}" partial error after {len(creators)} creators: {info["partialError"]}')
    ranked = sorted(creators.values(), key=lambda r: -r['productsCount'])
    if max_creators > 0:
        ranked = ranked[:max_creators]
    info['creatorsFound'] = len(creators)
    log(f'LTK "{brand["query"]}": {info["brandProducts"]} brand products, {len(creators)} creators')
    return {r['creatorId']: r for r in ranked}, info


async def enrich_batch(c: httpx.AsyncClient, rows: list[dict[str, Any]],
                       log: Callable[[str], Any] | None = None) -> None:
    """Fills post dates (lastSeenAt for the brand) and profile data via side-loaded profiles."""
    want: dict[str, dict[str, Any]] = {}
    for r in rows:
        for pid in r['postIds'][:5]:
            want[pid] = r
    ids = list(want)
    profiles: dict[str, dict[str, Any]] = {}
    for k in range(0, len(ids), IDS_BATCH):
        chunk = ids[k:k + IDS_BATCH]
        try:
            d = await request_json(
                c, 'GET', LTKS, params=[('ids[]', x) for x in chunk], headers=HEADERS, label='LTK profiles'
            )
        except Exception as ex:
            if log:
                log(f'LTK profile batch {k // IDS_BATCH + 1} failed: {type(ex).__name__}: {ex}')
            continue
        for p in d.get('profiles') or []:
            if isinstance(p, dict) and p.get('id'):
                profiles[p['id']] = p
        for l in d.get('ltks') or []:
            if not isinstance(l, dict):
                continue
            r = want.get(l.get('id'))
            dp = l.get('date_published')
            if r is not None and dp and (not r.get('lastSeenAt') or dp > r['lastSeenAt']):
                r['lastSeenAt'] = dp
    for r in rows:
        p = profiles.get(r['creatorId'])
        if not p:
            continue
        links = []
        if p.get('instagram_name'):
            links.append(f'https://www.instagram.com/{p["instagram_name"]}')
        blog = (p.get('blog_url') or '').strip()
        if blog.startswith('http'):
            links.append(blog)
        emails, bio_urls = bio_contacts(p.get('bio'))
        r.update({'creatorName': p.get('full_name') or p.get('display_name'), 'bio': p.get('bio'),
                  'avatarUrl': p.get('avatar_url'), 'socialLinks': links, 'socials': social_map(links),
                  'bioEmails': emails, 'bioLinks': bio_urls})


async def followers(c: httpx.AsyncClient, row: dict[str, Any]) -> None:
    safe_handle = quote(row['handle'], safe='')
    r = await c.get(f'https://www.shopltk.com/explore/{safe_handle}', headers={'Accept': 'text/html'})
    if r.status_code != 200:
        return
    for pid, n in FOLLOWERS_RE.findall(r.text):
        if pid == row['creatorId']:
            row['followers'] = int(n)


def to_row(r: dict[str, Any], brand: dict[str, str]) -> dict[str, Any]:
    safe_handle = quote(r['handle'], safe='')
    return {
        'platform': 'ltk',
        'brand': brand['input'],
        'brandMatched': r.get('brandMatched'),
        'handle': r['handle'],
        'creatorName': r.get('creatorName'),
        'profileUrl': f'https://www.shopltk.com/explore/{safe_handle}',
        'creatorId': r['creatorId'],
        'followers': r.get('followers'),
        'brandProductsCount': r['productsCount'],
        'brandMonthlyClicks': None,
        'products': [{k: v for k, v in p.items() if k != 'postId'} for p in r['products']],
        'lastSeenAt': r.get('lastSeenAt'),
        'bio': r.get('bio'),
        'socials': r.get('socials') or {},
        'socialLinks': r.get('socialLinks') or [],
        'bioEmails': r.get('bioEmails') or [],
        'bioLinks': r.get('bioLinks') or [],
        'avatarUrl': r.get('avatarUrl'),
        'joinedPlatformAt': None,
    }
