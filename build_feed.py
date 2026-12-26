#!/usr/bin/env python3
"""Build the Mineshop.eu product feed for ChatGPT (OpenAI Business Hub, hosted-URL import).

Source: the shop's public Google Merchant feed, https://mineshop.eu/google-shopping-feed.xml
Prices: the shop's ex-VAT EUR prices, unchanged (owner decision, 2026-11-11).
Scope: in-stock / pre-order computer hardware, plus complete ASIC and home miners (hardware only,
owner decision, 2026-12-24; set INCLUDE_MINERS = False to take all of them out again). Hosting and
other mining services, GPU/FPGA rigs, frames, boards, PSUs, software and mining accessories are left out.

Usage: build_feed.py --out DIR [--source URL_OR_PATH] [--min-items N]
Writes DIR/mineshop-openai.jsonl and DIR/summary.json. Exits non-zero (keeping the last good
deployment) when the source is unreadable or yields fewer than --min-items products.
"""
import argparse, datetime, gzip, html, json, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal
from html.parser import HTMLParser

G = '{http://base.google.com/ns/1.0}'
SOURCE = 'https://mineshop.eu/google-shopping-feed.xml'
SELLER = 'Mineshop.eu'
SELLER_URL = 'https://mineshop.eu'
RETURN_POLICY = 'https://mineshop.eu/page/return-policy'
FEED_FILE = 'mineshop-openai.jsonl'
# Required by OpenAI on every product from 19 January 2027 (ISO 3166-1 alpha-2). Only countries the shop delivers to:
# Mineshop admin > Sales > Shipping > Storefront Countries. EU 27, then other markets.
TARGET_COUNTRIES = ['AT', 'BE', 'BG', 'HR', 'CY', 'CZ', 'DK', 'EE', 'FI', 'FR', 'DE', 'GR', 'HU', 'IE', 'IT', 'LV', 'LT', 'LU',
                    'MT', 'NL', 'PL', 'PT', 'RO', 'SK', 'SI', 'ES', 'SE',
                    'GB', 'CH', 'NO', 'US', 'CA', 'AU', 'NZ', 'AE']

MINING = re.compile(r"""\b(
    asic|miners?|mining|antminer|whatsminer|avalon|canaan|bitmain|microbt|bitaxe|nerd\w*axe|nerdminer|
    iceriver|goldshell|elphapex|volcminer|innosilicon|ibelink|jasminer|bitdeer|sealminer|fluminer|magicminer|
    netpeer|lucky\s?miner|bitchimney|heatbit|hammer|braiins|hiveos|simplemining|nicehash|
    hashrate|hash\s?board|hashboard|th/s|gh/s|mh/s|kh/s|h/s|
    bitcoin|btc|ltc|doge|kaspa|kas|alephium|alph|zcash|monero|xmr|ethereum|eth|crypto\w*|chia|
    rig|rigs|minebox|riser|risers|breakout|apw\d*|pdu|immersion|hydro|fpga|
    control\s?board|s19\w*|s21\w*|s23\w*|t21|l7|l9|ks\d|ka3|al\d|dg\d|e9|z15\w*|m\d\ds\w*
)\b""", re.I | re.X)

INCLUDE_MINERS = True
INCLUDE_OPTIONS = True  # every other size / delivery month a miner page sells (owner, 2026-12-26)
MINER = re.compile(r'''\b(antminer|whatsminer|sealminer|avalon|elphapex|bitaxe|nerd\w*axe|hammer\s?miner|nexus\s[ls]\d|magicminer|
    bitcube|fluminer|iceriver|goldshell|volcminer|innosilicon|ibelink|jasminer)\b''', re.I | re.X)
NOT_A_MINER = re.compile(r'''\b(pdu|(control|hash)\s?boards?|hashboards?|stand|cables?|cord|connector|fans?|radiator|power\ssupply|psu|adapt[eo]r|
    riser|rigs?|frame|case|heatsink|software|firmware|hosting|service|containers?|fpga)\b''', re.I | re.X)
