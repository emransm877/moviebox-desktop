"""Home spotlight only. Metadata never grants playback access."""
from datetime import date
import math
import random
import re
from urllib.parse import urlsplit

from browse_filters import BrowseCatalogue

MAX_OFFERS = 8
RANKED = re.compile(r'\b(?:trending|popular|hottest|most watched|top\s*\d+|blockbusters?)\b', re.I)
POOR = re.compile(r'(?<![a-z0-9])(?:hd[ ._-]?)?(?:cam(?:rip|print|era print)?|ts|tc|telesync|telecine|'
                  r'pre[ ._-]?dvd(?:rip)?|screener|hqcam|trailer|teaser|preview|low quality|coming soon|'
                  r'not yet released|unavailable)(?![a-z0-9])', re.I)
EDITION = re.compile(r'(?:\s*\[(?:hindi|english|tamil|telugu|urdu|bengali|bangla|dubbed)\])+$', re.I)


def number(value):
    try:
        n = float(str(value).replace(',', ''))
        return n if math.isfinite(n) else 0
    except (TypeError, ValueError):
        return 0


def allowed(record):
    if not isinstance(record, dict):
        return False
    for name in ('isCam', 'isCAM', 'cam', 'isTrailer', 'isPreview', 'isComingSoon', 'isForbid',
                 'limited', 'vipLocked', 'vip_locked', 'isVip', 'locked', 'requireMemberType',
                 'requiredVipLevel', 'isUnavailable', 'isLowQuality'):
        if str(record.get(name) or '').lower() not in ('', '0', 'false'):
            return False
    for flag in ('hasResource', 'isAvailable'):
        if flag in record and str(record[flag]).lower() not in ('true', '1'):
            return False
    policy = record.get('accessStrategy') or {}
    if not isinstance(policy, dict) or any(str(policy.get(k) or '').lower() not in ('', '0', 'false')
        for k in ('requiredVipLevel', 'requireMemberType', 'vipLocked', 'locked')):
        return False
    return not any(POOR.search(str(record.get(k) or '')) for k in (
        'title', 'name', 'quality', 'qualityTag', 'qualityLabel', 'versionName', 'resourceName',
        'fileName', 'releaseStatus', 'status', 'tags', 'labels', 'resourceDetectors', 'coverLabel', 'corner'))


def address(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == 'https' and url.hostname and url.username is None
                and url.port != 0 and url.path.strip('/') and chr(92) not in value):
            return url.hostname, url.path
    except (TypeError, ValueError, AttributeError):
        pass
    return None


def valid_offer(batch, row, resolution, size, duration):
    """Additional hero evidence after the normal native eligibility checks."""
    link = address(row.get('resourceLink'))
    return (allowed(batch) and allowed(row) and link and not POOR.search(link[1])
            and resolution > 0 and duration >= 300 and size >= 3 * 1024 * 1024)


def market(item):
    country = str(item.get('countryName') or item.get('country') or item.get('countryCode') or '').strip().lower()
    language = next((item[k] for k in ('originalLanguage', 'originalLanguageCode', 'originalLan',
                                      'language', 'lanName', 'lanCode') if item.get(k)), '')
    if not language:
        for dub in (item.get('dubs') or []):
            if isinstance(dub, dict) and dub.get('original') in (True, 1, '1'):
                language = dub.get('lanCode') or dub.get('lanName') or ''
                break
    language = str(language).strip().lower().replace('_', '-').split('-')[0]
    if country in ('united states', 'united states of america', 'usa', 'us', 'u.s.a.') and language in ('', 'en', 'eng', 'english'):
        return 'US'
    if country in ('india', 'in', 'ind'):
        bollywood = any(re.search(r'\bbollywood\b', str(item.get(k) or ''), re.I)
                         for k in ('industry', 'genre', 'tags', 'category'))
        if language in ('hi', 'hin', 'hindi') or (not language and bollywood):
            return 'IN'
    return None


def popular(item, ranked):
    if any(number(item.get(k)) > 0 for k in ('rank', 'trendingRank', 'popularityRank')):
        return True
    if any(item.get(k) in (True, 1, '1', 'true') for k in ('isTrending', 'trending', 'isPopular')):
        return True
    votes = [number(item[k]) for k in ('imdbRatingCount', 'imdbVotes', 'imdbVoteCount') if item.get(k) not in (None, '')]
    if votes:
        return max(votes) >= 1000
    return ranked and 6 <= number(item.get('imdbRatingValue')) <= 10


