from __future__ import annotations

import asyncio
import math
import os
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from apify import Actor

from . import failsafe
from . import ltk as LTK
from . import shopmy as SM
from .intel import run_creator_affiliate_intel
from .common import UA, now_iso, parse_brand, safe_int, to_list

STATE_STORE = 'creator-commerce-finder-state'
EV_CREATOR, EV_PRODUCT = 'creator', 'product-link'
PLATFORMS = ('shopmy', 'ltk')
TIME_MARGIN_SECS = 45
MEM_SOFT_LIMIT = 0.85


def state_key(k: str) -> str:
    return re.sub(r"[^a-zA-Z0-9!\-_.'()]", '-', str(k or '').strip())[:200] or 'default'


def deadline_epoch() -> float | None:
    raw = os.environ.get('ACTOR_TIMEOUT_AT') or os.environ.get('APIFY_TIMEOUT_AT')
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        return dt.timestamp() - TIME_MARGIN_SECS
    except ValueError:
        return None


def past_deadline(deadline: float | None) -> bool:
    return deadline is not None and datetime.now(timezone.utc).timestamp() >= deadline


def low_memory() -> bool:
    frac = failsafe.mem_fraction()
    return frac is not None and frac >= MEM_SOFT_LIMIT


class Output:
    def __init__(self, seen: dict[str, str], had_state: bool, only_new: bool):
        self.seen, self.had_state, self.only_new = seen, had_state, only_new
        self.new_state: dict[str, str] = {}
        self.cm = Actor.get_charging_manager()
        self.pushed = {p: 0 for p in PLATFORMS}
        self.products = 0
        self.limit_hit = False
        self.push_failed = False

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
        finite_allowed = allowed is not None and not math.isinf(allowed)
        if finite_allowed and allowed < len(rows):
            rows, self.limit_hit = rows[:max(0, int(allowed))], True
        if not rows:
            return 0
        n_prod = sum(len(r['products']) for r in rows)
        p_allowed = self.cm.calculate_max_event_charge_count_within_limit(EV_PRODUCT)
        if p_allowed is not None and not math.isinf(p_allowed):
            if finite_allowed and allowed > 0:
                rem_frac = max(0.0, 1.0 - (len(rows) / float(allowed)))
                p_cap = int(p_allowed * rem_frac)
            else:
                p_cap = max(0, int(p_allowed))
            if p_cap < n_prod:  # keep creator rows, trim product lists to remaining budget
                left = max(0, p_cap)
                for r in rows:
                    r['products'] = r['products'][:left]
                    left -= len(r['products'])
                n_prod, self.limit_hit = sum(len(r['products']) for r in rows), True
        keys = [f"{r['platform']}:{r.get('brandKey', '')}:{r['creatorId']}" for r in rows]
        stamps = [r['scrapedAt'] for r in rows]
        for r in rows:
            r.pop('brandKey', None)
            r['productsReturned'] = len(r['products'])
        try:
            res_c = await Actor.push_data(rows, charged_event_name=EV_CREATOR)
        except Exception:
            self.push_failed = True
            raise
        for k, t in zip(keys, stamps):
            self.new_state[k] = t
        if getattr(res_c, 'event_charge_limit_reached', False):
            self.limit_hit = True
        if n_prod:
            res_p = await Actor.charge(EV_PRODUCT, count=n_prod)
            if getattr(res_p, 'event_charge_limit_reached', False):
                self.limit_hit = True
        self.pushed[rows[0]['platform']] += len(rows)
        self.products += n_prod
        return len(rows)


