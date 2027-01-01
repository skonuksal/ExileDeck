import asyncio
import os
import inspect
import re
import unittest, time, types
from unittest.mock import patch
import main

class _NoLiveItems(unittest.TestCase):
    def setUp(self):
        super().setUp()
        p1 = patch('main.known_base_types', return_value=set())
        p2 = patch('main.known_unique_names', return_value={})
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)


class Tests(_NoLiveItems):
    def test_non_item(self):
        with self.assertRaises(ValueError):
            main.parse('private text')

    def test_unique(self):
        item=main.parse('Item Class: Amulets\r\nRarity: Unique\r\nAstramentis\r\nStellar Amulet\r\n--------\r\nQuality: +20%')
        self.assertEqual(item['base'],'Stellar Amulet')

    @patch('main.request')
    def test_rare(self,req):
        req.return_value={'result':[{'id':'explicit','entries':[{'id':'life','text':'# to maximum Life'}]}]}
        item=main.parse('Rarity: Rare\nGrim Knot\nGold Ring\n--------\n+98 to maximum Life\n+40 to maximum Life (implicit)')
        self.assertEqual([m['min'] for m in item['mods']],[78])

    @patch('main.request')
    def test_grouped(self,req):
        req.side_effect=[{'result':[{'realm':'poe2','id':'Standard'}]},
            {'result':['a','b','c'],'id':'test'},
            {'result':[{'listing':{'price':{'amount':v,'currency':k}}} for k,v in [('chaos',1),('chaos',3),('divine',5)]]}]
        rows=main.price(main.parse('Rarity: Normal\nGold Ring'),'Standard',[])['rows']
        self.assertEqual(rows,['2 chaos  ·  1–3  (n=2)','5 divine  ·  5–5  (n=1)'])

    def test_unidentified(self):
        item=main.parse('Rarity: Unique\nGold Ring\n--------\nUnidentified')
        self.assertTrue(item['unidentified'])
        self.assertEqual(item['base'],'Gold Ring')

    @patch('main.request')
    def test_advanced_roll(self,req):
        req.return_value={'result':[{'id':'explicit','entries':[{'id':'life','text':'# to maximum Life'}]}]}
        item=main.parse('Rarity: Rare\nGrim Knot\nGold Ring\n--------\n{ Prefix Modifier }\n+90(85-99) to maximum Life')
        self.assertEqual(item['mods'][0]['min'],72)

class NetworkTests(unittest.TestCase):
    def setUp(self):
        main.cache.clear()
        main.wait_until.clear()
        main.league_state.clear()

    def tearDown(self):
        self.setUp()

    def test_tls_verification(self):
        self.assertTrue(main.tls_context().check_hostname)
        self.assertEqual(main.tls_context().verify_mode, main.ssl.CERT_REQUIRED)

    @patch('main.request')
    def test_no_providers(self,request):
        request.side_effect=ValueError('Leagues · DNS lookup failed.')
        info=main.run('leagues','','',[])
        self.assertIn('Standard',info['leagues'])
        self.assertIn('DNS',info['warning'])
        self.assertIn('Bundled',info['warning'])
        res=main.run('price','Rarity: Normal\nGold Ring','Standard',[])
        self.assertNotIn('rows',res)
        self.assertIn('DNS',res['error'])

    @patch('main.request')
    def test_league_mirror(self,request):
        request.side_effect=[ValueError('Trade unavailable'),
                             {'economyLeagues':[{'name':'New league','indexed':True}]}]
        info=main.run('leagues','','',[])
        self.assertEqual(info['leagues'],['New league'])
        self.assertIn('poe.ninja',info['warning'])

    @patch('main.urlopen')
    @patch('main.subprocess.run')
    def test_tls_fallback(self,run,open_url):
        open_url.side_effect=main.URLError(main.ssl.SSLCertVerificationError('test'))
        run.return_value.returncode=0
        run.return_value.stdout=b'HTTP/2 200\r\ncontent-type: application/json\r\n\r\n{"result":[{"realm":"poe2","id":"A"}]}'
        with patch('main._read_disk_cache', return_value=None), patch('main._write_disk_cache'):
            self.assertEqual(main.leagues(),['A'])
        self.assertNotIn('-k',run.call_args.args[0])

    @patch('main.urlopen')
    @patch('main.subprocess.run')
    def test_429_no_retry(self,run,open_url):
        open_url.side_effect=main.HTTPError(main.TRADE,429,'slow down',{'Retry-After':'45'},None)
        with patch('main._read_disk_cache', return_value=None), patch('main._save_rate_state'):
            with self.assertRaisesRegex(ValueError,'45s'):
                main.request(main.TRADE+'data/leagues')
        self.assertIn('Trade',main.wait_until)
        self.assertNotIn('poe.ninja',main.wait_until)
        run.assert_not_called()

    def test_ggg_rate_limit_headers(self):
        main.rate_windows.clear()
        main.wait_until.clear()
        with patch('main._save_rate_state'):
            main.update_ggg_limits('Search', {
                'X-Rate-Limit-Policy': 'trade-search-request-limit',
                'X-Rate-Limit-Ip': '5:10:60,15:60:120',
                'X-Rate-Limit-Ip-State': '5:10:0,6:60:0',
            })
        self.assertIn('Trade', main.wait_until)
        self.assertGreater(main.wait_until['Trade'], main.time.monotonic() + 5)
        main.rate_windows.clear()
        main.wait_until.clear()

    @patch('main.urlopen')
    def test_non_json(self,open_url):
        response=open_url.return_value.__enter__.return_value
        response.status=200
        response.headers={}
        response.read.return_value=b'<html>Wi-Fi</html>'
        with patch('main._read_disk_cache', return_value=None):
            with self.assertRaisesRegex(ValueError,'Leagues .*Expected JSON'):
                main.request(main.TRADE+'data/leagues')

@patch('main.leagues',return_value=['Standard'])
class AutoTests(_NoLiveItems):
    def setUp(self):
        super().setUp()
        self.item=dict(name='Grim Knot',base='Gold Ring',rarity='Rare',mods=[
            dict(label='+40% to Fire Resistance',id='fire',roll=40,min=32),
            dict(label='+90 to maximum Life',id='life',roll=90,min=72)])
        self.offer={'result':[{'listing':{'price':{'currency':'chaos','amount':5}}}]}
        self.hit={'result':['1'],'id':'q'}
        self.empty={'result':[]}

    @patch('main.request')
    def test_success_first(self,req,_):
        req.side_effect=[self.hit,self.offer]
        r=main.price(self.item,'Standard',[],auto=True)
        self.assertEqual(r['bounds'],{'fire':32,'life':72})
        self.assertEqual(r['attempts'],1)
        self.assertEqual(req.call_count,2)

    @patch('main.request')
    def test_second_after_unpriced(self,req,_):
        req.side_effect=[self.hit,{'result':[None,{'listing':{}}]},self.hit,self.offer]
        r=main.price(self.item,'Standard',[],auto=True)
        self.assertEqual(r['bounds'],{'life':54})
        self.assertEqual(r['attempts'],2)

    @patch('main.request')
    def test_single_priority(self,req,_):
        req.side_effect=[self.empty,self.hit,self.offer]
        r=main.price(self.item,'Standard',[],auto=True)
        self.assertEqual(r['bounds'],{'life':54})
        self.assertEqual(r['attempts'],2)

    @patch('main.request')
    def test_base_fallback(self,req,_):
        one_mod=dict(name='Grim Knot',base='Gold Ring',rarity='Rare',mods=[
            dict(label='+90 to maximum Life',id='life',roll=90,min=72)])
        req.side_effect=[self.empty,self.hit,self.offer]
        r=main.price(one_mod,'Standard',[],auto=True)
        self.assertEqual(r['match'],'Base only')
        self.assertEqual(r['bounds'],{})
        for call in req.call_args_list[:-1]:
            q=call.args[1]['query']
            self.assertTrue(call.args[0].endswith('/Standard'))
            self.assertEqual(q['type'],'Gold Ring')
            self.assertEqual(q['filters']['type_filters']['filters']['rarity']['option'],'rare')
            self.assertEqual(q['status']['option'],'available')

    @patch('main.request')
    def test_no_matches(self,req,_):
        req.return_value=self.empty
        r=main.price(self.item,'Standard',[],auto=True)
        self.assertNotIn('rows',r)
        self.assertNotIn('fewer filters',r['error'])
        self.assertEqual(req.call_count,2)

    @patch('main.unique_base_for', side_effect=lambda name, base='': base)
    @patch('main.request')
    def test_unique_stays_unique(self,req,_,__):
        req.side_effect=[self.empty,self.hit,self.offer]
        r=main.run('auto','Rarity: Unique\nAstramentis\nStellar Amulet','Standard',[])
        self.assertIn('Offline possible',r['match'])
        self.assertEqual(req.call_args_list[1].args[1]['query']['name'],'Astramentis')
        self.assertEqual(req.call_args_list[1].args[1]['query']['status']['option'],'any')

    @patch('main.request')
    def test_manual_and_errors(self,req,_):
        req.return_value=self.empty
        main.price(self.item,'Standard',['life'])
        self.assertEqual(req.call_count,1)
        req.reset_mock()
        req.side_effect=ValueError('HTTP 429')
        with self.assertRaisesRegex(ValueError,'429'):
            main.price(self.item,'Standard',[],auto=True)
        self.assertEqual(req.call_count,1)

    def test_deduplicate(self,_):
        self.item['mods']=[dict(label='+1 level',id='level',roll=1,min=1)]
        self.assertEqual(len(list(main.plans(self.item,[],True))),2)

class RuneTests(unittest.TestCase):
    @patch('main.leagues',return_value=['Test'])
    @patch('main.request')
    def test_totals(self,req,_):
        req.return_value={'core':{'primary':'divine','rates':{'exalted':100}},
                          'items':[{'id':'a','name':'Greater Iron Rune'}],
                          'lines':[{'id':'a','primaryValue':.25}]}
        rows=[dict(box=[0,0,.3,.2],name=name,stack=count) for name,count in
              [('Greater Iron Rune',2),('Divine Orb',3),('Unknown reward',1)]]
        result=main.reward_prices(rows,'Test')['entries']
        self.assertEqual([x['price'] for x in result],['50 ex','3 div','N/A'])
        self.assertEqual([x['best'] for x in result],[False,True,False])

    def test_shots(self):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as home, patch.dict(main.os.environ,DECKY_USER_HOME=home):
            folder=pathlib.Path(home)/'.local/share/Steam/userdata/1/760/remote/2694490/screenshots'
            folder.mkdir(parents=True)
            shot=folder/'new.jpg'
            shot.write_bytes(b'abc')
            self.assertEqual(main.newest_shot(0)[1],shot)
            self.assertIsNone(main.newest_shot(main.time.time_ns()+1))

