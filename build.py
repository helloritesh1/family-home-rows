#!/usr/bin/env python3
"""Builds a static Stremio catalog add-on: popular titles in India, checked for Hindi audio and nudity.

Popularity and dub languages: JustWatch India. Sex & Nudity votes: IMDb's parents guide through api.tiffara.com
(the service Stremio Origin uses for the same thing). Names and posters: Cinemeta. It lists titles only, no videos.
Run daily by .github/workflows/daily.yml. It remembers every list page in lists.json and re-reads only the first ones and a slice of the rest,
so a run is small, and rows still rebuild when JustWatch refuses. A row that comes out too short keeps its last version.
"""
import concurrent.futures as cf, datetime as dt, io, json, os, random, socket, sys, threading, time, urllib.request, urllib.error, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
OUT, CACHE = os.path.join(HERE, 'docs'), os.path.join(HERE, 'cache.json')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
PAGE, MIN_ROW = 100, 5      # a row has as many pages as it needs; Stremio asks for the next while scrolling
MAX_AGE = 1800      # seconds; without it Stremio Origin shows a kept list for up to 12 hours
SITE = 'https://helloritesh1.github.io/family-home-rows'
GQL = '''query P($f:TitleFilter,$n:Int!,$a:String){popularTitles(country:IN,filter:$f,first:$n,after:$a,sortBy:POPULAR){
pageInfo{endCursor hasNextPage} edges{node{objectType content(country:IN,language:"en"){title originalTitle originalReleaseYear
ageCertification productionCountries externalIds{imdbId} genres{shortName} scoring{imdbScore imdbVotes}}
offers(country:IN,platform:WEB){monetizationType audioLanguages package{clearName}}}}}}'''
GENRES = {'action', 'thriller', 'comedy', 'romance', 'drama'}   # no title twice: skip those already in another of these
ADULT = {'A', 'R', 'NC-17', '18', '18+', 'TV-MA', 'S', 'X', 'R18+'}

_all = socket.getaddrinfo      # IPv4 first: on a network with broken IPv6 every request would wait for a timeout
socket.getaddrinfo = lambda *a, **k: sorted(_all(*a, **k), key=lambda x: x[0] != socket.AF_INET)


def get(url, body=None, tries=5):
    head = {'User-Agent': 'Mozilla/5.0 (home-rows)', 'Content-Type': 'application/json'}
    for n in range(tries):
        try:
            data = json.dumps(body).encode() if body else None
            with urllib.request.urlopen(urllib.request.Request(url, data, head), timeout=25) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            if n == tries - 1:
                raise
            wait = 20 if e.code == 429 else 2      # asked too fast: wait properly
        except (OSError, ValueError):
            if n == tries - 1:
                raise
            wait = 2
        time.sleep(wait * (n + 1))


def south_script(name):
    """Tamil, Telugu, Kannada or Malayalam letters in the original title."""
    return any('\u0b80' <= ch <= '\u0d7f' for ch in name)


def south(t, info=None):
    return t['script'] or (info or {}).get('lang') in ('tam', 'tel', 'kan', 'mal')


CUT = []
LISTS = os.path.join(HERE, 'lists.json')
CHECK_FOR = int(os.environ.get('CHECK_FOR', 1200))   # seconds a run may spend checking titles; the next run goes on
SLICE = 25      # older pages re-read per run; with the first pages that is about 40 requests, not 160
PAGES = json.load(open(LISTS)) if os.path.exists(LISTS) else {}     # every page read so far, kept between runs
NOW = time.time()
DUE = set(sorted((k for k, p in PAGES.items() if p['at'] < NOW - 20 * 3600), key=lambda k: PAGES[k]['at'])[:SLICE])


