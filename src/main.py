from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
from apify import Actor

from . import ltk as LTK
from . import shopmy as SM
from . import failsafe
from .common import UA, now_iso, parse_brand, to_list

STATE_STORE = 'creator-commerce-finder-state'
EV_CREATOR, EV_PRODUCT = 'creator', 'product-link'
PLATFORMS = ('shopmy', 'ltk')


def state_key(k: str) -> str:
    return re.sub(r"[^a-zA-Z0-9!\-_.'()]", '-', k.strip())[:200] or 'default'


class Output:
    def __init__(self, seen: dict[str, str], had_state: bool, only_new: bool):
        self.seen, self.had_state, self.only_new = seen, had_state, only_new
        self.new_state: dict[str, str] = {}
        self.cm = Actor.get_charging_manager()
        self.pushed = {p: 0 for p in PLATFORMS}
        self.products = 0
        self.limit_hit = False

    def skip(self, row: dict[str, Any]) -> bool:
        key = f"{row['platform']}:{row['brandKey']}:{row['creatorId']}"
        known = key in self.seen
        row['isNew'] = (not known) if self.had_state else True
        if known:
            self.new_state[key] = row['scrapedAt']
        return self.only_new and known

    async def push(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        allowed = self.cm.calculate_max_event_charge_count_within_limit(EV_CREATOR)
        if allowed is not None and allowed < len(rows):
            rows, self.limit_hit = rows[:max(0, int(allowed))], True
        n_prod = sum(len(r['products']) for r in rows)
        p_allowed = self.cm.calculate_max_event_charge_count_within_limit(EV_PRODUCT)
        if p_allowed is not None and p_allowed < n_prod:  # keep rows, trim product lists to budget
            left = max(0, int(p_allowed))
            for r in rows:
                r['products'] = r['products'][:left]
                left -= len(r['products'])
            n_prod, self.limit_hit = sum(len(r['products']) for r in rows), True
        for r in rows:
            self.new_state[f"{r['platform']}:{r.pop('brandKey', '')}:{r['creatorId']}"] = r['scrapedAt']
            r['productsReturned'] = len(r['products'])
        await Actor.push_data(rows, charged_event_name=EV_CREATOR)
        if n_prod:
            await Actor.charge(EV_PRODUCT, count=n_prod)
        self.pushed[rows[0]['platform']] += len(rows)
        self.products += n_prod
        return len(rows)


async def main() -> None:
    async with Actor, failsafe.guard():
        inp: dict[str, Any] = await Actor.get_input() or {}
        brands = [parse_brand(b) for b in dict.fromkeys(to_list(inp.get('brands')))]
        brands = [b for b in brands if b['key']]
        if not brands:
            # Bad input is not a crash: end SUCCEEDED with one free explanatory row (Store QA + schedules stay green).
            note = ('Add at least one brand name or domain in "Brands" (e.g. Rhode or glossier.com). '
                    f'Got: {to_list(inp.get("brands"))[:5]}')
            await Actor.push_data({'rowType': 'status', 'status': 'invalid_input', 'charged': False, 'note': note,
                                   'scrapedAt': now_iso()})
            await Actor.set_status_message(f'Nothing scraped: {note}'[:900], is_terminal=True)
            return
        platforms = [p for p in to_list(inp.get('platforms')) if p in PLATFORMS] or list(PLATFORMS)
        max_creators = int(inp.get('maxCreatorsPerBrand') if inp.get('maxCreatorsPerBrand') is not None else 50)
        max_products = int(inp.get('maxProductsPerCreator') if inp.get('maxProductsPerCreator') is not None else 5)
        details = inp.get('includeProfileDetails', True)
        want_followers = bool(inp.get('includeLtkFollowers', False))
        only_new = bool(inp.get('onlyNew'))

        store = await Actor.open_key_value_store(name=STATE_STORE)
        skey = state_key(inp.get('monitorKey') or 'default')
        prev = await store.get_value(skey) if only_new else None
        out = Output(dict(prev or {}), prev is not None, only_new)
        scraped = now_iso()
        summary: list[dict[str, Any]] = []
        sem = asyncio.Semaphore(5)

        async def guarded(coro_fn, *a):
            async with sem:
                try:
                    await coro_fn(*a)
                except Exception as ex:  # keep the base row
                    Actor.log.debug(f'enrich failed: {ex}')

        async with httpx.AsyncClient(timeout=httpx.Timeout(40, connect=20), headers={'User-Agent': UA},
                                     limits=httpx.Limits(max_connections=8), follow_redirects=True) as c:
            for b in brands:
                for plat in platforms:
                    if out.limit_hit:
                        break
                    mod = SM if plat == 'shopmy' else LTK
                    try:
                        found, info = await mod.collect(c, b, 0 if only_new else max_creators, max_products, log=Actor.log.info)
                        raw = list(found.values())
                        # skip known creators before paying for enrichment
                        probe = []
                        for r in raw:
                            row = {'platform': plat, 'brandKey': b['key'], 'creatorId': r['creatorId'],
                                   'scrapedAt': scraped}
                            if not out.skip(row):
                                r['_isNew'] = row['isNew']
                                probe.append(r)
                        if max_creators:  # cap after the onlyNew filter so new creators below the top-N surface
                            probe = probe[:max_creators]
                        if details and probe:
                            if plat == 'shopmy':
                                await asyncio.gather(*(guarded(SM.enrich, c, r) for r in probe))
                            else:
                                try:
                                    await LTK.enrich_batch(c, probe)
                                except Exception as ex:
                                    Actor.log.warning(f'LTK profile details failed: {ex}')
                        if plat == 'ltk' and want_followers and probe:
                            await asyncio.gather(*(guarded(LTK.followers, c, r) for r in probe))
                        rows = []
                        for r in probe:
                            row = mod.to_row(r, b)
                            row.update({'brandKey': b['key'], 'isNew': r['_isNew'], 'scrapedAt': scraped,
                                        'sourceInput': b['input']})
                            rows.append(row)
                        info['creatorsOutput'] = await out.push(rows)
                    except Exception as ex:
                        info = {'platform': plat, 'input': b['input'], 'error': f'{type(ex).__name__}: {ex}'[:300]}
                        Actor.log.warning(f'{plat} {b["input"]}: {info["error"]}')
                    summary.append(info)

        if only_new:
            merged = {**out.seen, **out.new_state}
            if len(merged) > 200_000:
                merged = dict(sorted(merged.items(), key=lambda kv: kv[1] or '', reverse=True)[:200_000])
            await store.set_value(skey, merged)
        total = sum(out.pushed.values())
        await Actor.set_value('SUMMARY', {'totalCreators': total, 'productLinks': out.products,
                                          **{f'{k}Creators': v for k, v in out.pushed.items()}, 'inputs': summary})
        msg = (f'Saved {total} creator rows (ShopMy {out.pushed["shopmy"]}, LTK {out.pushed["ltk"]}) '
               f'with {out.products} product links.')
        if out.limit_hit:
            msg += ' Stopped early: maximum charge for this run reached.'
        if only_new and prev is None:
            msg += ' First monitor run: all creators saved as baseline; next runs output only new ones.'
        if total == 0 and not only_new:
            # Never finish with an empty dataset: one free explanatory row (no charge event).
            await Actor.push_data({'rowType': 'status', 'status': 'no_creators_found', 'charged': False, 'inputs': summary,
                                   'note': 'No ShopMy or LTK creators found for these brands. Use the brand name as shoppers '
                                           'search it (e.g. "Rare Beauty"), or try another platform.'})
            msg += ' No creators matched: see the status row.'
        Actor.log.info(msg)
        await Actor.set_status_message(msg, is_terminal=True)