HOME_MINER = re.compile(r'\b(home|bitaxe|nerd\w*axe|hammer\s?miner|nexus\s[ls]\d|magicminer|bitcube|avalon\s(nano|mini|q))\b', re.I)
MINER_BRANDS = {'bitaxe': 'BitAxe', 'fluminer': 'Fluminer', 'nexus': 'Nexus', 'bitcube': 'Bitcube'}  # titles whose brand is empty or wrong in the source
PROMISE = re.compile(r'profit|\broi\b|\bearning\b|high mining rewards', re.I)
CAVEAT = re.compile(r'depend|vary|affect|more to run|profitable\?|not guarantee', re.I)

KNOWN_BRANDS = ['NVIDIA', 'AMD', 'Intel', 'Corsair', 'Kingston', 'Samsung', 'ASUS', 'ASRock', 'MSI', 'GIGABYTE',
                'Palit', 'PNY', 'EVGA', 'Seasonic', 'be quiet!', 'Noctua', 'Transcend', 'Apacer', 'MikroTik', 'Delta',
                'ZOTAC', 'Sapphire', 'Crucial', 'Seagate', 'ARCTIC', 'Lian Li', 'Fractal Design', 'NZXT', 'Cooler Master',
                'Thermaltake', 'DeepCool', 'Phanteks', 'HP', 'Dell', 'Lenovo', 'Supermicro', 'Inno3D', 'XFX', 'PowerColor',
                'Biostar', 'TP-Link', 'Ubiquiti', 'APC', 'Eaton', 'CyberPower', 'Snowman', 'Mineshop']
AVAILABILITY = {'in_stock': 'in_stock', 'out_of_stock': 'out_of_stock', 'preorder': 'pre_order', 'backorder': 'backorder'}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []; self.skip = 0
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'): self.skip += 1
        if tag in ('br', 'p', 'li', 'div', 'h1', 'h2', 'h3', 'h4', 'tr'): self.parts.append('\n')
    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip: self.skip -= 1
    def handle_data(self, data):
        if not self.skip: self.parts.append(data)


def plain(s):
    p = _Text(); p.feed(html.unescape(s or '')); t = ''.join(p.parts)
    t = re.sub(r'[ \t\r\f\v]+', ' ', t); t = re.sub(r'\n\s*\n+', '\n', t)
    return t.strip()


def gtin_ok(v):
    if not v or not v.isdigit() or len(v) not in (8, 12, 13, 14): return False
    d = [int(c) for c in v]; body = d[:-1][::-1]
    total = sum(x * (3 if i % 2 == 0 else 1) for i, x in enumerate(body))
    return (10 - total % 10) % 10 == d[-1]


def brand_for(title, brand):
    if brand: return brand.strip()
    t = title.lower()
    for b in KNOWN_BRANDS:
        if t.startswith(b.lower() + ' ') or t.startswith('*used* ' + b.lower() + ' '):
            return b
    return ''


def miner_kind(title):
    """'home', 'industrial' or None (not a complete miner)."""
    if not MINER.search(title) or NOT_A_MINER.search(title): return None
    return 'home' if HOME_MINER.search(title) else 'industrial'


def without_promises(text):
    """Drop sentences that promise profit; keep the ones that explain it depends on price and difficulty."""
    lines = []
    for line in text.split('\n'):
        kept = [x for x in re.split(r'(?<=[.!?])\s+|\s+(?=[\u2600-\u27bf\U0001f300-\U0001faff])', line) if not PROMISE.search(x) or CAVEAT.search(x)]
        if kept: lines.append(' '.join(kept))
    return '\n'.join(lines).strip()


class _Options(HTMLParser):
    """The size x delivery choices of a product page: <input name="batch" data-hr data-label data-pex ...>."""
    def __init__(self):
        super().__init__(); self.rows = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'input' and a.get('name') == 'batch': self.rows.append(a)


