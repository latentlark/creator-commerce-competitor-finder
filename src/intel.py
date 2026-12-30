"""Creator affiliate intelligence mode (creator-first cross-platform audit).

Joins one creator's ShopMy and LTK storefronts with their YouTube descriptions,
creator blog, and best-effort bio-link pages (Linktree, Beacons, Stan) strictly
through explicit links (never handle matching).
"""
from __future__ import annotations

import asyncio
import math
from typing import Any

import httpx
from apify import Actor

from . import failsafe
from .common import UA, now_iso, safe_int, to_list
from .intel_sources import (
    fetch_biolink_page,
    fetch_blog_creator,
    fetch_ltk_creator,
    fetch_shopmy_creator,
    fetch_youtube_creator,
    parse_profile_url,
)
from .networks import (
    RULE_VERSION,
    SHORTENER_HOSTS,
    brand_key,
    canonical_link_for_diff,
    classify_url,
    domain_to_brand_or_retailer,
    resolve_redirect_safe,
)

EV_FOOTPRINT = 'creator-footprint'
INTEL_STATE_STORE = 'creator-affiliate-intel-state'
ALL_SOURCES = ('shopmy', 'ltk', 'youtube', 'blog', 'linktree', 'beacons', 'stan')
BEST_EFFORT_SOURCES = frozenset({'linktree', 'beacons', 'stan'})
MAX_DISCOVERED_PROFILES = 4
MAX_REDIRECTS_PER_CREATOR = 5
MAX_LINKS_STORED = 100


