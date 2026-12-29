# ShopMy & LTK Creator Finder: Affiliate Creators by Brand

*Creator Commerce Competitor Finder, built and maintained by The LatentLark team.*

Find out **which creators promote a brand** on **LTK (LIKEtoKNOW.it)** and **ShopMy**. Give it your competitors' brand names (or your own) and get one row per creator: handle, profile link, how many of the brand's products they link, ShopMy monthly clicks, the date of their latest LTK post with the brand, plus their bio and public Instagram, TikTok, YouTube and website links.

Use it to build an outreach list of creators who already sell your category, or to see who a competitor works with. Schedule it with **Only new creators** to find out when a rival signs a new affiliate.

*No login and no cookies: it uses only public data.*

![Creator Commerce Competitor Finder results: one row per creator with platform, handle, LTK followers, brand products linked, ShopMy monthly clicks, last brand post and social links](https://api.apify.com/v2/key-value-stores/Tv899H9p8Kim9T8M2/records/creator-commerce-results-table.png?signature=EkhwSlEc4ULW24nstO1F)

*Real output from a test run for `Glossier` (ShopMy and LTK). Built and maintained by The LatentLark team.* Want it in a spreadsheet? Send every run to Google Sheets with [Google Sheets Export & Import (No OAuth)](https://apify.com/latentlark/sheets-export).

## First run: one click, about 6 seconds
The input form is already filled with this example. Leave it as it is and click **Start**:

```json
{
  "brands": ["Glossier"],
  "platforms": ["shopmy", "ltk"],
  "maxCreatorsPerBrand": 3,
  "maxProductsPerCreator": 1,
  "includeProfileDetails": true
}
```

This is the same input as the Store example and the form prefill. It returns the top 3 ShopMy creators and the top 3 LTK creators for `Glossier`, with 1 brand product link each, for about $0.05 on the Free plan ($0.01 start + 6 creators + 6 product links).

**Sample output** (one row per creator, from the prefilled test run on 29 Dec 2026; creators and numbers change as people post):

| Platform | Creator | Handle | Brand products linked | ShopMy monthly clicks | Latest LTK brand post | Example brand product linked | Public socials |
|---|---|---|---|---|---|---|---|
| ShopMy | Kelly Stumpe | [kstumpe](https://shopmy.us/kstumpe) | 1 | 767 | n/a | Glossier You Eau de Parfum | Instagram, TikTok, YouTube |
| ShopMy | derek deng | [derekdeng](https://shopmy.us/derekdeng) | 3 | 678 | n/a | Glossier You Eau de Parfum | Instagram, Substack, TikTok |
| ShopMy | Dawna Lee | [dawnascorner](https://shopmy.us/dawnascorner) | 1 | 616 | n/a | Glossier You Eau de Parfum | Instagram, YouTube, Pinterest, Facebook, TikTok, website |
| LTK | Christina Chapman | [Everyday_Tina](https://www.shopltk.com/explore/Everyday_Tina) | 13 | n/a | 2026-12-26 | Glossier Crème de You Dry-Touch Body Butter | Instagram |
| LTK | Whitney Rife | [whitneynrife](https://www.shopltk.com/explore/whitneynrife) | 11 | n/a | 2026-12-18 | Glossier You | Instagram |
| LTK | Karina Reske | [karinastylediaries](https://www.shopltk.com/explore/karinastylediaries) | 9 | n/a | 2026-12-02 | Glossier Lip Line Enhancing Lip Liner Pencil | Instagram, website |

ShopMy does not show followers or post dates publicly, and LTK does not show clicks, so those cells are empty (`null` in the dataset). Download the full rows as JSON, CSV or Excel from the **Output** tab.

## Quick start (first run in about 10 seconds)
1. Click **Try for free** (or **Start** in Console). The form is prefilled with `Glossier`, both platforms, 3 creators per platform and 1 product link each.
2. Click **Start**. You get 6 Glossier creators (3 from ShopMy, 3 from LTK) and 6 product links in the **Output** tab for about $0.05 ($0.01 start + 6 creators + 6 product links).
3. Replace `Glossier` with your competitors (one per line), for example `Rhode Skin`, `Summer Fridays` or `tower28beauty.com`. Raise **Max creators** when you want more.
4. For alerts, turn on **Only new creators since last run**, set a **Monitor key** like `skincare-competitors`, **Save as task** and add a weekly **Schedule**.

**How the first run looks** (fill the form, click Start, get results):

![Walkthrough: the prefilled form with Glossier, click Start, then the creators table in the Output tab](https://api.apify.com/v2/key-value-stores/Tv899H9p8Kim9T8M2/records/creator-commerce-walkthrough.gif?signature=16o7aBFezhpp2Z6tcuCuM)

## What you can do with it
- **Influencer outreach list:** creators who already link a competitor's products convert well for you too. Every row has the profile link, the bio and the public social links.
- **Competitor affiliate tracking:** see who a rival brand pays or seeds, and how much traffic they drive (ShopMy clicks, LTK product count and latest post).
- **New-affiliate alerts:** a weekly run with `onlyNew` shows only creators who started promoting the brand since the last run.
- **Pair it with ads:** run [Google Ads Transparency & LinkedIn Ad Library Scraper](https://apify.com/latentlark/competitor-ads-monitor) on the same competitors to see their paid ads (Google, LinkedIn) next to their creator and affiliate program. That gives you the paid side and the creator side of their marketing in one place.
- **Agency pitching:** show a brand the creators who drive sales for its competitors.

## Input
| Field | What it does |
|---|---|
| `brands` | Brand names (`Rhode Skin`, `Glossier`) or brand domains (`glossier.com`), one per line |
| `platforms` | `shopmy`, `ltk` or both (default both) |
| `maxCreatorsPerBrand` | Top creators per brand and platform (ShopMy by clicks on the brand, LTK by number of brand products linked). Keeps cost predictable. 0 = no limit |
| `maxProductsPerCreator` | Brand product links listed in each row (title, link, price, image). 0 = counts only (no product-link charges) |
| `includeProfileDetails` | Name, bio, social links, emails written in the public bio and the LTK latest-post date (on by default) |
| `includeLtkFollowers` | LTK follower count from the public profile page (off by default; slower, no extra charge) |
| `onlyNew` + `monitorKey` | Output only creators not seen in earlier runs with the same key |

```json
{
  "brands": ["Glossier", "Rhode Skin"],
  "platforms": ["shopmy", "ltk"],
  "maxCreatorsPerBrand": 25,
  "maxProductsPerCreator": 3,
  "includeProfileDetails": true
}
```

## Output
One item per creator, brand and platform. Example (LTK, shortened):

```json
{
  "platform": "ltk",
  "brand": "Rhode Skin",
  "brandMatched": "rhode skin",
  "handle": "interiordesignerella",
  "creatorName": "Jennifer Adams",
  "profileUrl": "https://www.shopltk.com/explore/interiordesignerella",
  "followers": 1967987,
  "brandProductsCount": 25,
  "brandMonthlyClicks": null,
  "lastSeenAt": "2026-10-18T05:30:52+00:00",
  "products": [
    {"title": "the glam on + off set", "url": "https://on.ltk.com/...", "price": 58, "currency": "USD",
     "retailer": "rhode skin", "postUrl": "https://www.shopltk.com/explore/interiordesignerella/posts/..."}
  ],
  "socials": {"instagram": "https://www.instagram.com/..."},
  "bioEmails": [],
  "isNew": true,
  "scrapedAt": "2026-10-25T12:37:37Z"
}
```

ShopMy rows have `brandMonthlyClicks` (the creator's monthly clicks on the brand's products) and `joinedPlatformAt`. `followers` and `lastSeenAt` are `null` on ShopMy because it doesn't show them publicly. The `SUMMARY` record in the key-value store lists counts per brand and platform, any platform errors, and for ShopMy the brand names that match your query (useful when names collide).

## Pricing (pay per event)
| Event | Free plan | Bronze | Silver | Gold+ |
|---|---|---|---|---|
| Actor start (at the default 256 MB memory) | $0.01 | $0.01 | $0.01 | $0.01 |
| Creator (one dataset row) | $0.005 ($5 per 1,000) | $0.0045 | $0.004 | $0.0035 |
| Product link inside a row | $0.002 ($2 per 1,000) | $0.0018 | $0.0016 | $0.0014 |

Paid Apify plans pay 10% (Bronze), 20% (Silver) or 30% (Gold and up) less per creator and product link.

Example (free plan): 50 creators with 3 product links each cost $0.01 + $0.25 + $0.30 = $0.56. Set **Max product links per creator** to 0 to pay for creators only. Status rows (`rowType: "status"`) are never charged. The run stops cleanly when it reaches your maximum charge.

## Limitations
- **Platforms:** LTK and ShopMy only. Amazon Influencer storefronts are not supported: Amazon has no public way to list the influencers of a brand.
- **ShopMy** shows the top promoters of each product, so the list favors the most active creators of a brand, not every creator who ever linked it.
- **LTK** search returns at most 400 products per query. Very big brands show their most relevant creators, not all of them.
- **Brand names that collide:** `Rhode` matches both the fashion label *Rhode* and *Rhode Skin*. Use the exact brand name (`Rhode Skin`); `brandMatched` shows which label each row matched.
- Followers come from LTK only (opt-in). Emails appear only when a creator wrote one in their public bio.

## FAQ
**I got 0 results (or a status row).** When no creators are saved, the run writes one free `rowType: "status"` row (`charged: false`) instead of an empty dataset. Check `status`:
- `no_creators_found`: check the brand spelling the way shoppers see it on the platform (e.g. `Rhode Skin`, not `rhode beauty`), and look at `SUMMARY` -> `platformBrandsForQuery` for the names ShopMy knows. Some small brands are on only one platform.
- `upstream_error`: ShopMy or LTK temporarily rate-limited or blocked requests; retry in a few minutes.
- `invalid_input`: add at least one brand name or domain in **Brands**.

**Only new creators returned nothing.** On scheduled runs that is normal: nobody new started promoting the brand since the last run with that Monitor key.

**Can I get emails?** Only the ones creators put in their public bio, plus links to their public profiles. The Actor does not guess or enrich emails.

## Data and privacy
This Actor collects only data that creators chose to publish on public LTK and ShopMy profiles. It doesn't log in or collect private data. Creator profiles are personal data under GDPR and similar laws. Use the results for legitimate business purposes such as partnership outreach. Keep your outreach relevant and let people opt out, and don't store more than you need.

## Other LatentLark Actors
- [Google Ads Transparency & LinkedIn Ad Library Scraper](https://apify.com/latentlark/competitor-ads-monitor): track competitor ads from Google Ads Transparency Center and LinkedIn Ad Library, with new-ad alerts.
- [Google Sheets Export & Import (No OAuth)](https://apify.com/latentlark/sheets-export): send any Actor's results to a Google Sheet on a schedule.
- [Career Page Jobs API](https://apify.com/latentlark/ats-career-jobs): jobs from Workday, Greenhouse, Lever, Ashby and more in one schema.
- [Telegram Channel Monitor](https://apify.com/latentlark/telegram-channel-monitor): scrape and monitor public Telegram channels with no login and only-new mode.
- [Google Maps No-Website Leads (Audit & Pitch)](https://apify.com/latentlark/local-lead-audit): audit local business websites and get a one-line cold-email pitch.
- [Facebook Reels Scraper + Transcripts](https://apify.com/latentlark/facebook-reels-scraper): public Facebook Reels with plays, reactions, shares and a spoken-word transcript (captions or Whisper), no login.