async def main() -> None:
    async with Actor, failsafe.guard():
        inp: dict[str, Any] = await Actor.get_input() or {}
        if not isinstance(inp, dict):
            inp = {}
        mode = (inp.get('mode') or '').strip().lower()
        if mode == 'creator_affiliate_intel' or (
            not mode and not inp.get('brands') and (inp.get('creators') or inp.get('datasetId'))
        ):
            await run_creator_affiliate_intel(
                inp,
                state_key_fn=state_key,
                deadline_epoch_fn=deadline_epoch,
                past_deadline_fn=past_deadline,
                low_memory_fn=low_memory,
            )
            return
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
        max_creators = safe_int(inp.get('maxCreatorsPerBrand'), 50, minimum=0)
        max_products = min(50, safe_int(inp.get('maxProductsPerCreator'), 5, minimum=0))
        details = bool(inp.get('includeProfileDetails', True))
        want_followers = bool(inp.get('includeLtkFollowers', False))
        only_new = bool(inp.get('onlyNew'))

        store = None
        skey = state_key(inp.get('monitorKey') or 'default')
        prev = None
        if only_new:
            try:
                store = await Actor.open_key_value_store(name=STATE_STORE)
                raw_prev = await store.get_value(skey)
                prev = raw_prev if isinstance(raw_prev, dict) else None
            except Exception as ex:
                Actor.log.warning(f'Could not open monitor state store: {failsafe.redact(ex)[:200]}')
        out = Output(dict(prev or {}), prev is not None, only_new)
        scraped = now_iso()
        summary: list[dict[str, Any]] = []
        sem = asyncio.Semaphore(5)
        deadline = deadline_epoch()
        stopped_reason: str | None = None

        async def guarded(coro_fn, *a):
            async with sem:
                if past_deadline(deadline):
                    return
                try:
                    await coro_fn(*a)
                except Exception as ex:  # keep the base row
                    Actor.log.debug(f'enrich failed: {failsafe.redact(ex)[:200]}')

        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15), headers={'User-Agent': UA},
                                     limits=httpx.Limits(max_connections=8), follow_redirects=True) as c:
            for b in brands:
                if out.limit_hit or stopped_reason:
                    break
                for plat in platforms:
                    if out.limit_hit:
                        break
                    if past_deadline(deadline):
                        stopped_reason = 'time budget reached'
                        break
                    if low_memory():
                        stopped_reason = 'memory safety limit reached'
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
                        if max_creators > 0:  # cap after the onlyNew filter so new creators below the top-N surface
                            probe = probe[:max_creators]
                        if details and probe and not past_deadline(deadline):
                            if plat == 'shopmy':
                                await asyncio.gather(*(guarded(SM.enrich, c, r) for r in probe))
                            else:
                                try:
                                    await LTK.enrich_batch(c, probe, log=Actor.log.warning)
                                except Exception as ex:
                                    Actor.log.warning(f'LTK profile details failed: {failsafe.redact(ex)[:200]}')
                        if plat == 'ltk' and want_followers and probe and not past_deadline(deadline):
                            await asyncio.gather(*(guarded(LTK.followers, c, r) for r in probe))
                        rows = []
                        for r in probe:
                            row = mod.to_row(r, b)
                            row.update({'brandKey': b['key'], 'isNew': r['_isNew'], 'scrapedAt': scraped,
                                        'sourceInput': b['input']})
                            rows.append(row)
                        info['creatorsOutput'] = await out.push(rows)
                    except Exception as ex:
                        err = failsafe.redact(f'{type(ex).__name__}: {ex}')[:300]
                        info = {'platform': plat, 'input': b['input'], 'error': err}
                        Actor.log.warning(f'{plat} {b["input"]}: {err}')
                    summary.append(info)

        monitor_partial: list[str] = []
        if out.push_failed:
            monitor_partial.append('dataset push failed')
        if out.limit_hit:
            monitor_partial.append('charge limit reached')
        if stopped_reason:
            monitor_partial.append(stopped_reason)
        if any(s.get('error') or s.get('partialError') for s in summary):
            monitor_partial.append('source error')
        state_committed = None
        if only_new and store is not None:
            if monitor_partial:
                state_committed = False
            else:
                merged = {**out.seen, **out.new_state}
                if len(merged) > 200_000:
                    merged = dict(sorted(merged.items(), key=lambda kv: kv[1] or '', reverse=True)[:200_000])
                try:
                    await store.set_value(skey, merged)
                    state_committed = True
                except Exception as ex:
                    state_committed = False
                    monitor_partial.append('monitor state could not be saved')
                    Actor.log.warning(f'Could not save monitor state: {failsafe.redact(ex)[:200]}')
        if state_committed is False:
            await Actor.push_data({'rowType': 'status', 'status': 'monitor_state_not_updated', 'charged': False,
                                   'note': (f'This monitoring run was incomplete ({", ".join(monitor_partial)}). '
                                            f'The previous monitor state for monitorKey "{skey}" was kept unchanged, '
                                            'so creators not delivered in this run are reported on the next complete run. '
                                            'Nothing was charged for this row.'),
                                   'scrapedAt': scraped})
        total = sum(out.pushed.values())
        await Actor.set_value('SUMMARY', {'totalCreators': total, 'productLinks': out.products,
                                          **{f'{k}Creators': v for k, v in out.pushed.items()},
                                          'stoppedReason': stopped_reason, 'inputs': summary})
        msg = (f'Saved {total} creator rows (ShopMy {out.pushed["shopmy"]}, LTK {out.pushed["ltk"]}) '
               f'with {out.products} product links.')
        if out.limit_hit:
            msg += ' Stopped early: maximum charge for this run reached.'
        elif stopped_reason:
            msg += f' Stopped early: {stopped_reason}.'
        if only_new and prev is None:
            msg += ' First monitor run: all creators saved as baseline; next runs output only new ones.'
        if total == 0 and not only_new:
            # Never finish with an empty dataset: one free explanatory row (no charge event).
            errors = [f'{s["platform"]} ({s["input"]}): {s["error"]}' for s in summary if s.get('error')]
            if errors:
                status = 'upstream_error'
                note = ('Platform error while fetching creators: ' + '; '.join(errors[:3]) +
                        '. Nothing was charged for this row. Retry in a few minutes.')
                msg += ' Platform error: see the status row.'
            elif out.limit_hit or stopped_reason:
                status = 'stopped_early'
                why = 'maximum charge limit reached' if out.limit_hit else stopped_reason
                note = f'Stopped early ({why}) before any creators could be saved. Nothing was charged for this row.'
                msg += ' See the status row.'
            else:
                status = 'no_creators_found'
                note = ('No ShopMy or LTK creators found for these brands. Use the brand name as shoppers '
                        'search it (e.g. "Rare Beauty"), or try another platform.')
                msg += ' No creators matched: see the status row.'
            await Actor.push_data({'rowType': 'status', 'status': status, 'charged': False, 'inputs': summary,
                                   'note': note, 'scrapedAt': scraped})
        Actor.log.info(msg)
        await Actor.set_status_message(msg[:900], is_terminal=True)