class GemTests(_NoLiveItems):
    def test_advanced_gem(self):
        item=main.parse('Item Class: Skill Gems\r\nRarity: Gem\r\nSpark\r\n--------\r\nSpell\r\n'
                        'Level: 20 (Max)\r\nQuality: +20%\r\n--------\r\nRequires: Level 90\r\n'
                        '--------\r\nSockets: G G G G G\r\n--------\r\nCorrupted\r\n')
        self.assertEqual(item['name'],'Spark')
        self.assertEqual(item['details'],['Level 20','20% quality','5 sockets','Corrupted'])
        self.assertEqual(main.gem_filters(item),{
            'type_filters':{'filters':{'quality':{'min':20,'max':20}}},
            'misc_filters':{'filters':{'gem_sockets':{'min':5,'max':5},'gem_level':{'min':20,'max':20},
                                       'corrupted':{'option':'true'}}}})

    def test_support_does_not_use_character_level(self):
        item=main.parse('Rarity: Gem\nZenith I\n--------\nRequirements:\nLevel: 80')
        self.assertIsNone(item['level'])
        self.assertEqual(main.gem_filters(item),{'misc_filters':{'filters':{'corrupted':{'option':'false'}}}})

    def test_uncut(self):
        for name in ('Uncut Skill Gem (Level 20)','Uncut Spirit Gem (Level 12)','Uncut Support Gem'):
            item=main.parse('Rarity: Currency\n'+name)
            self.assertEqual((item['rarity'],item['base'],main.gem_filters(item)),('Gem',name,{}))
        item=main.parse('Rarity: Normal\nUncut Skill Gem\n--------\nLevel: 19')
        self.assertEqual(item['base'],'Uncut Skill Gem (Level 19)')
        with self.assertRaisesRegex(ValueError,'level missing'):
            main.parse('Rarity: Currency\nUncut Skill Gem')

    @patch('main.request')
    def test_catalogue(self,req):
        self.assertEqual(main.stage_for(main.TRADE+'data/items'),'Gem catalogue')
        req.return_value={'result':[{'id':'currency','entries':[{'type':'Divine Orb'}]},
            {'id':'gem','entries':[{'type':'Spark'},{'type':'Spark'},{'type':'Uncut Skill Gem'},
                                   {'type':'Uncut Skill Gem (Level 20)'},{'type':'Arc'}]}]}
        self.assertEqual(main.run('gems','','',[])['gems'],['Arc','Spark','Uncut Skill Gem (Level 20)'])

    @patch('main.leagues',return_value=['Standard'])
    @patch('main.request')
    def test_same_gem_across_fallback(self,req,_):
        req.return_value={'total':0,'result':[]}
        data=main.run('auto','Rarity: Gem\nSpark\n--------\nLevel: 18\nQuality: 0\nSockets: 4','Standard',[])
        self.assertEqual((data['total'],data['sample']),('0',0))
        q1,q2=[call.args[1]['query'] for call in req.call_args_list]
        self.assertEqual((q1['status']['option'],q2['status']['option']),('available','any'))
        self.assertEqual(q1['filters'],q2['filters'])
        self.assertEqual(q1['type'],q2['type'])
        self.assertEqual(q2['filters']['type_filters']['filters']['quality'],{'min':0,'max':0})
        self.assertEqual(q2['filters']['misc_filters']['filters']['gem_sockets'],{'min':4,'max':4})

class QuoteTests(_NoLiveItems):
    @patch('main.leagues',return_value=['Standard'])
    @patch('main.request')
    def test_inexact_and_priced_only(self,req,_):
        req.side_effect=[{'result':[str(i) for i in range(12)],'total':10000,'inexact':True,'id':'q'},
            {'result':[None,{'listing':{}},*({'listing':{'price':{'currency':k,'amount':v}}}
                        for k,v in [('exalted',2),('exalted',4),('divine',1),('exalted',0)])]}]
        item=dict(name='Grim Knot',base='Gold Ring',rarity='Rare',
                  mods=[dict(label='+40% to Fire Resistance',id='fire',roll=40,min=32)])
        result=main.price(item,'Standard',[],True)
        self.assertIn('fetch/0,1,2,3,4,5,6,7,8,9?',req.call_args_list[1].args[0])
        self.assertEqual((result['total'],result['sample']),('10,000+',3))
        self.assertEqual(result['details'],['Min +32% to Fire Resistance'])
        self.assertEqual(result['quotes'],[
            dict(code='ex',name='Exalted',amount='3',low='2',high='4',count=2),
            dict(code='div',name='Divine',amount='1',low='1',high='1',count=1)])

    def test_counts(self):
        self.assertIsNone(main.match_total({}))
        self.assertEqual(main.match_total({'total':40}),'40')
        self.assertEqual(main.match_total({'total':10000}),'10,000')


class OverlayTests(_NoLiveItems):
    @patch('main.request')
    def test_parse_rich_poe2_rare(self, req):
        req.return_value = {'result': [
            {'id': 'implicit', 'entries': [
                {'id': 'imp_rar', 'text': '#% increased Rarity of Items found'}
            ]},
            {'id': 'explicit', 'entries': [
                {'id': 'exp_life', 'text': '# to maximum Life'},
                {'id': 'exp_phys', 'text': 'Adds # to # Physical Damage to Attacks'},
                {'id': 'exp_acc', 'text': '# to Accuracy Rating'},
                {'id': 'exp_ms', 'text': '#% increased Movement Speed'},
            ]},
            {'id': 'rune', 'entries': [
                {'id': 'rune_fire', 'text': '#% to Fire Resistance'}
            ]},
        ]}
        raw = (
            "Item Class: Boots\nRarity: Rare\nStorm Stride\nExpert Greaves\n--------\n"
            "Item Level: 82\n--------\n"
            "{ Implicit Modifier — Rarity }\n12(6-15)% increased Rarity of Items found (implicit)\n--------\n"
            "+12% to Fire Resistance (rune)\n--------\n"
            "{ Prefix Modifier \"Fine\" (Tier: 4) }\n+15(10-20) to Accuracy Rating\n"
            "{ Prefix Modifier \"Flaring\" (Tier: 1) }\nAdds 10(8-12) to 20(18-24) Physical Damage to Attacks\n"
            "{ Prefix Modifier \"Vigorous\" (Tier: 2) }\n+100(90-109) to maximum Life\n"
            "{ Suffix Modifier \"of Speed\" (Tier: 1) }\n35(35-35)% increased Movement Speed\n"
            "--------\nCorrupted\n"
        )
        item = main.parse(raw)
        self.assertEqual(item['category'], 'armour.boots')
        self.assertEqual(item['category_label'], 'Boots')
        self.assertEqual(item['ilvl'], 82)
        self.assertTrue(item['corrupted'])
        by_id = {m['id']: m for m in item['mods']}
        self.assertEqual(by_id['imp_rar']['kind'], 'implicit')
        self.assertEqual(by_id['rune_fire']['kind'], 'rune')
        self.assertEqual(by_id['exp_phys']['roll'], 15)
        self.assertEqual(by_id['exp_phys']['min'], 12)
        self.assertEqual(by_id['exp_ms']['tier'], 1)
        self.assertEqual(by_id['exp_life']['tier'], 2)

    @patch('main.leagues', return_value=['Standard'])
    @patch('main.request')
    def test_auto_picks_top_priority_mods_and_category(self, req, _):
        req.side_effect = [
            {'result': ['1'], 'total': 5, 'id': 'q1'},
            {'result': [{'listing': {'indexed': '2026-12-27T21:55:00Z', 'price': {'currency': 'exalted', 'amount': 25}}}]}
        ]
        item = dict(
            name='Storm Stride', base='Expert Greaves', rarity='Rare',
            category='armour.boots', category_label='Boots', ilvl=82,
            mods=[
                dict(label='+15 to Accuracy Rating', id='acc', roll=15, min=12, kind='explicit'),
                dict(label='15% increased Stun Threshold', id='stun', roll=15, min=12, kind='explicit'),
                dict(label='35% increased Movement Speed', id='ms', roll=35, min=28, kind='explicit'),
                dict(label='+100 to maximum Life', id='life', roll=100, min=80, kind='explicit'),
                dict(label='+40% to Fire Resistance', id='fire', roll=40, min=32, kind='explicit'),
            ],
        )
        res = main.price(item, 'Standard', [], auto=True)
        self.assertEqual(set(res['bounds'].keys()), {'ms', 'life'})
        self.assertEqual(res['scope'], 'Any Boots')
        sent_q = req.call_args_list[0].args[1]['query']
        self.assertNotIn('type', sent_q)
        self.assertEqual(sent_q['filters']['type_filters']['filters']['category'], {'option': 'armour.boots'})
        self.assertEqual(len(res['listings']), 1)
        self.assertEqual(res['listings'][0]['amount'], '25')

    @patch('main.leagues', return_value=['Standard'])
    @patch('main.request')
    def test_manual_rich_options(self, req, _):
        req.side_effect = [
            {'result': ['1'], 'total': 2, 'id': 'q2'},
            {'result': [{'listing': {'price': {'currency': 'divine', 'amount': 3}}}]}
        ]
        item = dict(
            name='Grim Knot', base='Gold Ring', rarity='Rare',
            category='accessory.ring', category_label='Ring', ilvl=84,
            mods=[dict(label='+100 to maximum Life', id='life', roll=100, min=80, kind='explicit')],
        )
        opts = dict(mods=['life'], percent=90, match_base=True, use_ilvl=True, corrupted='false', status='any')
        res = main.price(item, 'Standard', opts, auto=False)
        self.assertEqual(res['bounds'], {'life': 90})
        self.assertEqual(res['scope'], 'Gold Ring')
        sent_q = req.call_args_list[0].args[1]['query']
        self.assertEqual(sent_q['type'], 'Gold Ring')
        self.assertEqual(sent_q['status'], {'option': 'any'})
        self.assertEqual(sent_q['filters']['type_filters']['filters']['ilvl'], {'min': 84})
        self.assertEqual(sent_q['filters']['misc_filters']['filters']['corrupted'], {'option': 'false'})

    def test_currency_icon_attachment(self):
        try:
            main.register_icon_url('exalted', '/gen/image/exalted.png')
            c = main.coin('exalted')
            self.assertEqual(c['icon'], 'https://web.poecdn.com/gen/image/exalted.png')
            c2 = main.coin('exalted-orb')
            self.assertEqual(c2['icon'], 'https://web.poecdn.com/gen/image/exalted.png')
        finally:
            main.ICON_URLS.clear()
            main.ICON_FILES.clear()
            main.ICON_DATA.clear()

    @patch('main.leagues', return_value=['Standard'])
    @patch('main.request')
    def test_listing_item_details(self, req, _):
        req.side_effect = [
            {'result': ['1'], 'total': 1, 'id': 'q3'},
            {'result': [{
                'listing': {'indexed': '2026-12-27T21:55:00Z', 'price': {'currency': 'divine', 'amount': 2}},
                'item': {
                    'name': 'Kraken Jack',
                    'baseType': 'Abyssal Cuirass',
                    'ilvl': 82,
                    'corrupted': True,
                    'properties': [{'name': 'Armour', 'values': [['1100', 1]]}],
                    'implicitMods': ['+20 to [Spirit]'],
                    'explicitMods': [
                        {'description': '15% increased [ItemRarity|Rarity of Items] found', 'mods': [{'tier': 'S1'}]},
                        {'description': 'Gain 5 Life per Enemy Hit with [Attack|Attacks]', 'mods': [{'tier': 'P4'}]},
                    ],
                }
            }]}
        ]
        item = dict(name='Test', base='Abyssal Cuirass', rarity='Rare', mods=[])
        res = main.price(item, 'Standard', [], auto=True)
        l = res['listings'][0]
        self.assertEqual(l['item_name'], 'Kraken Jack')
        self.assertEqual(l['base'], 'Abyssal Cuirass')
        self.assertEqual(l['ilvl'], 82)
        self.assertTrue(l['corrupted'])
        self.assertEqual(l['props'], ['Armour: 1100'])
        self.assertEqual(l['implicits'], ['+20 to Spirit'])
        self.assertEqual(l['explicits'], [
            '[S1] 15% increased Rarity of Items found',
            '[P4] Gain 5 Life per Enemy Hit with Attacks',
        ])

    def test_unload_fast_and_idle(self):
        import asyncio
        import sys
        import types

        async def run_lifecycle():
            p = main.Plugin()
            fake_decky = types.SimpleNamespace(emit=lambda *a, **k: asyncio.sleep(0))
            with patch.dict(sys.modules, {'decky': fake_decky}), \
                 patch('main.poe2_running', return_value=False), \
                 patch('main.Hotkey') as hk, \
                 patch('main.prefetch_common_icons'):
                main.ICON_DATA['chaos'] = 'data:image/png;base64,AA=='
                try:
                    await p._main()
                    await asyncio.sleep(0.05)
                    self.assertIsNone(p.monitor)
                    hk.assert_not_called()
                    t0 = main.time.monotonic()
                    await p._unload()
                    elapsed = main.time.monotonic() - t0
                    self.assertLess(elapsed, 0.5)
                    self.assertIsNone(p.watcher)
                finally:
                    main.ICON_DATA.clear()
                    main._shutting_down = False

        asyncio.run(run_lifecycle())





