#!/usr/bin/env python3
"""Builds a static Stremio catalog add-on: popular titles in India, checked for Hindi audio and nudity.

Popularity and dub languages: JustWatch India. Sex & Nudity votes: IMDb's parents guide through api.tiffara.com
(the service Stremio Origin uses for the same thing). Names and posters: Cinemeta. It lists titles only, no videos.
Run daily by .github/workflows/daily.yml. A row that comes out too short keeps yesterday's version.
"""
import concurrent.futures as cf, datetime as dt, json, os, random, sys, time, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
OUT, CACHE = os.path.join(HERE, 'docs'), os.path.join(HERE, 'cache.json')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
ROW, MIN_ROW = 40, 5
GQL = '''query P($f:TitleFilter,$n:Int!,$a:String){popularTitles(country:IN,filter:$f,first:$n,after:$a,sortBy:POPULAR){
pageInfo{endCursor hasNextPage} edges{node{objectType content(country:IN,language:"en"){title originalTitle originalReleaseYear
ageCertification productionCountries externalIds{imdbId} genres{shortName} scoring{imdbScore imdbVotes}}
offers(country:IN,platform:WEB){monetizationType audioLanguages}}}}}'''
GENRES = {'action', 'thriller', 'comedy', 'romance', 'drama'}   # no title twice: skip those already in another of these
ADULT = {'A', 'R', 'NC-17', '18', '18+', 'TV-MA', 'S', 'X', 'R18+'}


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


def popular(want, pages, **where):
    """Titles in JustWatch's popularity order that pass want()."""
    out, after = [], None
    for _ in range(pages):
        d = get('https://apis.justwatch.com/graphql', {'query': GQL, 'variables': {'f': where, 'n': 60, 'a': after}})
        if not d.get('data'):
            raise RuntimeError(str(d)[:300])
        p = d['data']['popularTitles']
        for e in p['edges']:
            c = e['node']['content']
            t = {'id': (c['externalIds'] or {}).get('imdbId'), 'kind': 'movie' if e['node']['objectType'] == 'MOVIE' else 'series',
                 'title': c['title'], 'script': south_script(c['originalTitle'] or ''), 'year': c['originalReleaseYear'], 'cert': c['ageCertification'] or '',
                 'from': c['productionCountries'] or [], 'genres': [g['shortName'] for g in c['genres']],
                 'score': (c['scoring'] or {}).get('imdbScore') or 0, 'votes': (c['scoring'] or {}).get('imdbVotes') or 0,
                 'hindi': any('hi' in (o['audioLanguages'] or []) for o in e['node']['offers']),
                 'out': any(o['monetizationType'] != 'CINEMA' for o in e['node']['offers'])}
            # A floor on IMDb votes drops unreleased films and obscure ones nobody has rated for nudity either.
            floor = 500 if t['kind'] == 'movie' else 30 if made_in(t, 'KR', 'CN', 'TW', 'HK', 'JP') else 200
            if (t['id'] or '').startswith('tt') and t['out'] and t['votes'] >= floor and (t['year'] or 9999) <= TODAY.year and want(t):
                out.append(t)
        time.sleep(0.7)
        after = p['pageInfo']['endCursor']
        if not p['pageInfo']['hasNextPage']:
            break
    return out


def nudity(tt):
    """[none, mild, moderate, severe] votes for sex and nudity; [] when nobody voted."""
    for c in get(f'https://api.tiffara.com/titles/{tt}/parentsGuide').get('parentsGuide', []):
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
    langs = get(f"https://api.tiffara.com/titles/{t['id']}").get('spokenLanguages') or []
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
    """South Indian titles need Hindi audio in every row; their own rows hold nothing else, the Hindi rows none."""
    if south(t, info):
        return t['hindi'] and rid not in ('hindi-movies', 'hindi-series')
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
        ('today-movies', 'movie', 'Popular in India today', lambda: popular(yes, 3, objectTypes=M)),
        ('today-series', 'series', 'Popular in India today', lambda: popular(live, 3, objectTypes=S)),
        ('picks-movies', 'movie', "Today's picks", lambda: shuffled(popular(good, 10, objectTypes=M))),
        ('picks-series', 'series', "Today's picks", lambda: shuffled(popular(good, 10, objectTypes=S))),
        ('south-movies', 'movie', 'South Indian in Hindi', lambda: popular(lambda t: t['hindi'] and made_in(t, 'IN'), 8, objectTypes=M, productionCountries=['IN'])),
        ('south-series', 'series', 'South Indian in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'IN') and (t['script'] or t['title'].isascii()), 30, objectTypes=S, productionCountries=['IN'])),
        ('k-hindi', 'series', 'K-Drama in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'KR'), 12, objectTypes=S, productionCountries=['KR'])),
        ('c-hindi', 'series', 'C-Drama in Hindi', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'CN', 'TW', 'HK'), 8, objectTypes=S, productionCountries=['CN', 'TW', 'HK'])),
        ('anime-hindi', 'series', 'Anime in Hindi', lambda: popular(lambda t: t['hindi'] and 'ani' in t['genres'] and made_in(t, 'JP'), 6, objectTypes=S, productionCountries=['JP'])),
        ('hindi-series', 'series', 'Hindi series', lambda: popular(lambda t: t['hindi'] and live(t) and made_in(t, 'IN'), 4, objectTypes=S, productionCountries=['IN'])),
        ('hindi-movies', 'movie', 'Hindi movies', lambda: popular(lambda t: t['hindi'] and made_in(t, 'IN'), 4, objectTypes=M, productionCountries=['IN'])),
        ('world-hindi', 'movie', 'Hollywood in Hindi', lambda: popular(lambda t: t['hindi'] and made_in(t, 'US', 'GB'), 6, objectTypes=M, productionCountries=['US', 'GB'])),
        ('action', 'movie', 'Action movies', lambda: popular(genre('act'), 8, objectTypes=M, genres=['act'])),
        ('thriller', 'movie', 'Thriller movies', lambda: popular(genre('trl'), 8, objectTypes=M, genres=['trl'])),
        ('comedy', 'movie', 'Comedy movies', lambda: popular(genre('cmy'), 8, objectTypes=M, genres=['cmy'])),
        ('romance', 'movie', 'Romance movies', lambda: popular(genre('rma'), 8, objectTypes=M, genres=['rma'])),
        ('drama', 'movie', 'Drama movies', lambda: popular(genre('drm'), 8, objectTypes=M, genres=['drm'])),
    ]