def candidate(item, ranked, today):
    if not allowed(item) or not popular(item, ranked):
        return None
    identity = str(item.get('subjectId') or '').strip()
    kind = int(item.get('subjectType') or 0)
    title = item.get('title')
    region = market(item)
    art = address((item.get('cover') or {}).get('url'))
    if (not region or kind not in (1, 2) or not identity or identity == '0'
            or not isinstance(title, str) or title.strip().lower() in ('', 'n/a', 'unknown', 'untitled') or not art):
        return None
    if not isinstance(item.get('genre', ''), str):
        return None
    released = item.get('releaseDate')
    se, ep = 0, 0
    if kind == 2:
        current = item.get('currentSeason') or {}
        if not isinstance(current, dict):
            current = {'se': current}
        if not allowed(current):
            return None
        released = current.get('releaseDate') or item.get('seasonReleaseDate') or released
        se = int(current.get('se') or item.get('seasonNumber') or 1)
        ep = int(current.get('firstEpisode') or 1)
        if se < 1 or ep < 1:
            return None
    stamp = date.fromisoformat(str(released).split('T')[0])
    if not 0 <= (today - stamp).days <= 365:
        return None
    base = ' '.join(EDITION.sub('', title.strip()).casefold().split())
    if not base:
        return None
    return (region, kind), (identity, art, (base, kind)), se, ep


def spotlights(api, sections, *, today=None, rng=None, cancelled=lambda: False):
    """At most two ranked pages and eight serial first-batch offer checks."""
    native = getattr(api, 'native', None)
    if not native or not sections:
        return []
    today = today or date.today()
    rng = rng or random.SystemRandom()
    groups = {}
    seen = [set(), set(), set()]

    def add(rows, ranked):
        for row in rows:
            try:
                value = candidate(row, ranked, today)
            except (ValueError, OverflowError, TypeError, AttributeError):
                continue
            if not value:
                continue
            bucket, keys, se, ep = value
            if any(key in taken for key, taken in zip(keys, seen)):
                continue
            for key, taken in zip(keys, seen):
                taken.add(key)
            groups.setdefault(bucket, []).append((row, se, ep))

    for name, rows in sections.items():
        add(rows, bool(RANKED.search(name)))
    for kind in ('movies', 'series'):
        if cancelled():
            return []
        if len(seen[0]) >= MAX_OFFERS and len(groups) == 4:
            break
        try:
            page = BrowseCatalogue(api).page(kind, {'sort': 'Hottest'})
            add(page['items'], True)
        except Exception as error:
            if getattr(error, 'code', None) in (401, 403, 429, 441):
                return []
    buckets = list(groups.values())
    rng.shuffle(buckets)
    for bucket in buckets:
        rng.shuffle(bucket)
    offers = []
    remaining = MAX_OFFERS
    while buckets and remaining:
        for bucket in buckets[:]:
            if not remaining or cancelled():
                return offers
            row, season, episode = bucket.pop()
            if not bucket:
                buckets.remove(bucket)
            remaining -= 1
            try:
                if native.playback(row, season, episode, offer_only=True):
                    offers.append(row)
            except Exception as error:
                if getattr(error, 'code', None) in (401, 403, 429, 441):
                    return offers
    rng.shuffle(offers)
    return offers


def populate(window):
    """Drop stale home responses. Never seed the carousel from unverified rails."""
    sections, service = window.sections, window.api
    hero = window.hero
    hero.hide()
    hero.subject, hero.slides, hero.slide_index = None, [], 0
    hero.generation += 1
    if getattr(hero, 'spatial', None):
        hero.spatial.set_subjects([])
        hero.spatial.polygons = []
        hero.spatial.press_subject = None
    if not sections:
        return

    def stale():
        return (getattr(window, 'closing', False) or sections is not window.sections
                or window.api is not service)

    def ready(rows):
        if stale() or not rows:
            return
        hero.set_slides(rows)
        hero.setVisible(window.nav_buttons['home'].isChecked() and window.height() >= 700)

    window.submit(lambda: spotlights(service, sections, cancelled=stale), ready,
                  message='', failure=lambda _: None)