def page(where, after):
    """One page of a list. Read again when it is near the top, or due; when JustWatch refuses, the saved one serves."""
    key = json.dumps([where, after], sort_keys=True)
    old = PAGES.get(key)
    live = not after or after in ('MTAw', 'MjAw') and list(where) == ['objectTypes']      # top 300 of the plain popular lists
    if old and (old['at'] > NOW - 3 * 3600 or CUT or not live and key not in DUE):
        return old
    if CUT:
        raise RuntimeError('not read yet, and JustWatch is refusing')
    time.sleep(1.5)     # it answers 429 when asked faster than this for long
    try:
        d = get('https://apis.justwatch.com/graphql', {'query': GQL, 'variables': {'f': where, 'n': 100, 'a': after}})
        if not d.get('data'):
            raise RuntimeError(str(d)[:300])
    except Exception as e:
        CUT.append(f'{key}: {e}')       # stop asking for this run
        if old:
            return old
        raise
    p = d['data']['popularTitles']
    PAGES[key] = {'at': round(time.time()), 'next': p['pageInfo']['endCursor'] if p['pageInfo']['hasNextPage'] else None,
                  'titles': [t for t in map(title, p['edges']) if t]}
    with open(LISTS, 'w') as f:
        json.dump(PAGES, f, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return PAGES[key]


def service(name):
    """'Amazon Prime Video with Ads' and 'Sonyliv Amazon Channel' are the same places as the plain names."""
    for end in (' Free with Ads', ' with Ads', ' Amazon Channel', ' Apple TV Channel'):
        name = name.removesuffix(end)
    return {'Sonyliv': 'Sony Liv', 'Amazon Prime Video': 'Prime Video', 'Amazon MX Player': 'MX Player'}.get(name, name)


def title(e):
    """What we need of a JustWatch entry; None when it can not be in any row."""
    c = e['node']['content']
    on = sorted({service(o['package']['clearName']) for o in e['node']['offers'] if 'hi' in (o['audioLanguages'] or [])})
    t = {'id': (c['externalIds'] or {}).get('imdbId'), 'kind': 'movie' if e['node']['objectType'] == 'MOVIE' else 'series',
         'title': c['title'], 'script': south_script(c['originalTitle'] or ''), 'year': c['originalReleaseYear'], 'cert': c['ageCertification'] or '',
         'from': c['productionCountries'] or [], 'genres': [g['shortName'] for g in c['genres']],
         'score': (c['scoring'] or {}).get('imdbScore') or 0, 'votes': (c['scoring'] or {}).get('imdbVotes') or 0,
         'on': on, 'hindi': bool(on)}
    # A floor on IMDb votes drops unreleased films and obscure ones nobody has rated for nudity either.
    floor = 500 if t['kind'] == 'movie' else 30 if made_in(t, 'KR', 'CN', 'TW', 'HK', 'JP') else 200
    # No Hindi dub listed: only an Indian title can still be in Hindi, which its spoken language settles later.
    if (t['id'] or '').startswith('tt') and any(o['monetizationType'] != 'CINEMA' for o in e['node']['offers']) \
            and (t['hindi'] or 'IN' in t['from'] and not t['script']) and t['votes'] >= floor and (t['year'] or 9999) <= TODAY.year:
        return t


def popular(want, pages, **where):
    """Titles in JustWatch's popularity order that pass want()."""
    out, after = {}, None
    for _ in range(pages):
        try:
            p = page(where, after)
        except Exception:
            if out:
                break
            raise
        for t in p['titles']:
            if want(t):
                out.setdefault(t['id'], t)
        after = p['next']
        if not after:
            break
    return list(out.values())


_turn, _last = threading.Lock(), [0.0]


def imdb(path):
    """api.tiffara.com, at most about 3.5 requests a second: it refuses more."""
    with _turn:
        time.sleep(max(0, _last[0] + 0.28 - time.time()))
        _last[0] = time.time()
    return get('https://api.tiffara.com/titles/' + path)


def nudity(tt):
    """[none, mild, moderate, severe] votes for sex and nudity; [] when nobody voted."""
    for c in imdb(f'{tt}/parentsGuide').get('parentsGuide', []):
        if c['category'] == 'SEXUAL_CONTENT':
            v = {b['severityLevel']: b.get('voteCount', 0) for b in c.get('severityBreakdowns', [])}
            return [v.get(k, 0) for k in ('none', 'mild', 'moderate', 'severe')]
    return []


def clean(cert, votes, censored=False):
    """May this title be on Home? When in doubt, no: it can still be found with Search."""
    total = sum(votes)          # censored: mainland Chinese TV, where the regulator allows no nudity
    adult = cert.upper() in ADULT
    if total < 5:                       # too few votes to say: trust only a rating below 18
        return bool(cert) and not adult and sum(votes[2:]) == 0 or censored and not adult and sum(votes[2:]) == 0
    strong = sum(votes[2:]) / total
    if adult:                           # 18+ for violence, say: only when plenty of people agree there is no nudity
        return total >= 20 and strong < 0.15
    return strong < 0.30


def language(t):
    """First spoken language of an Indian title whose original title is written in Latin letters (RRR, K.G.F)."""
    if 'IN' not in t['from'] or t['script']:
        return ''
    langs = imdb(t['id']).get('spokenLanguages') or []
    return langs[0]['code'] if langs else ''


def meta(t):
    m = get(f"https://v3-cinemeta.strem.io/meta/{t['kind']}/{t['id']}.json").get('meta') or {}
    return {k: m[k] for k in ('name', 'poster', 'background', 'logo', 'description', 'releaseInfo', 'imdbRating', 'genres', 'country') if m.get(k)}


def country_ok(t, info, rid):
    """JustWatch's first country is sometimes wrong; IMDb's must agree in the rows named after one."""
    need = {'k-hindi': ('South Korea',), 'c-hindi': ('China', 'Taiwan', 'Hong Kong'), 'anime-hindi': ('Japan',)}.get(rid)
    first = (info['meta'].get('country') or '').split(',')[0].strip()
    return not need or not first or first in need


def language_ok(t, info, rid):
    """Every row needs Hindi: a dub named by a service, or a title made in Hindi. South Indian titles have their own rows."""
    if not t['hindi'] and info.get('lang') != 'hin':
        return False
    if south(t, info):
        return rid not in ('hindi-movies', 'hindi-series')
    return rid not in ('south-movies', 'south-series')


def censored(t): return t['kind'] == 'series' and t['from'][:1] == ['CN'] and not t['cert']


def live(t): return not {'ani', 'doc', 'rly'} & set(t['genres'])
def made_in(t, *c): return t['from'][:1] and t['from'][0] in c


def rows():
    yes = lambda t: True
    genre = lambda g: (lambda t: g in t['genres'] and live(t) and t['votes'] >= 5000 and t['score'] >= 6.3)
    S, M = ['SHOW'], ['MOVIE']
    good = lambda t: t['score'] >= 7.2 and t['votes'] >= 5000 and live(t)
    return [
        ('today-movies', 'movie', 'Popular in India today', lambda: popular(yes, 15, objectTypes=M)),
        ('today-series', 'series', 'Popular in India today', lambda: popular(live, 15, objectTypes=S)),
        ('picks-movies', 'movie', "Today's picks", lambda: shuffled(popular(good, 15, objectTypes=M))),
        ('picks-series', 'series', "Today's picks", lambda: shuffled(popular(good, 15, objectTypes=S))),
        ('south-movies', 'movie', 'South Indian in Hindi', lambda: popular(lambda t: t['hindi'] and made_in(t, 'IN'), 18, objectTypes=M, productionCountries=['IN'])),
        ('south-series', 'series', 'South Indian in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'IN') and (t['script'] or t['title'].isascii()), 18, objectTypes=S, productionCountries=['IN'])),
        ('k-hindi', 'series', 'K-Drama in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'KR'), 12, objectTypes=S, productionCountries=['KR'])),
        ('c-hindi', 'series', 'C-Drama in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'CN', 'TW', 'HK'), 8, objectTypes=S, productionCountries=['CN', 'TW', 'HK'])),
        ('anime-hindi', 'series', 'Anime in Hindi', lambda: popular(lambda t: t['hindi'] and 'ani' in t['genres'] and made_in(t, 'JP'), 10, objectTypes=S, productionCountries=['JP'])),
        ('hindi-series', 'series', 'Hindi series', lambda: popular(lambda t: live(t) and made_in(t, 'IN'), 18, objectTypes=S, productionCountries=['IN'])),
        ('hindi-movies', 'movie', 'Hindi movies', lambda: popular(lambda t: made_in(t, 'IN'), 18, objectTypes=M, productionCountries=['IN'])),
        ('world-hindi', 'movie', 'Hollywood in Hindi', lambda: popular(lambda t: t['hindi'] and made_in(t, 'US', 'GB'), 15, objectTypes=M, productionCountries=['US', 'GB'])),
        ('world-hindi-series', 'series', 'Hollywood in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'US', 'GB'), 12, objectTypes=S, productionCountries=['US', 'GB'])),
        ('action', 'movie', 'Action movies', lambda: popular(genre('act'), 8, objectTypes=M, genres=['act'])),
        ('thriller', 'movie', 'Thriller movies', lambda: popular(genre('trl'), 8, objectTypes=M, genres=['trl'])),
        ('comedy', 'movie', 'Comedy movies', lambda: popular(genre('cmy'), 8, objectTypes=M, genres=['cmy'])),
        ('romance', 'movie', 'Romance movies', lambda: popular(genre('rma'), 8, objectTypes=M, genres=['rma'])),
        ('drama', 'movie', 'Drama movies', lambda: popular(genre('drm'), 8, objectTypes=M, genres=['drm'])),
    ]


def shuffled(ts):
    """A different selection every day, the same one all day."""
    random.Random(TODAY.isoformat()).shuffle(ts)
    return ts


# Which service the tag names when several have the dub: subscriptions first, then the shops that rent or sell.
FIRST = ('JioHotstar', 'Prime Video', 'Zee5', 'Sony Liv', 'MX Player', 'Crunchyroll', 'Lionsgate Play')
SHOPS = ('Amazon Video', 'Apple TV Store', 'VI movies and tv')


def by_use(on):
    return sorted(on, key=lambda s: (s in SHOPS, FIRST.index(s) if s in FIRST else len(FIRST), s))


def label(t, info):
    """What the tag says. A dub belongs to the service that lists it: other copies of the title may not have it."""
    return 'Made in Hindi' if info.get('lang') == 'hin' else 'Hindi on ' + by_use(t['on'])[0].strip()


def tagged(m, text, info):
    """The poster with its tag drawn on it, made again when the tag changes. Without Pillow: the plain poster."""
    file = os.path.join(OUT, 'poster', m['id'] + '.jpg')
    if os.environ.get('PLAIN_POSTERS'):       # test runs off the main branch
        return m['poster']
    if not os.path.exists(file) or info.get('tag') != text:
        try:
            from PIL import Image, ImageDraw, ImageFont
            with urllib.request.urlopen(urllib.request.Request(m['poster'], headers={'User-Agent': 'Mozilla/5.0 (home-rows)'}), timeout=25) as r:
                im = Image.open(io.BytesIO(r.read())).convert('RGB')
            im = im.resize((300, round(im.height * 300 / im.width)))
            pen, size = ImageDraw.Draw(im, 'RGBA'), 26
            while pen.textlength(text, font=ImageFont.load_default(size)) > 252 and size > 16:
                size -= 1
            font = ImageFont.load_default(size)
            wide = pen.textlength(text, font=font)
            pen.rounded_rectangle((10, 10, 34 + wide, 50), 12, fill=(12, 12, 20, 225), outline=(255, 255, 255, 90))
            pen.text((22, 30), text, font=font, fill='white', anchor='lm')
            os.makedirs(os.path.dirname(file), exist_ok=True)
            im.save(file, quality=78, optimize=True)
            info['tag'] = text
        except Exception:
            return m['poster']
    return f"{SITE}/poster/{m['id']}.jpg?{zlib.crc32(text.encode()):x}"      # a new address when the tag changes: apps keep old pictures


def write_row(kind, rid, metas):
    """The first page at <row>.json, the next ones at <row>/skip=N.json, ending with an empty one.
    Static files can only answer the N they were made for: Stremio goes on from 100, Stremio Origin from 16 (what a Home row starts with)."""
    write(f'catalog/{kind}/{rid}.json', {'metas': metas[:PAGE], 'cacheMaxAge': MAX_AGE})
    made = set()
    for n in (16, PAGE):
        while True:
            made.add(f'skip={n}.json')
            write(f'catalog/{kind}/{rid}/skip={n}.json', {'metas': metas[n:n + PAGE], 'cacheMaxAge': MAX_AGE})
            if n >= len(metas):
                break
            n += PAGE
    folder = os.path.join(OUT, f'catalog/{kind}/{rid}')
    for old in os.listdir(folder):
        if old.startswith('skip=') and old not in made:
            os.remove(os.path.join(folder, old))


def write(path, data):
    path = os.path.join(OUT, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))


def save(cache):
    with open(CACHE, 'w') as f:
        json.dump(cache, f, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def main():
    T0 = time.time()
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    spec, report, failed = rows(), [], []
    with cf.ThreadPoolExecutor(1) as pool:
        jobs = {r[0]: pool.submit(r[3]) for r in spec}
    found = {}
    for rid, *_ in spec:
        try:
            found[rid] = jobs[rid].result()
        except Exception as e:
            failed.append(f'{rid}: {e}')
            found[rid] = []
    print('lists ready:', len(PAGES), 'pages,', sum(p['at'] >= NOW for p in PAGES.values()), 'read now,', round(time.time() - T0), 's', flush=True)
    latest = {}      # a title can sit in several saved pages: what the newest one says about Hindi counts in every row
    for p in sorted(PAGES.values(), key=lambda p: p['at']):
        latest.update((t['id'], t) for t in p['titles'])
    found = {rid: [latest[t['id']] for t in ts] for rid, ts in found.items()}
    deep = max(map(len, found.values()), default=0)     # the top of every row first
    titles = {ts[n]['id']: ts[n] for n in range(deep) for ts in found.values() if n < len(ts)}

    def look(tt):
        old = cache.get(tt)
        if old and old.get('v') == 3 and (TODAY - dt.date.fromisoformat(old['day'])).days < 20 + int(tt[-1]):   # spread the re-checks out
            return tt, old
        if time.time() - T0 > CHECK_FOR:
            return tt, old
        try:
            votes = old['nudity'] if old and old.get('v') == 2 else nudity(tt)
            keep = old['meta'] if old and old.get('v') == 2 else None
            return tt, {'day': TODAY.isoformat(), 'nudity': votes, 'lang': language(titles[tt]), 'meta': (keep or meta(titles[tt])) if clean(titles[tt]['cert'], votes, censored(titles[tt])) else {}, 'v': 3}
        except Exception as e:
            return tt, old      # None: not checked, so not shown
    with cf.ThreadPoolExecutor(8) as pool:
        for n, (tt, info) in enumerate(pool.map(look, titles)):
            if info:
                cache[tt] = {'tag': cache[tt]['tag'], **info} if cache.get(tt, {}).get('tag') else info
            if n % 200 == 199:
                save(cache)

    print('titles checked', round(time.time() - T0), 's', flush=True)
    names, seen = {}, set()
    for rid, kind, name, _ in spec:
        metas, blocked, tags = [], [], {}
        for t in found[rid]:
            info = cache.get(t['id'])
            if not info or rid in GENRES and t['id'] in seen or not country_ok(t, info, rid) or not language_ok(t, info, rid):
                continue
            if not clean(t['cert'], info['nudity'], censored(t)):
                blocked.append(t['title'])
            elif info['meta'].get('name') and info['meta'].get('poster'):
                where = 'Made in Hindi' if info.get('lang') == 'hin' else 'Hindi audio on ' + ', '.join(s.strip() for s in by_use(t['on'])[:3]) + ' (other copies may not have it)'
                tags[t['id']] = label(t, info)
                metas.append({'id': t['id'], 'type': kind, **{k: v for k, v in info['meta'].items() if k != 'country'},
                              'description': where + '. ' + info['meta'].get('description', '')})
        if rid in GENRES:
            seen.update(m['id'] for m in metas)
        with cf.ThreadPoolExecutor(12) as pool:
            for m, p in zip(metas, pool.map(lambda m: tagged(m, tags[m['id']], cache[m['id']]), metas)):
                m['poster'] = p
        if len(metas) >= MIN_ROW or not os.path.exists(os.path.join(OUT, f'catalog/{kind}/{rid}.json')):
            write_row(kind, rid, metas)
        report.append({'row': name, 'kind': kind, 'shown': [m['name'] for m in metas], 'blocked': blocked})
        names[rid] = {'type': kind, 'id': rid, 'name': name, 'extra': [{'name': 'skip'}]}
    write('manifest.json', {
        'id': 'home.rows.hindi.family', 'version': '1.2.0', 'name': 'Family Home Rows',
        'description': 'Popular in India, refreshed daily. Every title was made in Hindi, or has a Hindi dub on the streaming service its tag names; titles with nudity are left out. Lists only, no videos.',
        'resources': ['catalog'], 'types': ['movie', 'series'], 'idPrefixes': ['tt'], 'catalogs': list(names.values())})
    open(os.path.join(OUT, '.nojekyll'), 'w').close()
    save({k: v for k, v in cache.items() if (TODAY - dt.date.fromisoformat(v['day'])).days < 90})
    json.dump(report, open(os.path.join(HERE, 'report.json'), 'w'), ensure_ascii=False, indent=1)
    for r in report:
        print(f"{r['row']:24}{r['kind']:7} shown {len(r['shown']):3}  left out {len(r['blocked'])}")
    for f in failed:
        print('FAILED', f)
    print('titles', len(titles), 'checked', sum(t in cache for t in titles))
    for c in CUT:
        print('REFUSED, used the saved lists:', c)
    fresh = max((p['at'] for p in PAGES.values()), default=0)
    print('newest list', round((time.time() - fresh) / 3600, 1), 'hours old, oldest', round((time.time() - min((p['at'] for p in PAGES.values()), default=0)) / 86400, 1), 'days')
    if failed or time.time() - fresh > 3 * 86400:     # the workflow tries again, and GitHub reports it if that fails too
        sys.exit(1)


if __name__ == '__main__':
    main()
