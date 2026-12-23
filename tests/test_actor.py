"""Unit and failure-path regression tests for Creator Commerce Competitor Finder."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from src import ltk, shopmy
from src.common import parse_brand, request_json, safe_int, to_list
from src.main import Output

ROOT = Path(__file__).resolve().parents[1]


def test_parse_brand_and_input_helpers():
    assert parse_brand('https://www.rhodeskin.com/collections/lip?utm=1')['query'] == 'rhodeskin'
    assert parse_brand('glossier.com?ref=1')['query'] == 'glossier'
    assert parse_brand('@glossier')['query'] == 'glossier'
    assert parse_brand('!!!')['key'] == ''
    assert parse_brand('ロート製薬')['key'] == 'ロート製薬'
    assert to_list(123) == []
    assert to_list('Glossier, Rhode\nSummer Fridays') == ['Glossier', 'Rhode', 'Summer Fridays']
    assert safe_int(-5, 50, minimum=0) == 0
    assert safe_int('', 50, minimum=0) == 50
    assert safe_int('12.7', 0, minimum=0) == 12


def test_request_json_retries_transient_and_fails_fast_on_403():
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text='busy')
        return httpx.Response(200, json={'ok': True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            data = await request_json(c, 'GET', 'https://example.test/api', label='test', retries=2)
            assert data == {'ok': True}
            assert calls == 2

    asyncio.run(run())

    calls403 = 0

    def handler403(req: httpx.Request) -> httpx.Response:
        nonlocal calls403
        calls403 += 1
        return httpx.Response(403, text='forbidden')

    async def run403():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler403)) as c:
            with pytest.raises(PermissionError):
                await request_json(c, 'GET', 'https://example.test/api', label='test', retries=3)
            assert calls403 == 1

    asyncio.run(run403())


def test_request_json_rejects_html():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='<html>blocked</html>')

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with pytest.raises(RuntimeError, match='non-JSON'):
                await request_json(c, 'GET', 'https://example.test/api', label='test', retries=1)

    asyncio.run(run())


def test_shopmy_collect_preserves_partial_pages():
    def handler(req: httpx.Request) -> httpx.Response:
        if 'Shop/products' in str(req.url):
            page = req.url.params.get('page')
            if page == '0':
                return httpx.Response(200, json={
                    'hasMore': True,
                    'results': [{
                        'id': 1, 'AllBrand_name': 'Glossier', 'title': 'Balm Dotcom',
                        'fallbackUrl': 'https://glossier.com/p/1',
                        'curators': [{'id': None, 'username': 'alice', 'name': 'Alice', 'monthlyClicks': '42.5'}]
                    }]
                })
            return httpx.Response(503, text='down')
        return httpx.Response(200, json={'brands': []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            found, info = await shopmy.collect(c, parse_brand('Glossier'), 10, 2, log=lambda *_: None)
            assert 'alice' in found
            assert found['alice']['creatorId'] == 'alice'
            assert found['alice']['brandMonthlyClicks'] == 42
            assert 'partialError' in info

    asyncio.run(run())


def test_ltk_enrich_batch_preserves_earlier_chunks():
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={
                'profiles': [{'id': 'p1', 'full_name': 'Creator One', 'instagram_name': 'c1', 'bio': 'hi@example.com'}],
                'ltks': [{'id': 'post1', 'date_published': '2026-12-20T00:00:00Z'}],
            })
        return httpx.Response(503, text='fail')

    rows = [
        {'creatorId': 'p1', 'handle': 'c1', 'postIds': ['post1']},
        {'creatorId': 'p2', 'handle': 'c2', 'postIds': [f'post{i}' for i in range(2, 25)]},
    ]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await ltk.enrich_batch(c, rows, log=lambda *_: None)
            assert rows[0]['creatorName'] == 'Creator One'
            assert rows[0]['lastSeenAt'] == '2026-12-20T00:00:00Z'
            assert rows[0]['bioEmails'] == ['hi@example.com']

    asyncio.run(run())


def test_output_push_zero_allowed_does_not_crash(monkeypatch):
    class FakeCM:
        def calculate_max_event_charge_count_within_limit(self, ev: str):
            return 0

    monkeypatch.setattr('src.main.Actor.get_charging_manager', lambda: FakeCM())
    push_mock = AsyncMock()
    charge_mock = AsyncMock()
    monkeypatch.setattr('src.main.Actor.push_data', push_mock)
    monkeypatch.setattr('src.main.Actor.charge', charge_mock)

    out = Output({}, False, False)
    row = {'platform': 'shopmy', 'brandKey': 'glossier', 'creatorId': '1', 'scrapedAt': '2026-12-23T00:00:00Z',
           'products': [{'title': 'x'}]}
    n = asyncio.run(out.push([row]))
    assert n == 0
    assert out.limit_hit is True
    push_mock.assert_not_called()
    charge_mock.assert_not_called()


def _run_actor(inp: dict, extra_script: str = '') -> tuple[int, list[dict]]:
    with tempfile.TemporaryDirectory() as d:
        kvs = Path(d) / 'key_value_stores' / 'default'
        kvs.mkdir(parents=True, exist_ok=True)
        (kvs / 'INPUT.json').write_text(json.dumps(inp))
        env = {k: v for k, v in os.environ.items() if not k.startswith('APIFY_TOKEN')}
        env.update({'CRAWLEE_STORAGE_DIR': d, 'APIFY_LOCAL_STORAGE_DIR': d})
        cmd = [sys.executable, '-c', extra_script] if extra_script else [sys.executable, '-m', 'src']
        p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        rows = []
        dsdir = Path(d) / 'datasets' / 'default'
        for f in sorted(dsdir.glob('0*.json')) if dsdir.exists() else []:
            rows.append(json.loads(f.read_text()))
        return p.returncode, rows


def test_invalid_input_ends_clean_with_status_row():
    code, rows = _run_actor({'brands': ['!!!', '   ']})
    assert code == 0
    assert len(rows) == 1
    assert rows[0]['status'] == 'invalid_input'
    assert rows[0]['charged'] is False


def test_upstream_error_writes_upstream_error_status_row():
    script = r"""
import asyncio, httpx
from src import main as M

orig_client = httpx.AsyncClient
class BlockedClient(orig_client):
    def __init__(self, *a, **kw):
        kw['transport'] = httpx.MockTransport(lambda req: httpx.Response(403, text='blocked'))
        super().__init__(*a, **kw)

M.httpx.AsyncClient = BlockedClient
asyncio.run(M.main())
"""
    code, rows = _run_actor({'brands': ['Glossier'], 'platforms': ['shopmy', 'ltk']}, extra_script=script)
    assert code == 0
    assert len(rows) == 1
    assert rows[0]['status'] == 'upstream_error'
    assert rows[0]['charged'] is False
    assert '403' in rows[0]['note']