def shuffled(ts):
    """A different selection every day, the same one all day."""
    random.Random(TODAY.isoformat()).shuffle(ts)
    return ts[:90]


def write(path, data):
    path = os.path.join(OUT, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))


def main():
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    spec, report, failed = rows(), [], []
    with cf.ThreadPoolExecutor(2) as pool:
        jobs = {r[0]: pool.submit(r[3]) for r in spec}
    found = {}
    for rid, *_ in spec:
        try:
            found[rid] = jobs[rid].result()
        except Exception as e:
            failed.append(f'{rid}: {e}')
            found[rid] = []
    titles = {t['id']: t for r, ts in found.items() for t in ts[:400 if r == 'south-series' else 200]}

    def look(tt):
        old = cache.get(tt)
        if old and old.get('v') == 3 and (TODAY - dt.date.fromisoformat(old['day'])).days < 20 + int(tt[-1]):   # spread the re-checks out
            return tt, old
        try:
            votes = old['nudity'] if old and old.get('v') == 2 else nudity(tt)
            keep = old['meta'] if old and old.get('v') == 2 else None
            return tt, {'day': TODAY.isoformat(), 'nudity': votes, 'lang': language(titles[tt]), 'meta': (keep or meta(titles[tt])) if clean(titles[tt]['cert'], votes, censored(titles[tt])) else {}, 'v': 3}
        except Exception as e:
            return tt, old      # None: not checked, so not shown
    with cf.ThreadPoolExecutor(8) as pool:
        for tt, info in pool.map(look, titles):
            if info:
                cache[tt] = info

    names, seen = {}, set()
    for rid, kind, name, _ in spec:
        metas, blocked = [], []
        for t in found[rid]:
            info = cache.get(t['id'])
            if not info or rid in GENRES and t['id'] in seen or not country_ok(t, info, rid) or not language_ok(t, info, rid):
                continue
            if not clean(t['cert'], info['nudity'], censored(t)):
                blocked.append(t['title'])
            elif info['meta'].get('name') and info['meta'].get('poster'):
                metas.append({'id': t['id'], 'type': kind, **{k: v for k, v in info['meta'].items() if k != 'country'}})
            if len(metas) == ROW:
                break
        if rid in GENRES:
            seen.update(m['id'] for m in metas)
        file = f'catalog/{kind}/{rid}.json'
        if len(metas) >= MIN_ROW:
            write(file, {'metas': metas})
        elif not os.path.exists(os.path.join(OUT, file)):
            write(file, {'metas': metas})
        report.append({'row': name, 'kind': kind, 'shown': [m['name'] for m in metas], 'blocked': blocked})
        names[rid] = {'type': kind, 'id': rid, 'name': name}
    write('manifest.json', {
        'id': 'home.rows.hindi.family', 'version': '1.0.0', 'name': 'Family Home Rows',
        'description': 'Popular in India, refreshed daily. Hindi rows list titles with a Hindi dub; titles with nudity are left out. Lists only, no videos.',
        'resources': ['catalog'], 'types': ['movie', 'series'], 'idPrefixes': ['tt'], 'catalogs': list(names.values())})
    open(os.path.join(OUT, '.nojekyll'), 'w').close()
    keep = {k: v for k, v in cache.items() if (TODAY - dt.date.fromisoformat(v['day'])).days < 90}
    json.dump(keep, open(CACHE, 'w'), ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    json.dump(report, open(os.path.join(HERE, 'report.json'), 'w'), ensure_ascii=False, indent=1)
    for r in report:
        print(f"{r['row']:24}{r['kind']:7} shown {len(r['shown']):3}  left out {len(r['blocked'])}")
    for f in failed:
        print('FAILED', f)
    print('titles', len(titles), 'checked', sum(t in cache for t in titles))
    if sum(len(r['shown']) >= MIN_ROW for r in report) < len(report) // 2:
        sys.exit('most rows failed')


if __name__ == '__main__':
    main()