STATS_FIXTURE = {'result': [
    {'id': 'explicit', 'entries': [
        {'id': 'explicit.stat_3372524247', 'text': '#% to Fire Resistance'},
        {'id': 'explicit.stat_4220027924', 'text': '#% to Cold Resistance'},
        {'id': 'explicit.stat_1671376347', 'text': '#% to Lightning Resistance'},
        {'id': 'explicit.stat_4277795662', 'text': '#% to Cold and Lightning Resistances'},
        {'id': 'explicit.stat_2923486259', 'text': '#% to Chaos Resistance'},
        {'id': 'explicit.stat_4080418644', 'text': '# to Strength'},
        {'id': 'explicit.stat_3261801346', 'text': '# to Dexterity'},
        {'id': 'explicit.stat_1379411836', 'text': '# to all Attributes'},
        {'id': 'explicit.stat_3299347043', 'text': '# to maximum Life'},
        {'id': 'explicit.stat_life2', 'text': '#% increased Movement Speed'},
    ]},
    {'id': 'implicit', 'entries': []},
]}

GLOVES = (
    "Item Class: Gloves\nRarity: Rare\nDoom Grip\nVaal Gauntlets\n--------\n"
    "Quality: +5% (augmented)\nArmour: 120\nEvasion Rating: 110\n--------\n"
    "Item Level: 80\n--------\nSockets: S\n--------\n"
    "+25% to Fire Resistance\n+30% to Cold and Lightning Resistances\n+15% to Chaos Resistance\n"
    "+20 to Strength\n+15 to all Attributes\n+80 to maximum Life\n--------\nCorrupted\n"
)

BOW = (
    "Item Class: Bows\nRarity: Rare\nDoom Bow\nExpert Dualstring Bow\n--------\n"
    "Quality: +0%\nPhysical Damage: 50-100\nElemental Damage: 10-20, 5-30\n"
    "Critical Hit Chance: 5.00%\nAttacks per Second: 1.20\n--------\nItem Level: 80\n"
)


def trade_reply():
    return [
        {'result': ['1'], 'total': 1, 'id': 'q'},
        {'result': [{'listing': {'price': {'currency': 'exalted', 'amount': 5}}}]},
    ]


class FeedbackTests(_NoLiveItems):
    def parse(self, raw):
        with patch('main.request', return_value=STATS_FIXTURE):
            return main.parse(raw)

    def extras(self, item):
        return {e['id']: e for e in item.get('extras', [])}

    def search(self, raw, selected, auto):
        with patch('main.request', return_value=STATS_FIXTURE):
            item = main.parse(raw)
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            res = main.price(item, 'Standard', selected, auto=auto)
        return res, req.call_args_list[0].args[1]['query']

    def test_pseudo_totals(self):
        ex = self.extras(self.parse(GLOVES))
        # 25 fire + 30 cold + 30 lightning = 85
        self.assertEqual(ex['pseudo.pseudo_total_elemental_resistance']['roll'], 85)
        self.assertTrue(ex['pseudo.pseudo_total_elemental_resistance']['default'])
        # + chaos 15
        self.assertEqual(ex['pseudo.pseudo_total_resistance']['roll'], 100)
        # 20 str + 15 to all attributes x3 = 65
        self.assertEqual(ex['pseudo.pseudo_total_attributes']['roll'], 65)
        # 80 life + 2 x (20 + 15) strength
        self.assertEqual(ex['pseudo.pseudo_total_life']['roll'], 150)
        self.assertFalse(ex['pseudo.pseudo_total_life']['default'])

    def test_single_resistance_uses_pseudo_on_rares(self):
        item = self.parse("Item Class: Rings\nRarity: Rare\nA\nGold Ring\n--------\n+25% to Fire Resistance\n")
        ex = self.extras(item)
        self.assertEqual(ex['pseudo.pseudo_total_elemental_resistance']['roll'], 25)
        magic = self.parse("Item Class: Rings\nRarity: Magic\nGold Ring of the Whelpling\n--------\n+25% to Fire Resistance\n")
        self.assertIn('pseudo.pseudo_total_elemental_resistance', self.extras(magic))
        attr = self.parse("Item Class: Rings\nRarity: Rare\nA\nGold Ring\n--------\n+25 to Strength\n")
        self.assertEqual(self.extras(attr)['pseudo.pseudo_total_attributes']['roll'], 25)

    def test_single_resistance_has_no_pseudo_on_uniques(self):
        item = self.parse("Item Class: Amulets\nRarity: Unique\nX\nGold Amulet\n--------\n+25% to Fire Resistance\n")
        self.assertNotIn('pseudo.pseudo_total_elemental_resistance', self.extras(item))

    def test_minion_resistance_is_not_counted(self):
        self.assertIsNone(main.resistance_source('Minions have +10% to all Elemental Resistances'))
        self.assertIsNone(main.resistance_source('+2% to Maximum Fire Resistance'))

    def test_armour_defences_and_potential_quality(self):
        item = self.parse(GLOVES)
        ex = self.extras(item)
        self.assertEqual(ex['equipment.ar']['current'], 120)
        # corrupted item cannot gain quality
        self.assertEqual(ex['equipment.ar']['potential'], 120)
        self.assertFalse(item['quality_potential'])
        clean = self.parse(GLOVES.replace("--------\nCorrupted\n", "") + "")
        ex = self.extras(clean)
        # 120 at 5% -> 120 / 1.05 * 1.2 = 137.1
        self.assertEqual(ex['equipment.ar']['potential'], 137)
        self.assertEqual(ex['equipment.ev']['potential'], 125)
        self.assertTrue(clean['quality_potential'])
        self.assertEqual(clean['sockets'], 1)
        self.assertEqual(clean['potential_sockets'], 1)

    def test_weapon_dps(self):
        item = self.parse(BOW)
        ex = self.extras(item)
        self.assertEqual(ex['equipment.pdps']['current'], 90)
        self.assertEqual(ex['equipment.edps']['current'], 39)
        self.assertEqual(ex['equipment.dps']['current'], 129)
        # physical scales with quality: floor(75 * 1.2) * 1.2 = 108
        self.assertEqual(ex['equipment.pdps']['potential'], 108)
        self.assertEqual(ex['equipment.edps']['potential'], 39)
        self.assertEqual(ex['equipment.dps']['potential'], 147)
        self.assertEqual(item['sockets'], 0)
        self.assertEqual(item['potential_sockets'], 2)

    def test_auto_query_uses_pseudos_and_equipment_filters(self):
        raw = GLOVES.replace("--------\nCorrupted\n", "")
        res, q = self.search(raw, [], True)
        ids = [f['id'] for f in q['stats'][0]['filters']]
        self.assertIn('pseudo.pseudo_total_elemental_resistance', ids)
        self.assertIn('pseudo.pseudo_total_attributes', ids)
        self.assertNotIn('explicit.stat_3372524247', ids)
        self.assertNotIn('explicit.stat_4080418644', ids)
        eq = q['filters']['equipment_filters']['filters']
        self.assertEqual(eq['ar'], {'min': 109})
        self.assertEqual(eq['ev'], {'min': 100})
        self.assertNotIn('rune_sockets', eq)

    def test_manual_individual_mods_and_current_quality(self):
        raw = GLOVES.replace("--------\nCorrupted\n", "")
        opts = dict(mods=['explicit.stat_3372524247'], props={}, pseudo=False,
                    potential_quality=False, potential_sockets=False, percent=100)
        res, q = self.search(raw, opts, False)
        self.assertEqual(q['stats'][0]['filters'], [{'id': 'explicit.stat_3372524247', 'value': {'min': 25}}])
        self.assertNotIn('equipment_filters', q['filters'])

    def test_manual_potential_sockets_and_custom_property_min(self):
        opts = dict(mods=[], props={'equipment.dps': 120, 'equipment.rune_sockets': 2},
                    potential_quality=True, potential_sockets=True, percent=80)
        res, q = self.search(BOW, opts, False)
        eq = q['filters']['equipment_filters']['filters']
        self.assertEqual(eq['dps'], {'min': 120})
        self.assertEqual(eq['rune_sockets'], {'min': 2})
        self.assertEqual(q['stats'][0]['filters'], [])

    def test_panel_manual_keeps_explicitly_picked_resistance(self):
        raw = GLOVES.replace("--------\nCorrupted\n", "")
        res, q = self.search(raw, ['explicit.stat_3372524247'], False)
        ids = [f['id'] for f in q['stats'][0]['filters']]
        self.assertIn('explicit.stat_3372524247', ids)
        self.assertNotIn('pseudo.pseudo_total_elemental_resistance', ids)


class IdleMemoryTests(unittest.TestCase):
    def test_release_after_idle(self):
        main.cache[('u', 'null')] = (1e18, {'result': []})
        main.ICON_DATA['x'] = 'data:'
        try:
            main.touch_activity()
            self.assertFalse(main.release_idle_memory())
            self.assertTrue(main.cache)
            self.assertTrue(main.release_idle_memory(main.time.monotonic() + main.IDLE_RELEASE_SECONDS + 1))
            self.assertEqual(main.cache, {})
            self.assertEqual(main.ICON_DATA, {})
        finally:
            main.cache.clear()
            main.ICON_DATA.clear()
            main.touch_activity()


RANGE_STATS = {'result': [
    {'id': 'explicit', 'entries': [
        {'id': 'explicit.lightning', 'text': 'Adds # to # Lightning Damage to Attacks'},
        {'id': 'explicit.life', 'text': '# to maximum Life'},
    ]},
]}

RANGE_ITEM = (
    "Item Class: Gloves\nRarity: Rare\nStorm Grip\nVaal Gauntlets\n--------\n"
    "Adds 6(1-6) to 222(180-230) Lightning Damage to Attacks\n+98 to maximum Life\n"
)


class RangeModTests(unittest.TestCase):
    def parse(self):
        with patch('main.request', return_value=RANGE_STATS):
            return main.parse(RANGE_ITEM)

    def test_two_value_mod_keeps_ends_and_average(self):
        mods = {m['id']: m for m in self.parse()['mods']}
        light = mods['explicit.lightning']
        self.assertEqual((light['lo'], light['hi']), (6, 222))
        self.assertEqual(light['roll'], 114)  # trade stores (6 + 222) / 2
        self.assertEqual(light['min'], 91)    # old single value: floor(114 * 80%)
        self.assertNotIn('lo', mods['explicit.life'])

    def test_default_display_and_query(self):
        self.assertEqual(main.scaled_range(6, 222, 80), (5, 178))
        self.assertEqual(main.range_query_min(6, 222, 80), 91)
        # Query min never exceeds the average of the shown range.
        for pct in range(5, 101, 5):
            a, b = main.scaled_range(6, 222, pct)
            q = main.range_query_min(6, 222, pct)
            self.assertLessEqual(q, (a + b) / 2)
            self.assertLessEqual(a, b)

    def test_scaling_steps_are_proportional(self):
        self.assertEqual(main.scaled_range(6, 222, 75), (5, 167))
        self.assertEqual(main.scaled_range(6, 222, 100), (6, 222))
        self.assertIsNone(main.range_query_min(6, 222, 0))
        self.assertIsNone(main.range_query_min(6, 222, None))

    def test_scale_recovery_prefers_percent(self):
        self.assertEqual(main.range_scale_for_min(6, 222, 91, 80), 80)
        self.assertIsNone(main.range_scale_for_min(6, 222, None, 80))

    def test_backend_default_bounds_use_shown_range(self):
        item = self.parse()
        light = next(m for m in item['mods'] if m['id'] == 'explicit.lightning')
        steps = list(main.plans(item, ['explicit.lightning'], False))
        self.assertEqual(steps[0][1]['explicit.lightning'], main.range_query_min(light['lo'], light['hi'], 80))
        steps = list(main.plans(item, {'mods': ['explicit.lightning'], 'percent': 60}, False))
        self.assertEqual(steps[0][1]['explicit.lightning'], main.range_query_min(6, 222, 60))

    def test_details_show_range(self):
        item = self.parse()
        light = next(m for m in item['mods'] if m['id'] == 'explicit.lightning')
        self.assertEqual(main.format_mod_bound(light, 91), 'Adds 6 to 222 Lightning Damage to Attacks · min 5 to 178 (avg ≥ 91)')
        life = next(m for m in item['mods'] if m['id'] == 'explicit.life')
        self.assertEqual(main.format_mod_bound(life, 78), 'Min +78 to maximum Life')


