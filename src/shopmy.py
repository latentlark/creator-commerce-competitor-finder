"""ShopMy public shop endpoints (no login): product search with top promoting curators + public creator profiles."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

import httpx

from .common import bio_contacts, brand_matches, social_map, split_links

API = 'https://api.shopmy.us/api'
HEADERS = {'Origin': 'https://shopmy.us', 'Referer': 'https://shopmy.us/', 'Accept': 'application/json'}
PAGE_SIZE = 50
MAX_PAGES = 10


async def get_json(c: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    r = await c.get(f'{API}/{path}', params=params, headers=HEADERS)
    if r.status_code == 401:
        raise PermissionError(f'ShopMy {path} now requires login (401)')
    r.raise_for_status()
    return r.json()


async def search_products(c: httpx.AsyncClient, query: str, max_pages: int = MAX_PAGES):
    seen: set[Any] = set()
    for page in range(max_pages):
        d = await get_json(c, 'Shop/products', {'query': query, 'limit': PAGE_SIZE, 'page': page})
        res = [p for p in d.get('results') or [] if p.get('id') not in seen]
        seen |= {p.get('id') for p in res}
        if not res:
            return
        yield res
        if not d.get('hasMore'):
            return


def product_link(p: dict[str, Any]) -> dict[str, Any]:
    return {
        'title': (p.get('title') or '').strip() or None,
        'url': p.get('fallbackUrl'),
        'price': p.get('fallbackPrice'),
        'currency': p.get('fallbackPriceCurrency'),
        'imageUrl': p.get('image'),
        'category': p.get('Category_name'),
        'platformPromoters': p.get('num_promoters'),
    }


async def collect(c: httpx.AsyncClient, brand: dict[str, str], max_creators: int, max_products: int,
                  log: Callable[[str], Any] = print) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Returns {username: creator} for one brand, ranked by the creator's monthly clicks on the brand."""
    creators: dict[str, dict[str, Any]] = {}
    info = {'platform': 'shopmy', 'input': brand['input'], 'productsScanned': 0, 'brandProducts': 0,
            'brandNames': set()}
    async for page in search_products(c, brand['query']):
        for p in page:
            info['productsScanned'] += 1
            if not brand_matches([p.get('AllBrand_name') or ''], brand['key']):
                continue
            info['brandProducts'] += 1
            info['brandNames'].add(p.get('AllBrand_name'))
            link = product_link(p)
            for cur in (p.get('curators') or []) + (p.get('circleCurators') or []):
                u = cur.get('username')
                if not u:
                    continue
                row = creators.setdefault(u, {
                    'creatorId': str(cur.get('id')), 'handle': u, 'creatorName': cur.get('name'),
                    'avatarUrl': cur.get('image'), 'brandMonthlyClicks': 0, 'products': [], 'productsCount': 0,
                    'brandMatched': p.get('AllBrand_name')})
                row['brandMonthlyClicks'] += int(cur.get('monthlyClicks') or 0)
                row['productsCount'] += 1
                if len(row['products']) < max_products and link['url'] not in {x['url'] for x in row['products']}:
                    row['products'].append({**link, 'creatorMonthlyClicks': cur.get('monthlyClicks')})
    try:  # helps users pick the exact brand when names collide (Rhode vs Rhode Skin)
        d = await get_json(c, 'Shop/search/brands', {'query': brand['query']})
        info['platformBrandsForQuery'] = [b.get('name') for b in (d.get('brands') or [])[:10]]
    except Exception:
        pass
    ranked = sorted(creators.values(), key=lambda r: (-r['brandMonthlyClicks'], -r['productsCount']))
    if max_creators:
        ranked = ranked[:max_creators]
    info['creatorsFound'] = len(creators)
    info['brandNames'] = sorted(x for x in info['brandNames'] if x)
    log(f'ShopMy "{brand["query"]}": {info["brandProducts"]} brand products, {len(creators)} creators')
    return {r['handle']: r for r in ranked}, info


async def enrich(c: httpx.AsyncClient, row: dict[str, Any]) -> dict[str, Any]:
    d = await get_json(c, f'Users/username/{row["handle"]}')
    u = d.get('user') or {}
    links = split_links(u.get('social_links'))
    emails, bio_urls = bio_contacts(u.get('description'))
    row.update({
        'creatorName': u.get('name') or row.get('creatorName'),
        'bio': u.get('description'),
        'socialLinks': links,
        'socials': social_map(links),
        'bioEmails': emails,
        'bioLinks': bio_urls,
        'joinedPlatformAt': u.get('createdAt'),
    })
    return row


def to_row(r: dict[str, Any], brand: dict[str, str]) -> dict[str, Any]:
    return {
        'platform': 'shopmy',
        'brand': brand['input'],
        'brandMatched': r.get('brandMatched'),
        'handle': r['handle'],
        'creatorName': r.get('creatorName'),
        'profileUrl': f'https://shopmy.us/{r["handle"]}',
        'creatorId': r.get('creatorId'),
        'followers': None,
        'brandProductsCount': r['productsCount'],
        'brandMonthlyClicks': r['brandMonthlyClicks'],
        'products': r['products'],
        'lastSeenAt': None,
        'bio': r.get('bio'),
        'socials': r.get('socials') or {},
        'socialLinks': r.get('socialLinks') or [],
        'bioEmails': r.get('bioEmails') or [],
        'bioLinks': r.get('bioLinks') or [],
        'avatarUrl': r.get('avatarUrl'),
        'joinedPlatformAt': r.get('joinedPlatformAt'),
    }