def _merge_seed_groups(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merges seed groups ONLY when they share an exact canonical profile key (never by handle/name)."""
    parent = list(range(len(groups)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    key_owner: dict[str, int] = {}
    for idx, g in enumerate(groups):
        for p in g['profiles']:
            k = p['key']
            if k in key_owner:
                union(key_owner[k], idx)
            else:
                key_owner[k] = idx

    merged_map: dict[int, dict[str, Any]] = {}
    for idx, g in enumerate(groups):
        r = find(idx)
        dst = merged_map.setdefault(r, {'name': None, 'profiles': {}, 'order': r})
        if not dst['name'] and g.get('name'):
            dst['name'] = g['name']
        for p in g['profiles']:
            if p['key'] not in dst['profiles']:
                dst['profiles'][p['key']] = p

    out = []
    for _, v in sorted(merged_map.items(), key=lambda kv: kv[1]['order']):
        profs = list(v['profiles'].values())
        if profs:
            out.append({'name': v['name'], 'profiles': profs})
    return out


def parse_creators_input(raw_creators: Any) -> tuple[list[dict[str, Any]], int]:
    """Parses creators input (URLs or {name, urls} objects). Returns (groups, skipped_invalid)."""
    if raw_creators is None:
        return [], 0
    if isinstance(raw_creators, (str, dict)):
        items = [raw_creators]
    elif isinstance(raw_creators, list):
        items = raw_creators
    else:
        return [], 1

    groups: list[dict[str, Any]] = []
    skipped = 0
    for item in items:
        if isinstance(item, str):
            p = parse_profile_url(item)
            if not p:
                skipped += 1
                continue
            p['linkedFrom'] = 'input'
            p['matchConfidence'] = 'input'
            groups.append({'name': None, 'profiles': [p]})
        elif isinstance(item, dict):
            name = (item.get('name') or item.get('creatorName') or '').strip() or None
            raw_urls: list[str] = []
            for field in ('urls', 'profiles', 'links'):
                val = item.get(field)
                if isinstance(val, list):
                    raw_urls.extend(str(x) for x in val if isinstance(x, str))
                elif isinstance(val, str):
                    raw_urls.append(val)
            for field in ('url', 'profileUrl', 'shopmyUrl', 'ltkUrl', 'youtubeUrl', 'blogUrl'):
                val = item.get(field)
                if isinstance(val, str) and val.strip():
                    raw_urls.append(val)
            profs = []
            seen_k: set[str] = set()
            for u in raw_urls:
                p = parse_profile_url(u)
                if p and p['key'] not in seen_k:
                    seen_k.add(p['key'])
                    p['linkedFrom'] = 'input'
                    p['matchConfidence'] = 'input'
                    profs.append(p)
            if profs:
                groups.append({'name': name, 'profiles': profs})
            else:
                skipped += 1
        else:
            skipped += 1
    return groups, skipped


async def load_dataset_seeds(dataset_id: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    """Loads creator seed profiles from an Apify dataset (e.g. a Creator Commerce run)."""
    ds_id = (dataset_id or '').strip()
    if not ds_id:
        return [], None
    try:
        res = await Actor.apify_client.dataset(ds_id).list_items(limit=max(limit * 3, 200) if limit > 0 else 2000)
        items = res.items if hasattr(res, 'items') else (res.get('items') if isinstance(res, dict) else [])
    except Exception as ex:
        return [], f'Could not read datasetId "{ds_id}": {failsafe.redact(ex)[:200]}'

    groups: list[dict[str, Any]] = []
    for row in items or []:
        if not isinstance(row, dict) or row.get('rowType') == 'status':
            continue
        profs: list[dict[str, Any]] = []
        seen_k: set[str] = set()
        primary_url = row.get('profileUrl') or row.get('url')
        primary_src = 'dataset'
        if isinstance(primary_url, str):
            p = parse_profile_url(primary_url)
            if p:
                p['linkedFrom'] = 'dataset'
                p['matchConfidence'] = 'input'
                profs.append(p)
                seen_k.add(p['key'])
                primary_src = p['key']
        for extra_field in ('socialLinks', 'bioLinks'):
            vals = row.get(extra_field)
            if isinstance(vals, list):
                for u in vals:
                    if not isinstance(u, str):
                        continue
                    ep = parse_profile_url(u)
                    if ep and ep['key'] not in seen_k:
                        seen_k.add(ep['key'])
                        ep['linkedFrom'] = primary_src
                        ep['matchConfidence'] = 'explicit_link'
                        profs.append(ep)
        if profs:
            groups.append({'name': (row.get('creatorName') or '').strip() or None, 'profiles': profs})
    return groups, None


def _match_brand_list(targets: list[tuple[str, str]], link: dict[str, Any]) -> str | None:
    if not targets:
        return None
    candidates = [
        brand_key(link.get('brand')),
        brand_key(link.get('retailer')),
        brand_key(link.get('domain')),
    ]
    title_k = brand_key(link.get('title'))
    for orig, tk in targets:
        if not tk:
            continue
        for ck in candidates:
            if ck and (ck == tk or (len(tk) >= 4 and tk in ck)):
                return orig
        if title_k and len(tk) >= 4 and tk in title_k:
            return orig
    return None


def _compute_changes(prev: dict[str, Any] | None, cur_brands: list[str], cur_networks: list[str],
                     cur_links: list[str]) -> tuple[dict[str, Any], bool]:
    if prev is None:
        return {
            'isFirstRun': True,
            'addedBrands': cur_brands,
            'removedBrands': [],
            'addedNetworks': cur_networks,
            'removedNetworks': [],
            'addedLinks': cur_links[:50],
            'removedLinks': [],
            'addedLinkCount': len(cur_links),
            'removedLinkCount': 0,
        }, True
    pb = set(prev.get('brands') or [])
    pn = set(prev.get('networks') or [])
    pl = set(prev.get('links') or [])
    cb, cn, cl = set(cur_brands), set(cur_networks), set(cur_links)
    added_b = sorted(cb - pb)
    removed_b = sorted(pb - cb)
    added_n = sorted(cn - pn)
    removed_n = sorted(pn - cn)
    added_l_all = sorted(cl - pl)
    removed_l_all = sorted(pl - cl)
    changed = bool(added_b or removed_b or added_n or removed_n or added_l_all or removed_l_all)
    return {
        'isFirstRun': False,
        'addedBrands': added_b,
        'removedBrands': removed_b,
        'addedNetworks': added_n,
        'removedNetworks': removed_n,
        'addedLinks': added_l_all[:50],
        'removedLinks': removed_l_all[:50],
        'addedLinkCount': len(added_l_all),
        'removedLinkCount': len(removed_l_all),
    }, changed


async def run_creator_affiliate_intel(
    inp: dict[str, Any],
    *,
    state_key_fn,
    deadline_epoch_fn,
    past_deadline_fn,
    low_memory_fn,
) -> None:
    scraped = now_iso()
    sources = [s for s in to_list(inp.get('sources')) if s in ALL_SOURCES] or list(ALL_SOURCES)
    sources_set = set(sources)
    youtube_api_key = (inp.get('youtubeApiKey') or '').strip() or None
    max_creators = safe_int(inp.get('maxCreators'), 25, minimum=0)
    max_items = min(100, safe_int(inp.get('maxItemsPerSource'), 30, minimum=1))
    resolve_short = bool(inp.get('resolveShortLinks', False))
    only_changes = bool(inp.get('onlyChanges', False))
    monitor_key = state_key_fn(inp.get('monitorKey') or 'default')

    comp_targets = [(b, brand_key(b)) for b in to_list(inp.get('competitorBrands')) if brand_key(b)]
    filter_targets = [(b, brand_key(b)) for b in to_list(inp.get('filterBrands')) if brand_key(b)]

    seed_groups, skipped_invalid = parse_creators_input(inp.get('creators'))
    ds_err = None
    if inp.get('datasetId'):
        ds_groups, ds_err = await load_dataset_seeds(str(inp['datasetId']), max_creators)
        seed_groups.extend(ds_groups)

    seed_groups = _merge_seed_groups(seed_groups)
    if max_creators > 0:
        seed_groups = seed_groups[:max_creators]

    if not seed_groups:
        note = ds_err or (
            'Provide at least one valid creator URL in "creators" (ShopMy, LTK, YouTube, Linktree, Beacons, Stan or blog URL) '
            'or a valid "datasetId" from a Creator Commerce run.'
        )
        if skipped_invalid:
            note += f' Skipped {skipped_invalid} unrecognized or excluded URL(s).'
        await Actor.push_data({
            'rowType': 'status', 'mode': 'creator_affiliate_intel', 'status': 'invalid_input',
            'charged': False, 'note': note, 'scrapedAt': scraped,
        })
        await Actor.set_status_message(f'Nothing scraped: {note}'[:900], is_terminal=True)
        return

    store = None
    prev_state: dict[str, Any] = {}
    if only_changes:
        try:
            store = await Actor.open_key_value_store(name=INTEL_STATE_STORE)
            raw_prev = await store.get_value(monitor_key)
            if isinstance(raw_prev, dict):
                prev_state = raw_prev
        except Exception as ex:
            Actor.log.warning(f'Could not open intel monitor state: {failsafe.redact(ex)[:200]}')

    new_state: dict[str, Any] = dict(prev_state)
    cm = Actor.get_charging_manager()
    deadline = deadline_epoch_fn()
    blocked_sources: set[str] = set()
    blocked_status_emitted: set[str] = set()
    domain_sems: dict[str, asyncio.Semaphore] = {
        'shopmy': asyncio.Semaphore(4),
        'ltk': asyncio.Semaphore(4),
        'youtube': asyncio.Semaphore(4),
        'blog': asyncio.Semaphore(3),
        'linktree': asyncio.Semaphore(2),
        'beacons': asyncio.Semaphore(2),
        'stan': asyncio.Semaphore(2),
    }

    charged_count = 0
    free_creator_rows = 0
    status_rows = 0
    unchanged_skipped = 0
    limit_hit = False
    stopped_reason: str | None = None
    absorbed_keys: set[str] = set()
    push_lock = asyncio.Lock()
    partial_reasons: set[str] = set()
    pending_state: dict[str, Any] = {}
    push_failed = False

    async def fetch_one(c: httpx.AsyncClient, p: dict[str, Any]) -> dict[str, Any]:
        plat = p['platform']
        if plat not in sources_set:
            return {'source': plat, 'url': p['url'], 'status': 'skipped', 'note': f'{plat} disabled in sources',
                    'creatorName': None, 'discoveredProfiles': [], 'links': [], 'promoCodes': [], 'truncated': False, 'itemsFound': 0}
        async with domain_sems.get(plat, asyncio.Semaphore(3)):
            if plat == 'shopmy':
                return await fetch_shopmy_creator(c, p, max_items)
            if plat == 'ltk':
                return await fetch_ltk_creator(c, p, max_items)
            if plat == 'youtube':
                return await fetch_youtube_creator(c, p, max_items, youtube_api_key)
            if plat in BEST_EFFORT_SOURCES:
                return await fetch_biolink_page(c, p, max_items, blocked_sources)
            return await fetch_blog_creator(c, p, max_items)

    async def emit_blocked_source_row(src: str, note: str) -> None:
        nonlocal status_rows
        async with push_lock:
            if src in blocked_status_emitted:
                return
            blocked_status_emitted.add(src)
            status_rows += 1
            await Actor.push_data({
                'rowType': 'status', 'mode': 'creator_affiliate_intel', 'status': 'source_blocked',
                'source': src, 'charged': False, 'note': note, 'scrapedAt': scraped,
            })

    async def process_creator(c: httpx.AsyncClient, group: dict[str, Any]) -> None:
        nonlocal charged_count, free_creator_rows, unchanged_skipped, limit_hit, stopped_reason
        if limit_hit or stopped_reason:
            return
        if past_deadline_fn(deadline):
            stopped_reason = 'time budget reached'
            return
        if low_memory_fn():
            stopped_reason = 'memory safety limit reached'
            return

        seed_keys = {p['key'] for p in group['profiles']}
        if seed_keys and seed_keys.issubset(absorbed_keys):
            return

        profiles_by_key: dict[str, dict[str, Any]] = {p['key']: dict(p) for p in group['profiles']}
        source_statuses: list[dict[str, Any]] = []
        all_links: list[dict[str, Any]] = []
        all_codes: list[dict[str, Any]] = []
        creator_name = group.get('name')
        truncated = False
        primary_failure = False
        any_ok_source = False

        hop0_results = await asyncio.gather(*(fetch_one(c, p) for p in profiles_by_key.values()))
        discovered_queue: list[tuple[str, dict[str, str]]] = []

        for prof_key, res in zip(list(profiles_by_key.keys()), hop0_results):
            if res.get('blockedNow'):
                await emit_blocked_source_row(res['source'], res.get('note') or f'{res["source"]} blocked')
            source_statuses.append({
                'source': res['source'], 'url': res['url'], 'status': res['status'],
                'itemsFound': res['itemsFound'], 'note': res.get('note'),
            })
            if res['status'] == 'ok':
                any_ok_source = True
            elif res['status'] in ('error', 'blocked') and res['source'] not in BEST_EFFORT_SOURCES:
                primary_failure = True
            if not creator_name and res.get('creatorName'):
                creator_name = res['creatorName']
            truncated = truncated or bool(res.get('truncated'))
            all_links.extend(res.get('links') or [])
            all_codes.extend(res.get('promoCodes') or [])
            for dp in (res.get('discoveredProfiles') or []):
                if dp['key'] not in profiles_by_key and dp['platform'] in sources_set:
                    discovered_queue.append((prof_key, dp))

        hop1_to_fetch: list[dict[str, Any]] = []
        for parent_key, dp in discovered_queue:
            if len(hop1_to_fetch) >= MAX_DISCOVERED_PROFILES:
                break
            if dp['key'] in profiles_by_key:
                continue
            entry = dict(dp)
            entry['linkedFrom'] = parent_key
            entry['matchConfidence'] = 'explicit_link'
            profiles_by_key[dp['key']] = entry
            hop1_to_fetch.append(entry)

        if hop1_to_fetch and not past_deadline_fn(deadline):
            hop1_results = await asyncio.gather(*(fetch_one(c, p) for p in hop1_to_fetch))
            for res in hop1_results:
                if res.get('blockedNow'):
                    await emit_blocked_source_row(res['source'], res.get('note') or f'{res["source"]} blocked')
                source_statuses.append({
                    'source': res['source'], 'url': res['url'], 'status': res['status'],
                    'itemsFound': res['itemsFound'], 'note': res.get('note'),
                })
                if res['status'] == 'ok':
                    any_ok_source = True
                elif res['status'] in ('error', 'blocked') and res['source'] in ('shopmy', 'ltk', 'youtube'):
                    primary_failure = True
                if not creator_name and res.get('creatorName'):
                    creator_name = res['creatorName']
                truncated = truncated or bool(res.get('truncated'))
                all_links.extend(res.get('links') or [])
                all_codes.extend(res.get('promoCodes') or [])

        absorbed_keys.update(profiles_by_key.keys())

        if resolve_short and all_links and not past_deadline_fn(deadline):
            resolved_n = 0
            for lk in all_links:
                if resolved_n >= MAX_REDIRECTS_PER_CREATOR:
                    break
                if lk.get('brand') or lk.get('domain') not in SHORTENER_HOSTS:
                    continue
                resolved_n += 1
                final_url = await resolve_redirect_safe(c, lk['url'])
                if final_url and final_url != lk['url']:
                    lk['resolvedUrl'] = final_url
                    cl2 = classify_url(final_url)
                    b2, r2 = domain_to_brand_or_retailer(cl2['destinationDomain'])
                    if b2 and not lk.get('brand'):
                        lk['brand'] = b2
                    if r2 and not lk.get('retailer'):
                        lk['retailer'] = r2
                    if cl2['isCommercial'] and cl2['network'] and not lk.get('network'):
                        lk['network'] = cl2['network']

        dedup_links: list[dict[str, Any]] = []
        seen_u: set[str] = set()
        for lk in all_links:
            u = lk.get('url')
            if not u or u in seen_u:
                continue
            seen_u.add(u)
            dedup_links.append(lk)

        if filter_targets:
            dedup_links = [lk for lk in dedup_links if _match_brand_list(filter_targets, lk)]

        brands_set: set[str] = set()
        retailers_set: set[str] = set()
        networks_set: set[str] = set()
        platforms_set: set[str] = set()
        conflicts: list[dict[str, Any]] = []
        seen_conflicts: set[tuple[str, str, str]] = set()

        for st in source_statuses:
            if st['status'] == 'ok':
                platforms_set.add(st['source'])

        for lk in dedup_links:
            if lk.get('brand'):
                brands_set.add(lk['brand'])
            if lk.get('retailer'):
                retailers_set.add(lk['retailer'])
            if lk.get('network'):
                networks_set.add(lk['network'])
            if lk.get('storefrontNetwork'):
                networks_set.add(lk['storefrontNetwork'])
            if lk.get('sourcePlatform'):
                platforms_set.add(lk['sourcePlatform'])
            if comp_targets:
                matched_comp = _match_brand_list(comp_targets, lk)
                if matched_comp:
                    ckey = (matched_comp.lower(), (lk.get('network') or '').lower(), lk.get('sourcePlatform') or '')
                    if ckey not in seen_conflicts:
                        seen_conflicts.add(ckey)
                        conflicts.append({
                            'competitorBrand': matched_comp,
                            'matchedBrand': lk.get('brand') or lk.get('retailer') or lk.get('domain'),
                            'network': lk.get('network'),
                            'sourcePlatform': lk.get('sourcePlatform'),
                            'url': lk.get('url'),
                        })

        promo_out: list[dict[str, Any]] = []
        seen_codes: set[tuple[str, str]] = set()
        for pc in all_codes:
            ck = (pc['code'], (pc.get('brand') or '').lower())
            if ck not in seen_codes:
                seen_codes.add(ck)
                promo_out.append(pc)

        brands_list = sorted(brands_set)
        retailers_list = sorted(retailers_set)
        networks_list = sorted(networks_set)
        platforms_list = sorted(platforms_set)
        link_urls = sorted({canonical_link_for_diff(lk['url']) for lk in dedup_links})

        primary_key = next(iter(profiles_by_key.keys()))
        prev_entry = prev_state.get(primary_key)
        if isinstance(prev_entry, dict) and (prev_entry.get('linksTruncated') or (
                'linksComplete' not in prev_entry and len(prev_entry.get('links') or []) >= MAX_LINKS_STORED)):
            # Legacy state written by 0.1.12 or earlier kept at most 100 links.
            stored = set(prev_entry.get('links') or [])
            if not (stored - set(link_urls)):
                # Every stored link is still present: nothing can have been removed, and links beyond the
                # old cap must not be reported as new.
                prev_entry = {**prev_entry, 'links': link_urls}
        changes, has_changes = _compute_changes(prev_entry, brands_list, networks_list, link_urls)
        snapshot = {
            'brands': brands_list,
            'networks': networks_list,
            'links': link_urls,  # full set: no cap, so unchanged links are never reported as new
            'linksComplete': True,
            'updatedAt': scraped,
        }
        incomplete = bool(primary_failure) or bool(truncated)
        if incomplete:
            partial_reasons.add('source error or truncated source data')
        elif not only_changes:
            new_state[primary_key] = snapshot

        if only_changes and not has_changes:
            unchanged_skipped += 1
            if not incomplete:
                pending_state[primary_key] = snapshot
            return

        if primary_failure:
            row_status = 'partial_due_to_failure' if any_ok_source else 'source_failed'
        elif not dedup_links:
            row_status = 'no_commercial_links'
        else:
            row_status = 'ok'

        should_charge = (row_status == 'ok' and len(dedup_links) >= 1)

        row: dict[str, Any] = {
            'rowType': 'creator',
            'mode': 'creator_affiliate_intel',
            'creatorId': primary_key,
            'creatorName': creator_name,
            'profiles': [
                {
                    'platform': p['platform'],
                    'url': p['url'],
                    'handle': p['handle'],
                    'linkedFrom': p.get('linkedFrom', 'input'),
                    'matchConfidence': p.get('matchConfidence', 'input'),
                }
                for p in profiles_by_key.values()
            ],
            'brands': brands_list,
            'retailers': retailers_list,
            'networks': networks_list,
            'platforms': platforms_list,
            'commercialLinkCount': len(dedup_links),
            'commercialLinks': [
                {k: v for k, v in lk.items() if k != 'storefrontNetwork'}
                for lk in dedup_links[:MAX_LINKS_STORED]
            ],
            'competitorConflicts': conflicts,
            'promoCodes': promo_out[:30],
            'changes': changes if (only_changes or primary_key in prev_state) else None,
            'sourceStatus': source_statuses,
            'networkRuleVersion': RULE_VERSION,
            'truncated': truncated or len(dedup_links) > MAX_LINKS_STORED,
            'status': row_status,
            'charged': False,
            'scrapedAt': scraped,
        }

        async with push_lock:
            nonlocal push_failed
            if push_failed:
                return
            if should_charge:
                allowed = cm.calculate_max_event_charge_count_within_limit(EV_FOOTPRINT)
                if allowed is not None and not math.isinf(allowed) and int(allowed) <= 0:
                    limit_hit = True
                    partial_reasons.add('charge limit reached')
                    return
                row['charged'] = True
                try:
                    res_p = await Actor.push_data(row, charged_event_name=EV_FOOTPRINT)
                except Exception as ex:
                    push_failed = True
                    partial_reasons.add('dataset push failed')
                    Actor.log.warning(f'Dataset push failed: {failsafe.redact(ex)[:200]}')
                    return
                charged_count += 1
                if getattr(res_p, 'event_charge_limit_reached', False):
                    limit_hit = True
                    partial_reasons.add('charge limit reached')
            else:
                try:
                    await Actor.push_data(row)
                except Exception as ex:
                    push_failed = True
                    partial_reasons.add('dataset push failed')
                    Actor.log.warning(f'Dataset push failed: {failsafe.redact(ex)[:200]}')
                    return
                free_creator_rows += 1
            if only_changes and not incomplete:
                pending_state[primary_key] = snapshot

    creator_sem = asyncio.Semaphore(6)

    async def bounded_creator(c: httpx.AsyncClient, g: dict[str, Any]) -> None:
        async with creator_sem:
            await process_creator(c, g)

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(20, connect=10),
        headers={'User-Agent': UA},
        limits=httpx.Limits(max_connections=16),
        follow_redirects=True,
    ) as client:
        batch_size = 12
        for i in range(0, len(seed_groups), batch_size):
            if limit_hit or stopped_reason:
                break
            batch = seed_groups[i:i + batch_size]
            await asyncio.gather(*(bounded_creator(client, g) for g in batch))

    if limit_hit:
        partial_reasons.add('charge limit reached')
    if stopped_reason:
        partial_reasons.add(stopped_reason)
    state_committed = None
    if only_changes and store is not None:
        if partial_reasons or push_failed:
            state_committed = False
        else:
            new_state.update(pending_state)
            try:
                await store.set_value(monitor_key, new_state)
                state_committed = True
            except Exception as ex:
                state_committed = False
                partial_reasons.add('monitor state could not be saved')
                Actor.log.warning(f'Could not save intel monitor state: {failsafe.redact(ex)[:200]}')
    if state_committed is False:
        why = ', '.join(sorted(partial_reasons)) or 'incomplete run'
        await Actor.push_data({
            'rowType': 'status', 'mode': 'creator_affiliate_intel', 'status': 'monitor_state_not_updated',
            'charged': False,
            'note': (f'This monitoring run was incomplete ({why}). The previous monitor state for monitorKey '
                     f'"{monitor_key}" was kept unchanged, so changes not delivered in this run are reported '
                     'on the next complete run. Nothing was charged for this row.'),
            'scrapedAt': scraped,
        })
        status_rows += 1

    if charged_count == 0 and free_creator_rows == 0 and status_rows == 0:
        if only_changes and unchanged_skipped > 0:
            st_code, note = 'no_changes', f'All {unchanged_skipped} creator(s) were unchanged since the last run with monitorKey "{monitor_key}".'
        elif limit_hit:
            st_code, note = 'charge_limit_reached', 'Stopped because your maximum charge limit did not cover another creator-footprint event.'
        else:
            st_code, note = 'no_results', 'No creator affiliate records could be collected from the selected sources.'
        await Actor.push_data({
            'rowType': 'status', 'mode': 'creator_affiliate_intel', 'status': st_code,
            'charged': False, 'note': note, 'scrapedAt': scraped,
        })
        status_rows += 1

    await Actor.set_value('SUMMARY', {
        'mode': 'creator_affiliate_intel',
        'scrapedAt': scraped,
        'seedCreators': len(seed_groups),
        'chargedCreators': charged_count,
        'freeCreatorRows': free_creator_rows,
        'statusRows': status_rows,
        'unchangedSkipped': unchanged_skipped,
        'blockedSources': sorted(blocked_sources),
        'youtubeSkipped': 'youtube' in sources_set and not youtube_api_key,
        'networkRuleVersion': RULE_VERSION,
        'stoppedByChargeLimit': limit_hit,
        'stoppedReason': stopped_reason,
    })

    msg = f'Saved {charged_count} charged creator footprint(s)'
    if free_creator_rows:
        msg += f', {free_creator_rows} free creator row(s)'
    if unchanged_skipped:
        msg += f', {unchanged_skipped} unchanged skipped'
    if blocked_sources:
        msg += f'. Blocked sources stopped: {", ".join(sorted(blocked_sources))}'
    if limit_hit:
        msg += ' (stopped at max charge limit)'
    elif stopped_reason:
        msg += f' (stopped early: {stopped_reason})'
    await Actor.set_status_message(msg[:900], is_terminal=True)