class HotkeyToggleTests(unittest.TestCase):
    def test_hotkey_closes_open_overlay(self):
        for hit in ('item', 'rune'):
            self.assertEqual(main.hotkey_action(hit, True, True), 'close')
            self.assertEqual(main.hotkey_action(hit, True, False), 'close')

    def test_hotkey_scans_only_when_closed_and_focused(self):
        self.assertEqual(main.hotkey_action('item', False, True), 'item')
        self.assertEqual(main.hotkey_action('rune', False, True), 'rune')
        self.assertIsNone(main.hotkey_action('item', False, False))
        self.assertIsNone(main.hotkey_action(None, True, True))

    def test_overlay_open_sources(self):
        p = main.Plugin()
        self.assertFalse(main.overlay_open(p))
        p.modal_open = True
        self.assertTrue(main.overlay_open(p))
        p.modal_open = False
        p.panel = object()
        self.assertTrue(main.overlay_open(p))

    def test_set_overlay_open(self):
        import asyncio
        p = main.Plugin()
        self.assertTrue(asyncio.run(p.set_overlay_open(True)))
        self.assertTrue(main.overlay_open(p))
        self.assertFalse(asyncio.run(p.set_overlay_open(False)))
        self.assertFalse(main.overlay_open(p))


def _overview(primary='divine', rates=None, items=(), lines=()):
    return {'core': {'primary': primary, 'rates': rates if rates is not None else {'exalted': 400, 'chaos': 20}},
            'items': [{'id': i, 'name': n} for i, n in items], 'lines': list(lines)}


class SocketablePriceTests(_NoLiveItems):
    RUNE = "Item Class: Augment\nRarity: Currency\nLesser Iron Rune\n--------\nStack Size: 1/10\n--------\n"

    def test_rune_parsed_as_socketable_currency(self):
        item = main.parse(self.RUNE)
        self.assertEqual(item['rarity'], 'Currency')
        self.assertTrue(item['socketable'])
        self.assertEqual(item['name'], 'Lesser Iron Rune')
        normal = main.parse(self.RUNE.replace('Rarity: Currency', 'Rarity: Normal'))
        self.assertEqual(normal['rarity'], 'Currency')

    def test_rune_uses_ninja_runes_category(self):
        calls = []
        def fake(url, body=None, ttl=300):
            calls.append(url)
            if 'type=Currency' in url:
                return _overview(items=[('exalted', 'Exalted Orb')])
            if 'type=Runes' in url:
                return _overview(items=[('lesser-iron-rune', 'Lesser Iron Rune')],
                                 lines=[{'id': 'lesser-iron-rune', 'primaryValue': 0.005}])
            raise AssertionError(url)
        with patch('main.request', side_effect=fake), patch('main.leagues', return_value=['Standard']):
            res = main.price(main.parse(self.RUNE), 'Standard', [])
        self.assertEqual(res['source'], 'poe.ninja · per unit')
        amounts = {q['name']: q['amount'] for q in res['quotes']}
        self.assertEqual(amounts['Exalted'], '2')
        self.assertTrue(any('type=Runes' in u for u in calls))
        self.assertFalse(any('search/' in u for u in calls))

    def test_soul_core_found_in_soulcores_category(self):
        def fake(url, body=None, ttl=300):
            if 'type=SoulCores' in url:
                return _overview(items=[('soul-core-of-tacati', 'Soul Core of Tacati')],
                                 lines=[{'id': 'soul-core-of-tacati', 'primaryValue': 0.5}])
            return _overview(items=[])
        raw = "Item Class: Augment\nRarity: Currency\nSoul Core of Tacati\n--------\nStack Size: 1/10\n"
        with patch('main.request', side_effect=fake), patch('main.leagues', return_value=['Standard']):
            res = main.price(main.parse(raw), 'Standard', [])
        self.assertEqual({q['name']: q['amount'] for q in res['quotes']}['Exalted'], '200')

    def test_rune_falls_back_to_trade_by_name(self):
        bodies = []
        def fake(url, body=None, ttl=300):
            if 'poe.ninja' in url:
                return _overview(items=[])
            if 'search/poe2/' in url:
                bodies.append(body)
                return {'id': 'q', 'result': ['a', 'b'], 'total': 2}
            if 'fetch/' in url:
                return {'result': [{'listing': {'price': {'amount': 3, 'currency': 'exalted'}}},
                                   {'listing': {'price': {'amount': 5, 'currency': 'exalted'}}}]}
            raise AssertionError(url)
        with patch('main.request', side_effect=fake), patch('main.leagues', return_value=['Standard']):
            res = main.price(main.parse(self.RUNE), 'Standard', [])
        self.assertEqual(bodies[0]['query']['type'], 'Lesser Iron Rune')
        self.assertEqual(res['quotes'][0]['amount'], '4')

    def test_plain_currency_unchanged(self):
        calls = []
        def fake(url, body=None, ttl=300):
            calls.append(url)
            return _overview(items=[('chaos', 'Chaos Orb')])
        with patch('main.request', side_effect=fake), patch('main.leagues', return_value=['Standard']):
            res = main.price(main.parse('Item Class: Stackable Currency\nRarity: Currency\nChaos Orb\n--------\nStack Size: 1/20\n'), 'Standard', [])
        self.assertEqual(len(calls), 1)
        self.assertIn('type=Currency', calls[0])
        self.assertEqual(res['source'], 'poe.ninja · per unit')


class UiDismissTests(unittest.TestCase):
    def plugin(self):
        return main.Plugin()

    def test_warning_panel_counts_as_visible(self):
        p = self.plugin()
        p.panel = object()  # e.g. "No item copied" notice drawn by the backend
        self.assertTrue(main.ui_active(p))
        self.assertEqual(main.hotkey_action('item', main.ui_active(p), True), 'close')
        self.assertEqual(main.hotkey_action('rune', main.ui_active(p), True), 'close')

    def test_loading_check_counts_as_visible(self):
        p = self.plugin()
        self.assertFalse(main.ui_active(p))
        gen = p.begin_busy()
        self.assertTrue(main.ui_busy(p))
        self.assertEqual(main.hotkey_action('item', main.ui_active(p), True), 'close')
        p.dismiss()
        self.assertFalse(main.ui_active(p))
        self.assertFalse(main.ui_current(p, gen))

    def test_busy_times_out(self):
        p = self.plugin()
        p.begin_busy()
        self.assertFalse(main.ui_busy(p, time.monotonic() + main.UI_BUSY_TIMEOUT + 1))

    def test_late_results_after_dismiss_are_dropped(self):
        import asyncio
        p = self.plugin()
        gen = p.begin_busy()
        p.dismiss()
        shown = []
        p.display = lambda *a, **k: shown.append(a)
        asyncio.run(p.show('ExileDeck', 'No item copied.', gen))
        asyncio.run(p.show_quote({'name': 'Chaos Orb'}, {}, 'League', gen))
        asyncio.run(p.rewards(p.serial, [], 'League', gen))
        self.assertEqual(shown, [])
        self.assertFalse(asyncio.run(p.ui_is_current(gen)))
        self.assertTrue(asyncio.run(p.ui_is_current(p.ui_generation)))
        self.assertTrue(asyncio.run(p.ui_is_current(None)))

    def test_results_of_current_generation_show_and_end_loading(self):
        import asyncio
        p = self.plugin()
        gen = p.begin_busy()
        shown = []
        p.display = lambda *a, **k: shown.append(a)
        asyncio.run(p.show('ExileDeck', 'No item copied.', gen))
        self.assertEqual(len(shown), 1)
        self.assertFalse(main.ui_busy(p))

    def test_frontend_busy_reports(self):
        import asyncio
        p = self.plugin()
        asyncio.run(p.set_ui_busy(True, p.ui_generation))
        self.assertTrue(main.ui_busy(p))
        asyncio.run(p.set_ui_busy(False, p.ui_generation))
        self.assertFalse(main.ui_busy(p))
        gen = p.ui_generation
        p.dismiss()
        asyncio.run(p.set_ui_busy(True, gen))  # stale report from a dismissed check
        self.assertFalse(main.ui_busy(p))

    def test_old_completion_does_not_clear_newer_loading(self):
        p = self.plugin()
        old = p.begin_busy()
        p.dismiss()
        new = p.begin_busy()
        p.end_busy(old)
        self.assertTrue(main.ui_busy(p))
        p.end_busy(new)
        self.assertFalse(main.ui_busy(p))

    def test_duplicate_edge_after_dismiss_is_swallowed(self):
        now = 100.0
        self.assertIsNone(main.hotkey_guarded('item', now - 0.1, now))
        self.assertIsNone(main.hotkey_guarded('rune', now - 0.1, now))
        self.assertEqual(main.hotkey_guarded('item', now - 1.0, now), 'item')
        self.assertEqual(main.hotkey_guarded('close', now - 0.1, now), 'close')
        self.assertEqual(main.hotkey_guarded('item', None, now), 'item')

    def test_nothing_visible_starts_check(self):
        p = self.plugin()
        self.assertFalse(main.ui_active(p))
        self.assertEqual(main.hotkey_action('item', main.ui_active(p), True), 'item')
        self.assertEqual(main.hotkey_action('rune', main.ui_active(p), True), 'rune')
        self.assertIsNone(main.hotkey_action('item', main.ui_active(p), False))

    def test_dismiss_closes_modal_and_panel(self):
        p = self.plugin()
        p.modal_open = True
        p.panel = types.SimpleNamespace(close=lambda: None)
        p.dismiss()
        self.assertFalse(p.modal_open)
        self.assertIsNone(p.panel)
        self.assertFalse(main.ui_active(p))


STATS = {'result': [
    {'id': 'explicit', 'entries': [
        {'id': 'es_inc', 'text': '#% increased Energy Shield'},
        {'id': 'light_res', 'text': '#% to Lightning Resistance'},
        {'id': 'max_light', 'text': '#% to Maximum Lightning Resistance'},
        {'id': 'mana_regen', 'text': '#% increased Mana Regeneration Rate'},
        {'id': 'mana_regen_stat', 'text': '#% increased Mana Regeneration Rate while stationary'},
        {'id': 'str', 'text': '# to Strength'},
        {'id': 'int', 'text': '# to Intelligence'},
        {'id': 'adds', 'text': 'Adds # to # Lightning Damage'},
    ]},
    {'id': 'implicit', 'entries': [{'id': 'charm', 'text': 'Has # Charm Slots'}]},
]}

UNIQUE = '''Item Class: Foci
Rarity: Unique
The Eternal Spark
Crystal Focus
--------
Energy Shield: 44 (augmented)
--------
Item Level: 81
--------
{ Unique Modifier }
56(50-70)% increased Energy Shield
{ Unique Modifier }
40% increased Mana Regeneration Rate while stationary
{ Unique Modifier }
+26(20-30)% to Lightning Resistance
{ Unique Modifier }
+5% to Maximum Lightning Resistance
{ Unique Modifier }
40% increased Mana Regeneration Rate
'''