SIZE = re.compile(r'\s*[-\u2013]?\s*\(?\b\d+(?:[.,]\d+)?\s?(?:[TGM]H/?s|ths|ksol/s|T)\b\)?', re.I)


def with_options(row, page):
    """The row plus one row per other size / delivery the page sells, as one variant group; [row] when there is no choice.

    The shop page has no link that opens a given choice, so every row links to the page and its description names the choice.
    """
    p = _Options(); p.feed(page)
    base = [o for o in p.rows if o.get('data-base') == '1']
    extra = [o for o in p.rows if o.get('data-base') == '0' and (o.get('value') or '').isdigit() and o.get('data-hr') and o.get('data-label')
             and re.fullmatch(r'\d+(\.\d{1,2})?', o.get('data-pex') or '') and Decimal(o['data-pex']) > 0]
    if len(base) != 1 or not base[0].get('data-hr') or not extra or f"{Decimal(base[0]['data-pex']):.2f} EUR" != row['price']:
        return [row]
    name = SIZE.sub('', row['title']).strip()
    used = lambda o: o.get('data-used') == '1'
    preorder = lambda o: o['data-label'].lower().startswith('pre-order')

    def title(o):
        when = re.sub(r'^pre-order\W+', '', o['data-label'], flags=re.I)
        return f"{name} {o['data-hr']}" + (' \u2013 used' if used(o) else '') + (f' \u2013 pre-order {when}' if preorder(o) else '')

    def variant(o, target):
        target.update(title=title(o)[:150], group_id=row['item_id'] + '-GROUP', listing_has_variations=True,
                      variant_dict={'Hashrate': o['data-hr'], 'Delivery': o['data-label'], 'Condition': 'Used' if used(o) else 'New'})
        return target

    rows, seen = [variant(base[0], dict(row))], {(base[0]['data-hr'], base[0]['data-label'], row['condition'])}
    for o in extra:
        condition = 'used' if used(o) else 'new'
        if (o['data-hr'], o['data-label'], condition) in seen: continue
        seen.add((o['data-hr'], o['data-label'], condition))
        facts = [f"{name}, {o['data-hr']} version" + (', used unit' if used(o) else '')]
        if o.get('data-pw'): facts.append(f"Power: {o['data-pw']}")
        if o.get('data-eff'): facts.append(f"Efficiency: {o['data-eff']}")
        facts.append(o['data-label'])
        facts.append(f"Choose {o['data-hr']}{' (used)' if used(o) else ''} and \"{o['data-label']}\" at the top of the product page")
        new = {k: v for k, v in row.items() if k not in ('gtin', 'mpn')}
        new.update(item_id=f"{row['item_id']}-OPT{o['value']}", description='. '.join(facts) + '.', condition=condition,
                   price=f"{Decimal(o['data-pex']):.2f} EUR", availability='pre_order' if preorder(o) else 'in_stock')
        rows.append(variant(o, new))
    return rows


