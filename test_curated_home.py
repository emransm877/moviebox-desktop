"""Owned metadata, real native eligibility logic and zero media or network calls."""
import copy
from datetime import date, timedelta
import random
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from curated_home import candidate, populate, spotlights
from quality_refresh import NativeHTTPFailure
from test_native_regressions import ready_native, source

TODAY = date(2026, 12, 22)


def title(key='one', **extra):
    row = dict(subjectId=key, title='Film '+key, subjectType=1, releaseDate='2026-09-21',
               countryName='USA', language='English', imdbRatingCount=1200, hasResource=True,
               cover={'url':'https://images.example.test/'+key+'.jpg'})
    row.update(extra)
    return row


def fixture():
    native = ready_native()
    native.request = Mock(side_effect=AssertionError('Only the stubbed resource method may run'))
    native.resources = Mock(side_effect=lambda sid, se, ep, q, **kw: {
        'collectionResolutions':[{'resolution':720},{'resolution':2160}],
        'list':[source(1080, season=se, episode=ep)]})
    return SimpleNamespace(native=native, request=Mock(return_value={'items':[]}))


class CuratedHomeTests(unittest.TestCase):
    def query(self, api, rows, seed=1):
        return spotlights(api, {'Discover':rows}, today=TODAY, rng=random.Random(seed))

    def test_date_and_popularity_are_independently_required(self):
        for days, ok in ((-1,False), (0,True), (365,True), (366,False)):
            row = title(releaseDate=(TODAY-timedelta(days=days)).isoformat())
            self.assertEqual(bool(candidate(row, False, TODAY)), ok)
        self.assertFalse(candidate(title(imdbRatingCount=None, imdbRatingValue=9),False,TODAY))
        self.assertFalse(candidate(title(imdbRatingCount=999, imdbRatingValue=9),True,TODAY))
        self.assertTrue(candidate(title(imdbRatingCount=None, imdbRatingValue=6),True,TODAY))
        self.assertFalse(candidate(title(imdbRatingCount=None, imdbRatingValue=5.9),True,TODAY))
        for field in ('rank','isTrending','isPopular'):
            self.assertTrue(candidate(title(imdbRatingCount=None, **{field:1}),False,TODAY))

    def test_unknowns_dubs_locks_and_camera_prints_never_trigger_offer_checks(self):
        rejected = [dict(countryName='Canada'),dict(countryName='India',language='Tamil',title='New [Hindi]'),
                    dict(countryName='India',language=''),dict(language='Spanish'),dict(countryName=''),
                    dict(subjectType=3),dict(releaseDate='2026'),dict(releaseDate='unknown'),dict(cover={}),
                    dict(isForbid=True),dict(hasResource=False),dict(isTrailer=True),dict(vipLocked=True),
                    dict(requireMemberType=1),dict(accessStrategy={'requiredVipLevel':1}),dict(isCam=True),
                    dict(title='New [HD CAM]'),dict(title='Teaser'),dict(labels=['CAMRip']),
                    dict(qualityTag='HDTS'),dict(status='Coming Soon')]
        api = fixture()
        self.assertEqual(self.query(api,[title(str(i),**opts) for i,opts in enumerate(rejected)]),[])
        api.native.resources.assert_not_called()

    def test_limits_shuffling_balanced_groups_and_no_side_effects(self):
        rows = [title(str(i),subjectType=1+i%2,countryName='India' if i%4<2 else 'US',
                      language='Hindi' if i%4<2 else 'en') for i in range(80)]
        original = copy.deepcopy(rows)
        api = fixture()
        picks = self.query(api, rows)
        self.assertEqual(len(picks),8)
        self.assertEqual(len({(r['subjectType'],r['countryName']) for r in picks}),4)
        self.assertEqual(api.native.resources.call_count,8)
        api.request.assert_not_called()
        api.native.request.assert_not_called()
        self.assertEqual(api.native.last_play_info,{})
        self.assertEqual(api.native.resource_context,{})
        self.assertEqual(api.native.caption_cache,{})
        self.assertEqual(rows,original)
        self.assertNotEqual(picks,self.query(fixture(),rows,27))

    def test_ranked_fallback_and_visual_dedupe(self):
        api = fixture()
        first = title('film',imdbRatingCount=None,imdbRatingValue='7.3',language='')
        api.request.return_value={'items':[first,dict(first,subjectId='alt',title='Film film [Hindi]',
            cover={'url':'https://images.example.test/alt.jpg'}),title('other',cover={'url':'https://images.example.test/film.jpg?size=100'})]}
        self.assertEqual(self.query(api,[title('unknown',countryName='')]),[first])
        self.assertEqual(api.request.call_count,2)
        self.assertTrue(all(c.args[1]['sort']=='Hottest' for c in api.request.call_args_list))
        api.native.resources.assert_called_once()

    def test_latest_released_season_and_hindi_source(self):
        row = title(subjectType=2, countryName='India', language='', originalLanguage='hi',
                    releaseDate='2019-04-04', currentSeason={'se':4,'releaseDate':'2026-11-20'})
        api = fixture()
        self.assertEqual(self.query(api,[row]),[row])
        self.assertEqual(api.native.resources.call_args.args,('one',4,1,1080))
        self.assertEqual(api.native.resources.call_args.kwargs,{'pager_mode':2})
        api.native.resources.side_effect = lambda *a,**kw: {'list':[source(1080,season=1,episode=1)]}
        self.assertEqual(self.query(api,[row]),[])
        self.assertTrue(candidate(title(countryName='India',language='',industry='Bollywood'),False,TODAY))

    def test_unlocked_full_length_480p_only_is_playable(self):
        api = fixture()
        api.native.resources.side_effect = lambda *a,**kw: {'list':[source(480)]}
        self.assertEqual(self.query(api,[title()]),[title()])
        api.native.resources.assert_called_once()

    def test_late_row_lock_retracts_same_quality_from_playback_and_offer(self):
        for rows in ([source(1080),source(1080,member=1)], [source(1080,member=1),source(1080)]):
            api = fixture()
            api.native.resources.side_effect = lambda *a,**kw: {'list':rows}
            self.assertEqual(self.query(api,[title()]),[])
            with self.assertRaisesRegex(RuntimeError,'No unlocked native MP4'):
                api.native.playback(title())
            self.assertEqual(api.native.resources.call_count,2)

    def test_rejects_locked_unknown_resolution_preview_or_uncertain_sources(self):
        for row in (None,source(0),source(480,member=1),source(1080,member=1),dict(source(1080),quality='CAM'),
                    dict(source(1080),duration=15),dict(source(1080),duration=0),
                    dict(source(1080),resourceLink='http://example.test/not-secure'),
                    dict(source(1080),vipLocked=True)):
            api = fixture()
            api.native.resources.side_effect = lambda *a,**kw: {'list':[row] if row else []}
            self.assertEqual(self.query(api,[title()]),[])
            api.native.resources.assert_called_once()
        api = fixture()
        api.native.resources.side_effect = lambda *a,**kw: {'list':[source(1080)],
            'collectionResolutions':[{'resolution':1080,'vipLocked':True}]}
        self.assertEqual(self.query(api,[title()]),[])

    def test_disabled_or_unsafe_variants_exclude_the_whole_feature(self):
        api = fixture()
        self.assertEqual(self.query(api, [title(isAvailable=False)]), [])
        api.native.resources.assert_not_called()
        for bad in (dict(source(1080), isAvailable=False), dict(source(1080), qualityTag='HD-CAM'),
                    dict(source(1080), resourceLink='https://host.invalid/'),
                    dict(source(1080), resourceLink='https://host.invalid:bad/movie.mp4')):
            for rows in ([bad], [bad, source(480)], [source(480), bad],
                         [bad, source(1080)], [source(1080), bad]):
                api = fixture()
                api.native.resources.side_effect = lambda *a, **kw: {'list': rows}
                self.assertEqual(self.query(api, [title()]), [])
                api.native.resources.assert_called_once()
        api = fixture()
        api.native.resources.side_effect = lambda *a, **kw: {'list': [source(1080), source(480)]}
        self.assertEqual(self.query(api, [title()]), [title()])

    def test_rate_limit_stops_and_stale_data_never_repopulates_empty_hero(self):
        api = fixture()
        api.native.resources.side_effect = NativeHTTPFailure(429,'fixture')
        self.assertEqual(self.query(api,[title('a'),title('b')]),[])
        api.native.resources.assert_called_once()
        hero = Mock(generation=1)
        window = SimpleNamespace(api=api,sections={'Discover':[title()]},hero=hero,submit=Mock())
        populate(window)
        hero.hide.assert_called_once()
        hero.set_slides.assert_not_called()
        _, done = window.submit.call_args.args
        window.sections = {}
        done([title()])
        self.assertEqual(hero.slides,[])
        self.assertIsNone(hero.subject)
        hero.set_slides.assert_not_called()
        populate(window)
        window.submit.assert_called_once()