class V13Tests(_NoLiveItems):
    @patch('main.request', return_value=STATS)
    def test_unique_roll_ranges_hide_fixed(self, req):
        item = main.parse(UNIQUE)
        labels = [m['label'] for m in item['mods']]
        self.assertEqual(labels, ['56% increased Energy Shield', '+26% to Lightning Resistance'])
        self.assertEqual(item['mods'][0]['range_text'], '56 (50–70)')
        self.assertEqual((item['mods'][1]['roll_lo'], item['mods'][1]['roll_hi']), (20, 30))
        # 26 is 60% of the way from 20 to 30; 80% of that position -> 20 + 4.8
        self.assertEqual(item['mods'][1]['min'], 24)
        self.assertTrue(item['advanced'])

    @patch('main.request', return_value=STATS)
    def test_unique_without_advanced_text_keeps_mods(self, req):
        item = main.parse(UNIQUE.replace('(50-70)', '').replace('(20-30)', ''))
        self.assertEqual(len(item['mods']), 5)
        self.assertNotIn('advanced', item)

    def test_unique_range_min_positions(self):
        self.assertEqual(main.unique_range_min(35, 20, 40, 80), 32)
        self.assertEqual(main.unique_range_min(20, 20, 40, 80), 20)
        self.assertIsNone(main.unique_range_min(35, 20, 40, 0))
        self.assertEqual(main.unique_range_min(40, 50, 40, 100), 40)

    @patch('main.leagues', return_value=['Standard'])
    @patch('main.request', return_value=STATS)
    def test_unique_auto_includes_variable_mods(self, req, _):
        item = main.parse(UNIQUE)
        status, bounds, match, opts = next(main.plans(item, [], True))
        self.assertIn('light_res', bounds)
        self.assertEqual(bounds['light_res'], 24)

    def test_unidentified_matching(self):
        items = {'result': [{'entries': [
            {'type': 'Gold Ring', 'name': 'Andvarius', 'flags': {'unique': True}},
            {'type': 'Gold Ring', 'name': "Ventor's Gamble", 'flags': {'unique': True}},
            {'type': 'Gold Ring'},
            {'type': 'Unset Ring', 'name': 'Bursting Decay', 'flags': {'unique': True}},
        ]}]}
        with patch('main.request', return_value=items):
            self.assertEqual(main.unique_candidates('Gold Ring'), ['Andvarius', "Ventor's Gamble"])
            self.assertEqual(main.unique_candidates('Unset Ring'), ['Bursting Decay'])
            self.assertEqual(main.unique_candidates('Iron Ring'), [])

    @patch('main.leagues', return_value=['Standard'])
    def test_unidentified_multiple_asks_to_choose(self, _):
        item = main.parse('Item Class: Rings\nRarity: Unique\nGold Ring\n--------\nUnidentified')
        with patch('main.unique_candidates', return_value=['Andvarius', "Ventor's Gamble"]):
            res = main.price(item, 'Standard', [], auto=True)
        self.assertEqual(res['choose'], ['Andvarius', "Ventor's Gamble"])

    @patch('main.leagues', return_value=['Standard'])
    def test_unidentified_single_is_auto_picked(self, _):
        item = main.parse('Rarity: Unique\nUnset Ring\n--------\nUnidentified')
        seen = {}
        def fake_rows(it, league, status, bounds, opts=None):
            seen['name'] = it['name']
            return dict(total='1', sample=1, quotes=[], rows=['1 divine'], listings=[])
        with patch('main.unique_candidates', return_value=['Bursting Decay']), patch('main.trade_rows', side_effect=fake_rows):
            res = main.price(item, 'Standard', [], auto=True)
        self.assertEqual(seen['name'], 'Bursting Decay')
        self.assertIn('Unidentified · priced as Bursting Decay', res['details'])

    @patch('main.leagues', return_value=['Standard'])
    def test_unidentified_choice_must_match_base(self, _):
        item = main.parse('Rarity: Unique\nGold Ring\n--------\nUnidentified')
        with patch('main.unique_candidates', return_value=['Andvarius', "Ventor's Gamble"]):
            res = main.price(item, 'Standard', {'unique': 'Headhunter'}, auto=True)
        self.assertEqual(res['choose'], ['Andvarius', "Ventor's Gamble"])

    def test_stack_size(self):
        item = main.parse('Item Class: Stackable Currency\nRarity: Currency\nExalted Orb\n--------\nStack Size: 1,200/5,000\n')
        self.assertEqual((item['stack'], item['stack_max']), (1200, 5000))
        res = dict(source='poe.ninja · per unit', quotes=[dict(name='Divine', amount='0.5')])
        main.add_stack_value(res, dict(stack=7, stack_max=20))
        self.assertEqual(res['stack']['rows'][0]['have'], '3.5')
        self.assertEqual(res['stack']['rows'][0]['full'], '10')
        res2 = dict(source='Trade · lowest listings · median', quotes=[dict(name='Divine', amount='0.5')])
        main.add_stack_value(res2, dict(stack=7, stack_max=20))
        self.assertNotIn('stack', res2)

    def test_property_values(self):
        shield = main.parse('Item Class: Shields\nRarity: Normal\nPolished Targe\n--------\nBlock chance: 25%\nArmour: 71\n--------\nItem Level: 54\n')
        self.assertIn(('equipment.block', 25), [(e['id'], e['roll']) for e in shield['extras']])
        bow = main.parse('Item Class: Bows\nRarity: Rare\nX\nDualstring Bow\n--------\nPhysical Damage: 20-40\nCritical Hit Chance: 5.00%\nAttacks per Second: 1.20\n--------\nItem Level: 54\n')
        got = {e['id']: e['roll'] for e in bow['extras']}
        self.assertEqual(got['equipment.crit'], 5)
        self.assertEqual(got['equipment.aps'], 1.2)
        sceptre = main.parse('Item Class: Sceptres\nRarity: Rare\nX\nShrine Sceptre\n--------\nSpirit: 152 (augmented)\n--------\nItem Level: 72\n')
        self.assertIn('equipment.spirit', [e['id'] for e in sceptre['extras']])
        armour = main.parse('Item Class: Body Armours\nRarity: Rare\nX\nRusted Cuirass\n--------\nRunic Ward: 40\nArmour: 71\n--------\nItem Level: 72\n')
        self.assertIn('equipment.ward', [e['id'] for e in armour['extras']])
        self.assertFalse(any(e['default'] for e in bow['extras'] if e['id'] in ('equipment.crit', 'equipment.aps')))

    def test_split_shield_classes(self):
        cases = (
            ('Shields', 'Polished Targe', 'armour.shield', 'Shield'),
            ('Tower Shields', 'Tawhoan Tower Shield', 'armour.towershield', 'Tower Shield'),
            ('Crest Shields', 'Crest Shield', 'armour.crestshield', 'Crest Shield'),
            ('Targes', 'Polished Targe', 'armour.targe', 'Targe'),
        )
        stats = {'explicit': [{'id': 'life', 'text': '# to maximum Life'}]}
        for cls, base, category, label in cases:
            with self.subTest(cls=cls), patch('main.load_stats', return_value=stats):
                item = main.parse(f'Item Class: {cls}\nRarity: Rare\nGale Mark\n{base}\n--------\n'
                                  'Block chance: 25%\nArmour: 71\nEvasion Rating: 64\nEnergy Shield: 30\n'
                                  '--------\nItem Level: 80\n--------\n+74 to maximum Life\n')
                self.assertEqual((item['category'], item['category_label']), (category, label))
                got = {e['id']: e['roll'] for e in item['extras']}
                for key, value in (('ar', 71), ('ev', 64), ('es', 30), ('block', 25), ('sockets', 0)):
                    self.assertEqual(got[main.EQUIP_IDS[key]], value)
                self.assertEqual(item['potential_sockets'], 1)
                _, bounds, _, opts = next(main.plans(item, [m['id'] for m in item['mods']], True))
                with patch('main.request', return_value={'result': []}) as req:
                    main.trade_rows(item, 'Standard', 'available', bounds, opts)
                q = req.call_args[0][1]['query']
                self.assertNotIn('type', q)
                self.assertEqual(q['filters']['type_filters']['filters']['category'], {'option': category})
                self.assertIn('ar', q['filters']['equipment_filters']['filters'])

    def test_talismans_and_singular_tablet(self):
        talisman = main.parse('Item Class: Talismans\nRarity: Normal\nSpiny Talisman\n--------\n'
                              'Physical Damage: 60-99\nCritical Hit Chance: 15.95%\nAttacks per Second: 1.25\n'
                              '--------\nItem Level: 81\n')
        self.assertEqual((talisman['category'], talisman['category_label']), ('weapon.talisman', 'Talisman'))
        got = {e['id']: e['roll'] for e in talisman['extras']}
        self.assertAlmostEqual(got['equipment.dps'], 99.3)
        self.assertEqual(got['equipment.crit'], 15.95)
        self.assertEqual(got['equipment.aps'], 1.25)
        for cls in ('Tablet', 'Tablets'):
            with self.subTest(cls=cls):
                item = main.parse(f'Item Class: {cls}\nRarity: Normal\nDelirium Precursor Tablet\n--------\nItem Level: 84\n')
                self.assertEqual((item['category'], item['category_label']), ('map.tablet', 'Tablet'))
        buckler = main.parse('Item Class: Bucklers\nRarity: Normal\nWooden Buckler\n--------\nBlock chance: 30%\n')
        self.assertIn('equipment.block', [e['id'] for e in buckler['extras']])
        focus = main.parse('Item Class: Foci\nRarity: Normal\nWooden Focus\n--------\nEnergy Shield: 30\nBlock chance: 30%\n')
        self.assertNotIn('equipment.block', [e['id'] for e in focus['extras']])

    def test_price_fix_detection(self):
        self.assertFalse(main.likely_price_fixed([('exalted', 1)] * 3))
        self.assertFalse(main.likely_price_fixed([('exalted', 1), ('divine', 2), ('chaos', 3), ('aug', 5)]))
        self.assertTrue(main.likely_price_fixed([('mirror', 1), ('vaal', 3), ('alch', 2), ('exalted', 1), ('gcp', 4)]))
        self.assertFalse(main.likely_price_fixed([('regal', 40), ('exalted', 1), ('divine', 1), ('chaos', 2)]))

    def test_seller_grouping(self):
        def entry(seller, amount, cur='exalted'):
            return {'listing': {'price': {'amount': amount, 'currency': cur}, 'account': {'name': seller}}, 'item': {}}
        fetched = {'result': [entry('a', 1), entry('a', 1), entry('b', 1), entry('a', 2)]}
        search = {'result': ['1', '2', '3', '4'], 'id': 'q', 'total': 4}
        item = dict(name='Gold Ring', base='Gold Ring', rarity='Normal', mods=[])
        with patch('main.request', side_effect=[search, fetched]):
            rows = main.trade_rows(item, 'Standard', 'available', {})['listings']
        self.assertEqual([(r['amount'], r.get('count', 1)) for r in rows], [('1', 2), ('1', 1), ('2', 1)])
        self.assertFalse(any('_seller' in r for r in rows))

WAYSTONE = '''Item Class: Waystones
Rarity: Rare
Twisted Vector
Waystone (Tier 14)
--------
Monster Level: 78
Revives Available: 2 (augmented)
Item Rarity: +52% (augmented)
Pack Size: +9% (augmented)
--------
Item Level: 82
--------
{ Prefix Modifier "Tough" (Tier: 1) }
20(20-25)% more Monster Life
{ Prefix Modifier "Fleeting" (Tier: 1) }
Monsters have 10(10-15)% increased Attack, Cast and Movement Speed
{ Suffix Modifier "of Erosion" (Tier: 1) }
Players are periodically Cursed with Elemental Weakness — Unscalable Value
{ Suffix Modifier "of Exposure" (Tier: 1) }
-12(-15--10)% maximum Player Resistances
--------
Can be used in a Map Device, allowing you to enter a Map. Waystones can only be used once.
'''


class WaystoneTests(unittest.TestCase):
    def test_detect_and_mods(self):
        self.assertTrue(main.is_waystone(WAYSTONE))
        self.assertFalse(main.is_waystone('Rarity: Rare\nX\nGold Ring'))
        self.assertEqual(len(main.waystone_mods(WAYSTONE)), 4)

    def test_danger_matching(self):
        res = main.waystone_check(WAYSTONE)
        self.assertEqual([(d['index'], d['id'], d['level']) for d in res['dangers']],
                         [(1, 'speed', 'warning'), (2, 'ele_weakness', 'warning'), (3, 'max_res', 'warning')])
        res = main.waystone_check(WAYSTONE, ['speed', 'max_res'])
        self.assertEqual([d['id'] for d in res['dangers']], ['ele_weakness'])

    def test_locate_mods(self):
        mods = main.waystone_mods(WAYSTONE)
        lines = [
            dict(text='Monster Level: 78', box=[.40, .30, .50, .32]),
            dict(text='Players are periodically Cursed with Elemental Weakness', box=[.35, .56, .58, .58]),
            dict(text='-12% maximum Player Resistances', box=[.35, .59, .52, .61]),
        ]
        loc = main.locate_mods(mods, lines)
        self.assertEqual(sorted(loc['boxes']), [2, 3])
        self.assertIsNotNone(loc['tooltip'])
        self.assertEqual(main.locate_mods(mods, [])['boxes'], {})


