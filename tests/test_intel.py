"""Local fixture unit tests for creator_affiliate_intel mode: network rules, SSRF, identity merging, failures, charges."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import httpx

from src import intel, intel_sources, networks


class TestNetworkRules(unittest.TestCase):
    def test_all_affiliate_networks(self):
        cases = [
            ('https://rstyle.me/+abc123', 'ltk'),
            ('https://on.ltk.com/xyz?li=1', 'ltk'),
            ('https://go.shopmy.us/p-12345', 'shopmy'),
            ('https://shopmy.us/collections/123', 'shopmy'),
            ('https://amzn.to/3abcXYZ', 'amazon_associates'),
            ('https://www.amazon.com/dp/B08K2GCHH6?tag=creator-20', 'amazon_associates'),
            ('https://brand.sjv.io/c/12345/67890/1234', 'impact'),
            ('https://goto.target.com/c/123/456/789', 'impact'),
            ('https://example.com/item?irclickid=abc123', 'impact'),
            ('https://www.awin1.com/cread.php?awinmid=1&awinaffid=2&ued=https%3A%2F%2Fsephora.com%2Fp', 'awin'),
            ('https://www.anrdoezrs.net/click-123-456?url=https%3A%2F%2Fglossier.com', 'cj'),
            ('https://shrsl.com/4abc1', 'shareasale'),
            ('https://click.linksynergy.com/deeplink?id=abc&mid=123&murl=https%3A%2F%2Fnordstrom.com%2Fp', 'rakuten'),
            ('https://go.skimresources.com/?id=123&url=https%3A%2F%2Fulta.com%2Fp', 'skimlinks'),
            ('https://redirect.viglink.com/?u=https%3A%2F%2Frevolve.com', 'sovrn'),
            ('https://mavely.app.link/e/abc123', 'mavely'),
            ('https://lvnta.com/lv_abc123', 'levanta'),
            ('https://grsm.io/creator123', 'partnerstack'),
            ('https://howl.me/cj12345', 'howl'),
            ('https://glossier.com/products/you?rfsn=12345', 'direct_referral'),
            ('https://rhodeskin.com/shop?utm_medium=affiliate&utm_source=creator', 'direct_referral'),
        ]
        for url, expected in cases:
            res = networks.classify_url(url)
            self.assertTrue(res['isCommercial'], f'Expected commercial: {url}')
            self.assertEqual(res['network'], expected, f'Wrong network for {url}: {res}')
            self.assertEqual(res['ruleVersion'], networks.RULE_VERSION)

    def test_organic_links_not_misclassified(self):
        organic = [
            'https://www.amazon.com/dp/B08K2GCHH6',  # no tag=
            'https://www.instagram.com/glossier/?ref=nav',
            'https://glossier.com/products/boy-brow',
            'https://glossier.com/?ref=home',
            'https://en.wikipedia.org/wiki/Glossier?ref=1',
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
            'not-a-url',
            '',
        ]
        for url in organic:
            res = networks.classify_url(url)
            self.assertFalse(res['isCommercial'], f'Expected organic: {url} -> {res}')
            self.assertIsNone(res['network'])

    def test_embedded_destination_extraction(self):
        u = 'https://www.awin1.com/cread.php?awinmid=1&ued=https%3A%2F%2Fwww.sephora.com%2Fproduct%2Fglossier'
        res = networks.classify_url(u)
        self.assertEqual(res['network'], 'awin')
        self.assertEqual(res['destinationDomain'], 'sephora.com')

    def test_ssrf_blocks_private_ips(self):
        unsafe = [
            'http://127.0.0.1/admin',
            'http://169.254.169.254/latest/meta-data/',
            'http://10.0.0.1/internal',
            'http://192.168.1.1/',
            'http://[::1]/',
            'http://localhost:8080/',
            'file:///etc/passwd',
            'http://user:pass@example.com/',
        ]
        for u in unsafe:
            self.assertFalse(networks.is_safe_public_url(u), f'Should block {u}')

    def test_promo_codes_no_emails_or_phones(self):
        txt = 'Use code KELLY15 for 15% off! Contact me at test@example.com or 555-123-4567. Promo code: SAVE20'
        codes = networks.extract_promo_codes(txt)
        self.assertEqual(codes, ['KELLY15', 'SAVE20'])


class TestIdentityAndParsing(unittest.TestCase):
    def test_same_handle_different_platforms_never_auto_merged(self):
        groups, skipped = intel.parse_creators_input([
            'https://shopmy.us/alex',
            'https://www.shopltk.com/explore/alex',
        ])
        self.assertEqual(skipped, 0)
        merged = intel._merge_seed_groups(groups)
        self.assertEqual(len(merged), 2, 'Must NEVER merge same handle without explicit link!')

    def test_explicit_group_or_same_canonical_url_merges(self):
        groups, _ = intel.parse_creators_input([
            {'name': 'Alex', 'urls': ['https://shopmy.us/alex', 'https://www.shopltk.com/explore/alex']},
            'https://shopmy.us/alex/',
        ])
        merged = intel._merge_seed_groups(groups)
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]['profiles']), 2)

    def test_excluded_platforms_rejected_as_profile_sources(self):
        for u in [
            'https://www.amazon.com/shop/creator',
            'https://www.walmart.com/creator',
            'https://www.target.com/s?searchTerm=test',
            'https://www.tiktok.com/@creator',
            'https://www.instagram.com/creator/',
        ]:
            self.assertIsNone(intel_sources.parse_profile_url(u), f'Should exclude {u}')

    def test_unicode_and_malformed_inputs(self):
        groups, skipped = intel.parse_creators_input(['', '!!!', 123, {'urls': ['ftp://bad']}, 'https://shopmy.us/café'])
        self.assertEqual(skipped, 4)
        self.assertEqual(len(groups), 1)


class TestCollectorsWithMockTransport(unittest.TestCase):
    def test_youtube_skipped_without_key(self):
        async def run():
            async with httpx.AsyncClient() as c:
                p = intel_sources.parse_profile_url('https://www.youtube.com/@TheCarMom')
                res = await intel_sources.fetch_youtube_creator(c, p, 10, None)
                self.assertEqual(res['status'], 'skipped')
        asyncio.run(run())

    def test_biolink_403_stops_source(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(403, text='Just a moment... cf-browser-verification')

        async def run():
            blocked: set[str] = set()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                p = intel_sources.parse_profile_url('https://linktr.ee/somecreator')
                with patch('src.intel_sources.is_safe_public_url', return_value=True):
                    res1 = await intel_sources.fetch_biolink_page(c, p, 10, blocked)
                    self.assertEqual(res1['status'], 'blocked')
                    self.assertTrue(res1['blockedNow'])
                    self.assertIn('linktree', blocked)
                    res2 = await intel_sources.fetch_biolink_page(c, p, 10, blocked)
                    self.assertEqual(res2['status'], 'blocked')
                    self.assertFalse(res2['blockedNow'])
        asyncio.run(run())

    def test_changes_diff(self):
        ch1, changed1 = intel._compute_changes(None, ['Glossier'], ['shopmy'], ['https://a'])
        self.assertTrue(changed1)
        self.assertTrue(ch1['isFirstRun'])
        ch2, changed2 = intel._compute_changes({'brands': ['Glossier'], 'networks': ['shopmy'], 'links': ['https://a']},
                                               ['Glossier'], ['shopmy'], ['https://a'])
        self.assertFalse(changed2)
        ch3, changed3 = intel._compute_changes({'brands': ['Glossier'], 'networks': ['shopmy'], 'links': ['https://a']},
                                               ['Glossier', 'Rhode'], ['shopmy', 'ltk'], ['https://a', 'https://b'])
        self.assertTrue(changed3)
        self.assertEqual(ch3['addedBrands'], ['Rhode'])
        self.assertEqual(ch3['addedNetworks'], ['ltk'])


if __name__ == '__main__':
    unittest.main()