def load(source):
    if re.match(r'https?://', source):
        req = urllib.request.Request(source, headers={'User-Agent': 'Mozilla/5.0 (compatible; MineshopChatGPTFeed/1.0; +https://mineshop.eu)'})
        return urllib.request.urlopen(req, timeout=120).read()
    with open(source, 'rb') as f:
        return f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', default=SOURCE)
    ap.add_argument('--out', required=True)
    ap.add_argument('--min-items', type=int, default=40)
    a = ap.parse_args()
    items = ET.fromstring(load(a.source)).findall('./channel/item')
    counts = {'source_items': len(items), 'home_miners': 0, 'industrial_miners': 0, 'miner_options': 0, 'option_pages_failed': 0, 'mining_excluded': 0, 'out_of_stock_excluded': 0,
              'no_brand_excluded': 0, 'no_price_excluded': 0, 'invalid_gtin_dropped': 0}
    rows = []
    for it in items:
        g = lambda t: (it.findtext(G + t) or '').strip()
        # AI-written texts sit in Google's structured_title / structured_description instead of title / description.
        s = lambda t: g(t) or (it.findtext(f'{G}structured_{t}/{G}content') or '').strip()
        title, link, cat = re.sub(r'\s+', ' ', s('title')), g('link'), g('google_product_category')
        desc = plain(s('description'))
        if not title or not link or not g('image_link'):
            continue
        kind = miner_kind(title) if INCLUDE_MINERS else None
        if not kind and MINING.search(' '.join([title, desc[:600], link, cat])):
            counts['mining_excluded'] += 1; continue
        avail = AVAILABILITY.get(g('availability'), 'unknown')
        if avail not in ('in_stock', 'pre_order', 'backorder'):
            counts['out_of_stock_excluded'] += 1; continue
        m = re.match(r'^\s*([0-9]+(?:\.[0-9]{1,2})?)\s+EUR\s*$', g('price'))
        if not m or Decimal(m.group(1)) <= 0:
            counts['no_price_excluded'] += 1; continue
        brand = (MINER_BRANDS.get(title.split()[0].lower()) if kind else None) or brand_for(title, g('brand'))
        if not brand:
            counts['no_brand_excluded'] += 1; continue
        row = {
            'item_id': g('id'), 'title': title[:150], 'description': (desc or title)[:5000], 'url': link,
            'brand': brand, 'seller_name': SELLER, 'seller_url': SELLER_URL, 'image_url': g('image_link'),
            'price': f"{Decimal(m.group(1)):.2f} EUR", 'availability': avail, 'condition': g('condition') or 'new',
            'is_eligible_search': True, 'accepts_returns': True, 'return_deadline_in_days': 14,
            'return_policy': RETURN_POLICY,
            'target_countries': TARGET_COUNTRIES,
        }
        if cat: row['product_category'] = cat
        if kind:
            counts[kind + '_miners'] += 1
            row['product_category'] = 'Electronics > Computers > Bitcoin and ASIC miners'
            row['description'] = (without_promises(desc) or title)[:5000]
            if kind == 'industrial':  # final sale, see the return policy
                row['accepts_returns'] = False; del row['return_deadline_in_days']
        extra = [e.text.strip() for e in it.findall(G + 'additional_image_link') if (e.text or '').strip()]
        if extra: row['additional_image_urls'] = extra[:10]
        gt = re.sub(r'\D', '', g('gtin'))
        if gt:
            if gtin_ok(gt): row['gtin'] = gt
            else: counts['invalid_gtin_dropped'] += 1
        if g('mpn'): row['mpn'] = g('mpn')
        if kind and INCLUDE_OPTIONS:
            try:
                group = with_options(row, load(link).decode('utf-8', 'replace'))
            except Exception as e:  # the main offer stays in the feed
                print(f'WARNING: options of {link} not read: {e}', file=sys.stderr)
                counts['option_pages_failed'] += 1; group = [row]
            counts['miner_options'] += len(group) - 1; rows.extend(group); time.sleep(0.3)
            continue
        rows.append(row)
    counts['products'] = len(rows)
    if len(rows) < a.min_items:
        print(f'ERROR: only {len(rows)} products (minimum {a.min_items}); keeping the previous feed', file=sys.stderr)
        print(json.dumps(counts), file=sys.stderr)
        sys.exit(2)
    os.makedirs(a.out, exist_ok=True)
    body = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows).encode('utf-8')
    with open(os.path.join(a.out, FEED_FILE), 'wb') as f:
        f.write(body)
    # ChatGPT's hosted-URL import takes .jsonl.gz (not plain .jsonl); mtime=0 keeps unchanged snapshots byte-identical.
    with open(os.path.join(a.out, FEED_FILE + '.gz'), 'wb') as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
            gz.write(body)
    counts['generated_at'] = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    with open(os.path.join(a.out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(counts, f, indent=1)
    print(json.dumps(counts))


if __name__ == '__main__':
    main()