class ImplicitHeaderTests(unittest.TestCase):
    RING = '''Item Class: Rings
Rarity: Rare
Doom Circle
Sapphire Ring
--------
Item Level: 70
--------
{ Implicit Modifier — Elemental, Cold, Resistance }
+29(20-30)% to Cold Resistance
--------
{ Prefix Modifier "Frozen" (Tier: 3) — Elemental, Cold, Resistance }
+26(21-25)% to Cold Resistance
'''

    def test_implicit_from_header_keeps_explicit(self):
        item = main.parse(self.RING)
        got = {(m['id'], m['kind']): m['roll'] for m in item['mods']}
        self.assertEqual(got.get(('implicit.stat_4220027924', 'implicit')), 29)
        self.assertEqual(got.get(('explicit.stat_4220027924', 'explicit')), 26)
        extras = {e['id']: e for e in item.get('extras', [])}
        self.assertEqual(extras['pseudo.pseudo_total_elemental_resistance']['roll'], 55)

    def test_implicit_header_other_items(self):
        item = main.parse('Item Class: Body Armours\nRarity: Rare\nX\nOrnate Plate\n--------\nItem Level: 70\n--------\n'
                          '{ Implicit Modifier }\nRegenerate 1.5(1-2)% of maximum Life per second\n')
        self.assertEqual([(m['id'], m['kind']) for m in item['mods']],
                         [('implicit.stat_836936635', 'implicit')])

    def test_suffix_lines_still_win_and_prefix_header_is_explicit(self):
        item = main.parse('Item Class: Rings\nRarity: Rare\nA\nGold Ring\n--------\n'
                          '{ Prefix Modifier "Frozen" (Tier: 3) }\n+26% to Cold Resistance\n'
                          '+29% to Cold Resistance (implicit)\n')
        self.assertEqual(sorted((m['id'], m['roll']) for m in item['mods']),
                         [('explicit.stat_4220027924', 26), ('implicit.stat_4220027924', 29)])


class Shield400AndWaystoneDispatchTests(unittest.TestCase):
    def test_http_400_surfaces_api_message(self):
        import io, json
        from urllib.error import HTTPError
        from unittest.mock import patch
        body = json.dumps({'error': {'code': 2, 'message': 'Unknown item base type'}}).encode()
        err = HTTPError(main.TRADE + 'search/poe2/Standard', 400, 'Bad Request', {}, io.BytesIO(body))
        main.cache.clear()
        with patch.object(main, 'urlopen', side_effect=err):
            with self.assertRaises(ValueError) as ctx:
                main.request(main.TRADE + 'search/poe2/Standard', {'query': {}}, ttl=0)
        self.assertIn('HTTP 400', str(ctx.exception))
        self.assertIn('Unknown item base type', str(ctx.exception))

    def test_magic_shield_uses_category_not_magic_name_as_base(self):
        from unittest.mock import patch
        raw = (
            'Item Class: Tower Shields\nRarity: Magic\n'
            'Resilient Tawhoan Tower Shield of the Salamander\n--------\n'
            'Block chance: 25%\nArmour: 300\n--------\nItem Level: 75\n--------\n'
            '+30% to Fire Resistance\n'
        )
        item = main.parse(raw)
        sent = {}
        def fake_request(url, body=None, ttl=300):
            sent['body'] = body
            return {'result': [], 'id': 'q1', 'total': 0}
        with patch.object(main, 'request', side_effect=fake_request):
            main.trade_rows(item, 'Standard', 'available', {}, {'match_base': True})
        q = sent['body']['query']
        self.assertNotIn('type', q)
        self.assertEqual(q['filters']['type_filters']['filters']['category']['option'], 'armour.towershield')

    def test_exceptional_prefix_stripped_from_base(self):
        raw = (
            'Item Class: Tower Shields\nRarity: Normal\n'
            'Exceptional Tawhoan Tower Shield\n--------\n'
            'Block chance: 25%\nArmour: 300\n--------\nItem Level: 75\n'
        )
        item = main.parse(raw)
        self.assertEqual(item['base'], 'Tawhoan Tower Shield')

    def test_waystone_curse_without_periodically_and_penetration(self):
        raw = (
            'Item Class: Waystones\nRarity: Rare\nBlighted Ruin\nWaystone (Tier 15)\n--------\n'
            'Waystone Tier: 15\n--------\nItem Level: 79\n--------\n'
            'Players are Cursed with Temporal Chains\n'
            'Monster Damage Penetrates 12% Elemental Resistances\n'
        )
        chk = main.waystone_check(raw)
        ids = {d['id'] for d in chk['dangers']}
        self.assertIn('temporal', ids)
        self.assertIn('penetration', ids)

    def test_f10_waystone_dispatch_safe_and_dangerous(self):
        import asyncio
        import sys
        import types
        from unittest.mock import patch

        drawn = []
        class FakePanel:
            def draw_marks(self, marks, fallback=None):
                drawn.append((marks, fallback))
            def close(self):
                pass

        fake_dqpanel = types.ModuleType('dqpanel')
        fake_dqpanel.Panel = FakePanel

        safe_ws = (
            'Item Class: Waystones\nRarity: Rare\nCalm Path\nWaystone (Tier 14)\n--------\n'
            'Waystone Tier: 14\n--------\nItem Level: 78\n--------\n'
            '22% more Monster Life\n'
        )
        danger_ws = (
            'Item Class: Waystones\nRarity: Rare\nBlighted Ruin\nWaystone (Tier 15)\n--------\n'
            'Waystone Tier: 15\n--------\nItem Level: 79\n--------\n'
            '-7% maximum Player Resistances\n'
        )

        class FakeHotkey:
            def __init__(self, name):
                self.rune_key = 76
            def scan(self, trigger_key=None):
                return current_raw[0]
            def close(self):
                pass

        current_raw = [safe_ws]

        async def scenario():
            plugin = main.Plugin()
            plugin.serial = 1
            gen = plugin.begin_busy()
            with patch.object(main, 'Hotkey', FakeHotkey), patch.dict(sys.modules, {'dqpanel': fake_dqpanel}):
                ctx = await plugin.rune_context(1, gen)
                self.assertTrue(ctx['waystone'])
                ok = await plugin.waystone_marks(1, [], [], gen)
                self.assertTrue(ok)
                self.assertEqual(drawn[-1][0], [])
                self.assertIsNotNone(drawn[-1][1])
                self.assertTrue(drawn[-1][1].get('safe'))
                self.assertEqual(drawn[-1][1].get('empty'), 'No dangerous mods')

                current_raw[0] = danger_ws
                gen = plugin.begin_busy()
                ctx = await plugin.rune_context(1, gen)
                self.assertTrue(ctx['waystone'])
                ocr = [{'text': '-7% maximum Player Resistances', 'box': [0.35, 0.35, 0.55, 0.37]}]
                ok = await plugin.waystone_marks(1, ocr, [], gen)
                self.assertTrue(ok)
                self.assertEqual(len(drawn[-1][0]), 1)
                self.assertIsNone(drawn[-1][1])

                plugin.hide()
                gen = plugin.begin_busy()
                ok = await plugin.waystone_marks(1, [], [], gen)
                self.assertTrue(ok)
                self.assertEqual(drawn[-1][0], [])
                self.assertIsNotNone(drawn[-1][1])
                self.assertFalse(drawn[-1][1].get('safe', False))
                self.assertEqual(len(drawn[-1][1]['lines']), 1)
                plugin.hide()

        asyncio.run(scenario())

    def test_chernobog_all_variants_omit_type_and_normalize_name(self):
        from unittest.mock import patch
        variants = [
            ("Ezomyte", "Item Class: Tower Shields\nRarity: Unique\nChernobog's Pillar\nEzomyte Tower Shield\n--------\nItem Level: 75\n"),
            ("Blacksteel", "Item Class: Tower Shields\nRarity: Unique\nChernobog's Pillar\nBlacksteel Tower Shield\n--------\nItem Level: 75\n"),
            ("Curly apostrophe", "Item Class: Tower Shields\nRarity: Unique\nChernobog\u2019s Pillar\nEzomyte Tower Shield\n--------\nItem Level: 75\n"),
            ("Advanced + Equipped", "Item Class: Tower Shields\nRarity: Unique\nChernobog's Pillar\nBlacksteel Tower Shield\n--------\nQuality: +20% (augmented)\nBlock chance: 26%\nArmour: 571 (augmented)\n--------\n{ Unique Modifier }\n107(100-150)% increased Armour\n{ Unique Modifier }\n+32(30-40)% to Fire Resistance\n--------\nCorrupted\n--------\nEquipped: Weapon Set I\n"),
        ]
        for label, raw in variants:
            item = main.parse(raw)
            sent = {}
            def fake_request(url, body=None, ttl=300):
                if url.endswith('data/items'):
                    return {'result': [{'id': 'armour', 'entries': [
                        {'name': "Chernobog's Pillar", 'type': 'Blacksteel Tower Shield', 'flags': {'unique': True}},
                        {'name': "Chernobog's Pillar", 'type': 'Runemastered Blacksteel Tower Shield', 'flags': {'unique': True}},
                    ]}]}
                sent['query'] = body['query']
                return {'result': [], 'id': 'q', 'total': 20950}
            with patch.object(main, 'request', side_effect=fake_request):
                main.trade_rows(item, 'Standard', 'available', {}, {})
            self.assertEqual(sent['query']['name'], "Chernobog's Pillar", label)
            self.assertNotIn('type', sent['query'], label)

    def test_chernobog_bad_base_type_400_recovers_by_name(self):
        from unittest.mock import patch
        raw = (
            'Item Class: Tower Shields\nRarity: Unique\n'
            "Chernobog's Pillar\nEzomyte Tower Shield\n--------\n"
            'Quality: +20% (augmented)\nBlock chance: 26%\nArmour: 571 (augmented)\n--------\n'
            'Item Level: 75\n--------\n+32(30-40)% to Fire Resistance\nCorrupted\n'
        )
        item = main.parse(raw)
        calls = []
        def fake_request(url, body=None, ttl=300):
            calls.append(body['query'])
            if body['query'].get('type') == 'Ezomyte Tower Shield':
                raise ValueError('Search · HTTP 400. Unknown item base type.')
            return {'result': [], 'id': 'q2', 'total': 20950}
        with patch.object(main, 'unique_base_for', return_value='Ezomyte Tower Shield'), patch.object(main, 'known_base_types', return_value=set()), patch.object(main, 'known_unique_names', return_value={}), patch.object(main, 'request', side_effect=fake_request):
            summary = main.trade_rows(item, 'Standard', 'available', {}, {})
        self.assertEqual(len(calls), 2)
        self.assertNotIn('type', calls[1])
        self.assertEqual(calls[1]['name'], "Chernobog's Pillar")
        self.assertEqual(summary['total'], '20,950')
        self.assertIn('base type', summary.get('warning', ''))

    def test_curl_fallback_skips_100_continue_and_returns_400_body(self):
        from unittest.mock import patch
        from urllib.request import Request
        raw_http = (
            b'HTTP/1.1 100 Continue\r\n\r\n'
            b'HTTP/2 400 \r\ncontent-type: application/json\r\n\r\n'
            b'{"error":{"code":2,"message":"Unknown item base type"}}'
        )
        class FakeProc:
            returncode = 0
            stdout = raw_http
        req = Request('https://www.pathofexile.com/api/trade2/search/poe2/Standard', data=b'{}')
        with patch.object(main.subprocess, 'run', return_value=FakeProc()):
            code, payload, headers = main.curl_fallback(req, 'Search', 'err')
        self.assertEqual(code, 400)
        self.assertIn(b'Unknown item base type', payload)

    def test_chernobog_resolves_canonical_base_and_local_armour_stat(self):
        from unittest.mock import patch
        raw = (
            'Item Class: Tower Shields\nRarity: Unique\n'
            "Chernobog's Pillar\nEzomyte Tower Shield\n--------\n"
            'Quality: +20% (augmented)\nBlock chance: 26%\nArmour: 571 (augmented)\n--------\n'
            'Item Level: 75\n--------\n'
            '{ Unique Modifier }\n107(100-150)% increased Armour\n'
            '{ Unique Modifier }\n+32(30-40)% to Fire Resistance\n'
            '{ Unique Modifier }\n+27(23-29)% to Chaos Resistance\n'
            '--------\nCorrupted\n'
        )
        item = main.parse(raw)
        mod_ids = {m['id'] for m in item['mods']}
        self.assertIn('explicit.stat_1062208444', mod_ids)
        self.assertNotIn('explicit.stat_2866361420', mod_ids)
        sent = {}
        def fake_request(url, body=None, ttl=300):
            if url.endswith('data/items'):
                return {'result': [{'id': 'armour', 'entries': [
                    {'name': "Chernobog's Pillar", 'type': 'Blacksteel Tower Shield', 'flags': {'unique': True}}
                ]}]}
            sent['query'] = body['query']
            return {'result': [], 'id': 'q3', 'total': 20700}
        with patch.object(main, 'request', side_effect=fake_request):
            summary = main.trade_rows(item, 'Standard', 'available', {}, {})
        self.assertEqual(sent['query']['name'], "Chernobog's Pillar")
        self.assertNotIn('type', sent['query'])
        self.assertEqual(summary['total'], '20,700')
        self.assertNotIn('warning', summary)

    def test_instant_waystone_card_draws_before_ocr(self):
        import sys, types, asyncio
        drawn = []
        class FakePanel:
            def draw_marks(self, marks, fallback=None):
                drawn.append((marks, fallback))
            def close(self):
                pass
        fake_dq = types.ModuleType('dqpanel')
        fake_dq.Panel = FakePanel
        raw = (
            'Item Class: Waystones\nRarity: Rare\nBlighted Ruin\nWaystone (Tier 15)\n--------\n'
            'Waystone Tier: 15\n--------\nItem Level: 79\n--------\n'
            '-7% maximum Player Resistances\n'
        )
        async def go():
            plugin = main.Plugin()
            gen = plugin.begin_busy()
            from unittest.mock import patch
            with patch.dict(sys.modules, {'dqpanel': fake_dq}):
                ok = plugin.show_waystone_card(raw, gen)
                self.assertTrue(ok)
                self.assertEqual(len(drawn), 1)
                self.assertEqual(drawn[0][0], [])
                self.assertEqual(len(drawn[0][1]['lines']), 1)
                plugin.hide()
        asyncio.run(go())

    def test_parse_sanitizes_bom_crlf_nbsp_and_trailing_spaces(self):
        raw = (
            "\ufeffItem Class: Tower Shields \r\n"
            "Rarity: Unique\u00a0\r\n"
            "Chernobog\u2019s Pillar \r\n"
            "Blacksteel Tower Shield\u00a0\r\n"
            "--------\r\n"
            "Armour: 420\r\n"
            "--------\r\n"
            "Item Level: 80\r\n"
            "--------\r\n"
            "107% increased Armour\r\n"
        )
        self.assertTrue(main.valid(raw))
        item = main.parse(raw)
        self.assertEqual(item['rarity'], 'Unique')
        self.assertEqual(item['name'], "Chernobog\u2019s Pillar")
        self.assertEqual(item['base'], 'Blacksteel Tower Shield')

    def test_preflight_drops_unknown_type_before_search(self):
        sent = []
        fake_items = {'result': [{'id': 'armour', 'entries': [
            {'type': 'Blacksteel Tower Shield', 'name': "Chernobog's Pillar", 'flags': {'unique': True}},
            {'type': 'Expert Tower Shield'},
        ]}]}
        def fake_request(url, body=None, ttl=300):
            if url.endswith('data/items'):
                return fake_items
            if 'search/poe2/' in url:
                sent.append(body)
                return {'id': 'qid1', 'result': ['id1'], 'total': 1}
            if 'fetch/' in url:
                return {'result': [{'listing': {'price': {'currency': 'exalted', 'amount': 5}}}]}
            return {'result': []}
        item = dict(name='Corrupted Rare', base='Stale Removed Base Type', rarity='Rare',
                    category='armour.shield', mods=[], ilvl=80)
        from unittest.mock import patch
        main._KNOWN_TYPES_CACHE = [0.0, set()]
        try:
            with patch.object(main, 'request', side_effect=fake_request):
                main.trade_rows(item, 'Conquerors of Wraeclast', 'available', {}, {'match_base': True})
        finally:
            main._KNOWN_TYPES_CACHE = [0.0, set()]
        self.assertEqual(len(sent), 1)
        q = sent[0]['query']
        self.assertNotIn('type', q)
        self.assertEqual(q['filters']['type_filters']['filters']['category']['option'], 'armour.shield')

    def test_last_error_report_captured_and_saved_to_log_dir(self):
        import json, tempfile, os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {'DECKY_PLUGIN_LOG_DIR': td}):
                def boom(url, body=None, ttl=300):
                    if 'search/poe2/' in url:
                        main._last_http_diag['query_json'] = json.dumps(body)
                        main._last_http_diag['http_status'] = 400
                        main._last_http_diag['api_body'] = '{"error":{"code":2,"message":"Invalid query"}}'
                        raise ValueError('Search · HTTP 400. Invalid query.')
                    if url.endswith('data/items'):
                        return {'result': []}
                    return {'result': []}
                raw = (
                    "Item Class: Tower Shields\nRarity: Unique\nChernobog's Pillar\nBlacksteel Tower Shield\n"
                    "--------\nItem Level: 80\n--------\n107% increased Armour\n"
                )
                main._KNOWN_TYPES_CACHE = [0.0, set()]
                with patch.object(main, 'request', side_effect=boom), \
                     patch.object(main, 'leagues', return_value=['Conquerors of Wraeclast']):
                    res = main.run('auto', raw, 'Conquerors of Wraeclast', [])
                self.assertIn('error', res)
                rep = main.last_error_report
                self.assertEqual(rep['http_status'], 400)
                self.assertIn('Invalid query', rep['api_body'])
                self.assertIn("Chernobog's Pillar", rep['item_text'])
                log_file = os.path.join(td, 'last_error_report.txt')
                self.assertTrue(os.path.exists(log_file))
                with open(log_file, encoding='utf-8') as f:
                    content = f.read()
                self.assertIn('ExileDeck v', content)
                self.assertIn('Invalid query', content)

    def test_waystone_marks_uses_geometry_boxes_directly_without_ocr(self):
        import asyncio, types, sys
        drawn = []
        class FakePanel:
            def draw_marks(self, marks, fallback=None):
                drawn.append((marks, fallback))
            def close(self):
                pass
        fake_dq = types.ModuleType('dqpanel')
        fake_dq.Panel = FakePanel
        raw = (
            'Item Class: Waystones\nRarity: Rare\nBlighted Ruin\nWaystone (Tier 15)\n--------\n'
            'Waystone Tier: 15\n--------\nItem Level: 79\n--------\n'
            '28% increased Monster Life\n'
            '-11% maximum Player Resistances\n'
            'Area has patches of Ignited Ground\n'
        )
        geo = {
            'tooltip': [0.3, 0.2, 0.7, 0.7],
            'boxes': [
                [0.34, 0.40, 0.66, 0.42],
                [0.34, 0.44, 0.66, 0.46],
                [0.34, 0.48, 0.66, 0.50],
            ],
        }
        async def go():
            plugin = main.Plugin()
            gen = plugin.begin_busy()
            plugin.serial = 7
            plugin.copied = raw
            from unittest.mock import patch
            with patch.dict(sys.modules, {'dqpanel': fake_dq}):
                ok = await plugin.waystone_marks(7, [], [], gen, geo)
                self.assertTrue(ok)
                self.assertEqual(len(drawn), 1)
                marks, fallback = drawn[0]
                self.assertIsNone(fallback)
                self.assertEqual(len(marks), 2)
                self.assertEqual(marks[0]['box'], geo['boxes'][1])
                self.assertEqual(marks[1]['box'], geo['boxes'][2])
                plugin.hide()
        asyncio.run(go())

    def test_parse_skips_cannot_use_notice_in_every_position(self):
        notice = "You cannot use this item. Its stats will be ignored"
        variants = [
            # Notice at very top before Item Class
            f"{notice}\r\nItem Class: Tower Shields\r\nRarity: Unique\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n--------\r\nItem Level: 80\r\n",
            # Notice at very top separated by --------
            f"{notice}\r\n--------\r\nItem Class: Tower Shields\r\nRarity: Unique\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n--------\r\nItem Level: 80\r\n",
            # Notice between Item Class and Rarity
            f"Item Class: Tower Shields\r\n{notice}\r\nRarity: Unique\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n--------\r\nItem Level: 80\r\n",
            # Notice right after Rarity
            f"Item Class: Tower Shields\r\nRarity: Unique\r\n{notice}\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n--------\r\nItem Level: 80\r\n",
            # Notice right after Rarity with -------- before item name
            f"Item Class: Tower Shields\r\nRarity: Unique\r\n{notice}\r\n--------\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n--------\r\nItem Level: 80\r\n",
            # Notice right after base type
            f"Item Class: Tower Shields\r\nRarity: Unique\r\nChernobog's Pillar\r\nBlacksteel Tower Shield\r\n{notice}\r\n--------\r\nItem Level: 80\r\n",
        ]
        for idx, raw in enumerate(variants):
            with self.subTest(variant=idx):
                self.assertTrue(main.valid(raw))
                item = main.parse(raw)
                self.assertEqual(item['rarity'], 'Unique')
                self.assertEqual(item['name'], "Chernobog's Pillar")
                self.assertEqual(item['base'], 'Blacksteel Tower Shield')

    def test_preflight_validates_fuzzy_and_drops_unknown_unique_name(self):
        fake_items = {'result': [{'id': 'armour', 'entries': [
            {'type': 'Blacksteel Tower Shield', 'name': "Chernobog's Pillar", 'flags': {'unique': True}},
        ]}]}
        main._KNOWN_TYPES_CACHE = [0.0, set()]
        main._KNOWN_UNIQUES_CACHE = [0.0, {}]
        try:
            with patch.object(main, 'request', return_value=fake_items):
                # Fuzzy match fixes minor typo/character drift
                q_fuzzy = {'name': "Chernobogs Pillar"}
                main._sanitize_query_type(q_fuzzy)
                self.assertEqual(q_fuzzy['name'], "Chernobog's Pillar")
                # Completely unknown notice string is dropped instead of causing HTTP 400
                q_bad = {'name': "You cannot use this item. Its stats will be ignored"}
                main._sanitize_query_type(q_bad)
                self.assertNotIn('name', q_bad)
        finally:
            main._KNOWN_TYPES_CACHE = [0.0, set()]
            main._KNOWN_UNIQUES_CACHE = [0.0, {}]


class FlaskAndRelicTests(unittest.TestCase):
    """Flasks, charms and relics; stat ids and wordings are taken from /data/stats and real listings."""
    STATS = {'result': [
        {'id': 'explicit', 'entries': [
            {'id': 'explicit.amount', 'text': '#% increased Amount Recovered'},
            {'id': 'explicit.instant', 'text': 'Instant Recovery'},
            {'id': 'explicit.charges', 'text': '#% increased maximum Charges'},
            {'id': 'explicit.per_use', 'text': '#% increased Charges per use'},
            {'id': 'explicit.per_second', 'text': 'Gains # Charges per Second'},
            {'id': 'explicit.life_used', 'text': 'Recover # Life when Used'},
            {'id': 'explicit.duration_charm', 'text': '#% increased Duration (Charm)'},
            {'id': 'explicit.duration_flask', 'text': '#% increased Duration (Flask)'},
            {'id': 'explicit.movement', 'text': '#% increased Movement Speed'},
            {'id': 'explicit.attr_req', 'text': '#% increased Attribute Requirements'},
        ]},
        {'id': 'implicit', 'entries': [
            {'id': 'implicit.slow', 'text': 'Used when you are affected by a Slow'},
        ]},
        {'id': 'sanctum', 'entries': [
            {'id': 'sanctum.movement', 'text': '#% increased Movement Speed'},
            {'id': 'sanctum.honour_res', 'text': '#% to Honour Resistance'},
            {'id': 'sanctum.all_res', 'text': '#% to All Resistances'},
            {'id': 'sanctum.traps', 'text': 'Traps deal #% increased Damage'},
            {'id': 'sanctum.dodge', 'text': '# metre to Dodge Roll distance'},
        ]},
    ]}
    TYPES = {'Ultimate Life Flask', 'Life Flask', 'Ultimate Mana Flask', 'Silver Charm', 'Urn Relic', 'Gold Ring'}
    LIFE_FLASK = (
        'Item Class: Life Flasks\nRarity: Magic\nSeething Ultimate Life Flask of the Chemist\n--------\n'
        'Recovers 460 Life over 3 Seconds\nConsumes 6 of 75 Charges on use\nCurrently has 75 Charges\n--------\n'
        'Requires: Level 60\n--------\nItem Level: 83\n--------\n'
        '{ Prefix Modifier "Seething" (Tier: 1) }\n50% reduced Amount Recovered\nInstant Recovery\n'
        '{ Suffix Modifier "of the Chemist" (Tier: 1) }\n31(33-30)% reduced Charges per use\n--------\n'
        'Right click to drink. Can only hold charges while in belt. Refill at Wells or by killing monsters.\n')
    CHARM = (
        'Item Class: Charms\nRarity: Magic\nSprouting Silver Charm of the Bountiful\n--------\n'
        'Quality: +14% (augmented)\nLasts 3.40 (augmented) Seconds\n'
        'Consumes 20 of 60 (augmented) Charges on use\nCurrently has 0 Charges\n'
        'Your speed is unaffected by Slows\n--------\nRequires: Level 37\n--------\nItem Level: 80\n--------\n'
        '{ Implicit Modifier }\nUsed when you are affected by a Slow \u2014 Unscalable Value\n--------\n'
        '{ Prefix Modifier "Sprouting" (Tier: 5) \u2014 Charm, Life }\nRecover 106(96-130) Life when Used\n'
        '{ Suffix Modifier "of the Bountiful" (Tier: 3) }\n51(47-54)% increased maximum Charges\n--------\n'
        'Used automatically when condition is met. Can only hold charges while in belt. '
        'Refill at Wells or by killing monsters.\n')
    RELIC = (
        'Item Class: Relics\nRarity: Magic\nSwift Urn Relic of Deserving\n--------\nItem Level: 80\n--------\n'
        '{ Prefix Modifier "Swift" (Tier: 2) }\n6(5-6)% increased Movement Speed\n'
        '{ Suffix Modifier "of Deserving" (Tier: 4) }\n+13(11-13)% to Honour Resistance\n--------\n'
        'Place this item on the Relic Altar at the start of the Trial of the Sekhemas\n')

    def setUp(self):
        for target, kw in (('main.known_base_types', dict(return_value=self.TYPES)),
                           ('main.known_unique_names', dict(return_value={})),
                           ('main.load_stats', dict(wraps=main.load_stats)),
                           ('main.leagues', dict(return_value=['Standard']))):
            p = patch(target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def parse(self, raw):
        with patch('main.request', return_value=self.STATS):
            return main.parse(raw)

    def queries(self, raw, selected=None, auto=True):
        # Plain item text: no affix headers and no roll ranges.
        raw = re.sub(r'(?m)^\{.*\}\n|\(\d+-\d+\)', '', raw)
        item = self.parse(raw)
        sent = []
        def request(url, body=None, ttl=300):
            sent.append(body['query'])
            return {'result': [], 'id': 'x', 'total': 0}
        with patch('main.request', side_effect=request):
            main.price(item, 'Standard', selected or [], auto=auto)
        return sent

    @staticmethod
    def stat_values(query):
        return {f['id']: f.get('value') for f in query['stats'][0]['filters']}

    def test_trade_categories(self):
        for item_class, category in (('Life Flasks', 'flask.life'), ('Mana Flasks', 'flask.mana'),
                                     ('Charms', 'flask.charm'), ('Relics', 'sanctum.relic')):
            with self.subTest(item_class):
                item = self.parse(f'Item Class: {item_class}\nRarity: Magic\nUnknown Thing\n--------\nItem Level: 80\n')
                self.assertEqual(item['category'], category)

    def test_flask_mods_are_read_and_property_lines_ignored(self):
        item = self.parse(self.LIFE_FLASK)
        self.assertEqual([m['id'] for m in item['mods']],
                         ['explicit.amount', 'explicit.instant', 'explicit.per_use'])
        self.assertNotIn('unmatched', item)
        self.assertEqual(item['base'], 'Ultimate Life Flask')
        self.assertEqual(item['name'], 'Seething Ultimate Life Flask of the Chemist')

    def test_flask_search_uses_base_and_all_mods(self):
        q = self.queries(self.LIFE_FLASK)[0]
        self.assertEqual(q['type'], 'Ultimate Life Flask')
        self.assertEqual(self.stat_values(q), {
            'explicit.amount': {'max': -40}, 'explicit.instant': None, 'explicit.per_use': {'max': -24}})

    def test_flask_without_selected_mods_still_finds_only_flasks(self):
        q = self.queries(self.LIFE_FLASK, {'mods': {}, 'match_base': True}, auto=False)[0]
        self.assertEqual((q['type'], self.stat_values(q)), ('Ultimate Life Flask', {}))
        q = self.queries(self.LIFE_FLASK, {'mods': {}, 'match_base': False}, auto=False)[0]
        self.assertEqual(q['filters']['type_filters']['filters']['category'], {'option': 'flask.life'})

    def test_reduced_mod_keeps_custom_minimum(self):
        q = self.queries(self.LIFE_FLASK, {'mods': {'explicit.per_use': 30}, 'match_base': False}, auto=False)[0]
        self.assertEqual(self.stat_values(q), {'explicit.per_use': {'max': -30}})
        self.assertNotIn('type', q)
        self.assertEqual(q['filters']['type_filters']['filters']['category'], {'option': 'flask.life'})

    def test_charm_mods_and_trigger(self):
        item = self.parse(self.CHARM)
        self.assertEqual([m['id'] for m in item['mods']],
                         ['implicit.slow', 'explicit.life_used', 'explicit.charges'])
        self.assertNotIn('unmatched', item)
        q = self.queries(self.CHARM)[0]
        self.assertEqual(q['type'], 'Silver Charm')
        self.assertEqual(self.stat_values(q), {'explicit.life_used': {'min': 84}, 'explicit.charges': {'min': 40}})

    def test_duration_uses_the_stat_of_the_item_class(self):
        for item_class, ident in (('Charms', 'explicit.duration_charm'), ('Mana Flasks', 'explicit.duration_flask')):
            with self.subTest(item_class):
                item = self.parse(f'Item Class: {item_class}\nRarity: Magic\nX\n--------\n40% increased Duration\n')
                self.assertEqual([m['id'] for m in item['mods']], [ident])

    def test_fractional_charges_per_second(self):
        item = self.parse('Item Class: Mana Flasks\nRarity: Magic\nUltimate Mana Flask of the Sylvan\n--------\n'
                          'Gains 0.25 Charges per Second\n')
        self.assertEqual([(m['id'], m['min']) for m in item['mods']], [('explicit.per_second', 0.2)])

    def test_relic_mods_use_the_sanctum_stats(self):
        q = self.queries(self.RELIC)[0]
        self.assertEqual(q['type'], 'Urn Relic')
        self.assertEqual(self.stat_values(q), {'sanctum.movement': {'min': 4}, 'sanctum.honour_res': {'min': 10}})

    def test_relic_wordings_that_differ_from_the_trade_site(self):
        item = self.parse('Item Class: Relics\nRarity: Magic\nLimber Urn Relic of Eluding\n--------\n'
                          'Traps deal 10(10-8)% reduced Damage\n+0.6(0.5-0.7) metres to Dodge Roll distance\n')
        self.assertEqual([(m['id'], m['min'], m.get('negated', False)) for m in item['mods']],
                         [('sanctum.traps', 8, True), ('sanctum.dodge', 0.48, False)])

    def test_relic_resistance_is_not_a_gear_pseudo_total(self):
        item = self.parse('Item Class: Relics\nRarity: Magic\nUrn Relic\n--------\n+5% to All Resistances\n')
        self.assertEqual([m['id'] for m in item['mods']], ['sanctum.all_res'])
        self.assertNotIn('extras', item)

    def test_gear_does_not_use_sanctum_or_negated_stats(self):
        item = self.parse('Item Class: Boots\nRarity: Rare\nA B\nC\n--------\n30% increased Movement Speed\n'
                          '+10% to Honour Resistance\n20% reduced Attribute Requirements\n')
        self.assertEqual([m['id'] for m in item['mods']], ['explicit.movement'])

    def test_unknown_magic_base_falls_back_to_the_category(self):
        q = self.queries(self.RELIC.replace('Urn Relic', 'New Relic'))[0]
        self.assertNotIn('type', q)
        self.assertEqual(q['filters']['type_filters']['filters']['category'], {'option': 'sanctum.relic'})

    def test_search_stops_when_nothing_identifies_the_item(self):
        gem = dict(main.parse('Item Class: Skill Gems\nRarity: Gem\nNo Such Gem\n--------\nLevel: 20\n'))
        unknown = self.parse('Item Class: New Things\nRarity: Magic\nOdd Thing of Power\n--------\nItem Level: 80\n')
        unique = self.parse('Item Class: Rings\nRarity: Unique\nNo Such Unique\nGold Ring\n--------\nItem Level: 80\n')
        with patch('main.known_unique_names', return_value={'andvarius': 'Andvarius'}):
            for item in (gem, unknown, unique):
                with self.subTest(item['name']), patch('main.request') as req:
                    with self.assertRaisesRegex(ValueError, 'not in the trade item list'):
                        main.trade_rows(item, 'Standard', 'available', {})
                    self.assertFalse([c for c in req.call_args_list if 'search' in c.args[0]])


class ConfigurableRuneHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.saved = (main.active_hotkey, main.active_rune_hotkey)
        main.active_hotkey, main.active_rune_hotkey = 'F9', 'F10'

    def tearDown(self):
        main.active_hotkey, main.active_rune_hotkey = self.saved

    def test_default_is_f10(self):
        self.assertEqual(asyncio.run(main.Plugin().get_hotkeys()), {'price': 'F9', 'rune': 'F10'})

    def test_rune_hotkey_changes_and_takes_effect_on_next_poll(self):
        p = main.Plugin()
        self.assertEqual(asyncio.run(p.set_rune_hotkey('F7')), 'F7')
        self.assertEqual(main.active_rune_hotkey, 'F7')
        # The key listener re-binds whenever the configured key differs from the bound one.
        self.assertIn("if self.bound_rune!=active_rune_hotkey:", inspect.getsource(main.Hotkey.sync_key))

    def test_rune_hotkey_cannot_equal_price_hotkey(self):
        p = main.Plugin()
        self.assertEqual(asyncio.run(p.set_rune_hotkey('F9')), 'F10')
        self.assertEqual(main.active_rune_hotkey, 'F10')

    def test_price_hotkey_cannot_equal_rune_hotkey(self):
        p = main.Plugin()
        asyncio.run(p.set_rune_hotkey('F11'))
        self.assertEqual(asyncio.run(p.set_hotkey('F11')), 'F9')
        self.assertEqual(main.active_hotkey, 'F9')

    def test_invalid_or_off_values_are_ignored(self):
        p = main.Plugin()
        for bad in ('Off', 'F5', '', None, 10):
            self.assertEqual(asyncio.run(p.set_rune_hotkey(bad)), 'F10')

    def test_side_panel_has_rune_hotkey_picker_with_conflict_check(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'index.tsx'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('label="Waystone / rune check hotkey"', src)
        self.assertIn('localStorage.setItem(runeHotkeyKey,rk)', src)
        self.assertIn('void setRuneHotkeyBackend(rk)', src)
        self.assertIn('if(rk===hotkey)', src)
        self.assertIn('if(hk===runeHotkey)', src)
