import asyncio
import contextlib
import os
import tempfile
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
            self.assertEqual(q['status']['option'],'securable')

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
        r=main.run('auto','Rarity: Unique\nAstramentis\nStellar Amulet','Standard',dict(mods=[],instant_only=False))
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
        data=main.run('auto','Rarity: Gem\nSpark\n--------\nLevel: 18\nQuality: 0\nSockets: 4','Standard',dict(mods=[],instant_only=False))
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
        self.assertEqual(sent_q['filters']['type_filters']['filters']['ilvl'], {'min': 82})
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

    def test_listed_weapon_always_shows_attacks_per_second(self):
        def prop(name, value):
            return dict(name=name, values=[[value, 0]])
        weapon = dict(baseType='Gemini Bow', properties=[
            dict(name='[Bow]', values=[]), prop('[Quality]', '+20%'), prop('[Physical] Damage', '80-140'),
            prop('[ElementalDamage|Elemental] Damage', '10-20'), prop('[Critical|Critical Hit] Chance', '5.00%'),
            prop('Attacks per Second', '1.20')])
        self.assertEqual(main.summarize_listed_item(weapon)['props'], [
            'Quality: +20%', 'Physical Damage: 80-140', 'Elemental Damage: 10-20',
            'Critical Hit Chance: 5.00%', 'Attacks per Second: 1.20'])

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

    def test_damage_with_thousands_separator(self):
        for text, average in (('414-1,043 (augmented)', 728.5), ('1,020-1,500', 1260),
                              ('999-1000', 999.5), ('10-20, 5-30', 32.5),
                              ('10-1,020 (fire), 1,005-1,030 (cold)', 1532.5)):
            with self.subTest(text=text):
                self.assertEqual(main._damage_average(text), average)
        item = self.parse(BOW.replace('50-100', '414-1,043 (augmented)'))
        # 728.5 x 1.2 = 874.2
        self.assertEqual(self.extras(item)['equipment.pdps']['current'], 874.2)

    def test_defences_from_one_thousand(self):
        for key, name in (('ar', 'Armour'), ('ev', 'Evasion Rating'), ('es', 'Energy Shield'),
                          ('ward', 'Runic Ward'), ('spirit', 'Spirit')):
            for value in ('3075', '3,075'):
                with self.subTest(name=name, value=value):
                    self.assertEqual(main.parse_properties(f'{name}: {value} (augmented)')[key], 3075)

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

    def test_single_element_weapon_dps(self):
        for element in ('Fire', 'Cold', 'Lightning'):
            with self.subTest(element=element):
                line = f'{element} Damage: 10-270 ({element.lower()})'
                item = self.parse(BOW.replace('Elemental Damage: 10-20, 5-30', line))
                ex = self.extras(item)
                # 140 x 1.2 = 168
                self.assertEqual(ex['equipment.edps']['current'], 168)
                self.assertEqual(ex['equipment.dps']['current'], 258)
                # only the physical part scales with quality
                self.assertEqual(ex['equipment.edps']['potential'], 168)
                self.assertEqual(ex['equipment.dps']['potential'], 276)
                self.assertNotIn(line, item.get('unmatched', []))

    def test_elemental_damage_is_counted_once(self):
        singles = 'Fire Damage: 10-20 (fire)\nCold Damage: 5-30 (cold)'
        combined = 'Elemental Damage: 10-20 (fire), 5-30 (cold)'
        for lines in (singles, combined, combined + '\n' + singles, singles + '\n' + combined):
            with self.subTest(lines=lines):
                self.assertEqual(main.parse_properties(lines)['ele'], 32.5)

    def test_element_damage_mods_are_not_properties(self):
        mods = ('Adds 10 to 273 Lightning Damage', '40% increased Fire Damage',
                '109% increased Elemental Damage with Attacks',
                'Lightning Damage from Hits Contributes 20% to Chill')
        item = self.parse(BOW + '--------\n' + '\n'.join(mods) + '\n')
        self.assertEqual(self.extras(item)['equipment.edps']['current'], 39)
        for mod in mods:
            self.assertIn(mod, item['unmatched'])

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


class OpenAffixTests(_NoLiveItems):
    PREFIX = 'pseudo.pseudo_number_of_empty_prefix_mods'
    SUFFIX = 'pseudo.pseudo_number_of_empty_suffix_mods'
    P = '{ Prefix Modifier "Hale" (Tier: 5) }\n+80(70-84) to maximum Life\n'
    S = '{ Suffix Modifier "of the Whelpling" (Tier: 8) }\n+25(20-29)% to Fire Resistance\n'

    def raw(self, mods, rarity='Rare', item_class='Rings', implicit='', tail=''):
        name = 'Doom Circle\nGold Ring' if rarity == 'Rare' else 'Hale Gold Ring'
        return (f'Item Class: {item_class}\nRarity: {rarity}\n{name}\n--------\nItem Level: 80\n--------\n'
                f'{implicit}{mods}{tail}')

    def open_rows(self, raw):
        with patch('main.request', return_value=STATS_FIXTURE):
            item = main.parse(raw)
        return {e['id']: e['roll'] for e in item.get('extras', []) if 'number_of_empty' in e['id']}

    def query(self, raw, selected, auto=False):
        with patch('main.request', return_value=STATS_FIXTURE):
            item = main.parse(raw)
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            res = main.price(item, 'Standard', selected, auto=auto)
        return res, req.call_args_list[0].args[1]['query']['stats'][0]['filters']

    def test_one_row_per_open_side(self):
        self.assertEqual(self.open_rows(self.raw(self.P * 2 + self.S * 3)), {self.PREFIX: 1})
        self.assertEqual(self.open_rows(self.raw(self.P * 3 + self.S)), {self.SUFFIX: 2})
        self.assertEqual(self.open_rows(self.raw(self.P + self.S * 2)), {self.PREFIX: 2, self.SUFFIX: 1})
        self.assertEqual(self.open_rows(self.raw(self.P * 3 + self.S * 3)), {})

    def test_maximum_depends_on_rarity_and_class(self):
        self.assertEqual(self.open_rows(self.raw(self.P, rarity='Magic')), {self.SUFFIX: 1})
        self.assertEqual(self.open_rows(self.raw(self.P + self.S, rarity='Magic')), {})
        for item_class in ('Jewels', 'Tablet'):
            self.assertEqual(self.open_rows(self.raw(self.P + self.S * 2, item_class=item_class)), {self.PREFIX: 1})

    def test_hybrid_special_and_unrevealed_affixes_use_one_slot_each(self):
        mods = ('{ Prefix Modifier "Pangolin\'s" (Tier: 3) }\n+52(42-57) to Armour\n28(27-32)% increased Armour\n'
                '{ Desecrated Prefix Modifier "Healthy" (Tier: 12) }\n+24(20-29) to maximum Life\n'
                '{ Fractured Suffix Modifier "of the Hunt" (Tier: 1) }\n+2 to Level of all Projectile Skills\n'
                '{ Crafted Suffix Modifier "of Fury" (Tier: 2) — Damage, Critical }\n28(25-29)% increased Critical Damage Bonus\n'
                '{ Suffix Modifier "Veiled" }\nDesecrated Suffix\n')
        self.assertEqual(self.open_rows(self.raw(mods)), {self.PREFIX: 1})

    def test_allowed_modifier_lines_shift_the_maximum(self):
        implicit = '{ Implicit Modifier }\n+1 Prefix Modifier allowed\n-1 Suffix Modifier allowed\n--------\n'
        self.assertEqual(self.open_rows(self.raw(self.P * 3 + self.S * 2, implicit=implicit)), {self.PREFIX: 1})
        implicit = '{ Implicit Modifier }\n-2 Prefix Modifiers allowed\n+2 Suffix Modifiers allowed\n--------\n'
        self.assertEqual(self.open_rows(self.raw(self.P + self.S * 3, implicit=implicit)), {self.SUFFIX: 2})

    def test_no_row_when_unmodifiable_or_unknown(self):
        for state in ('Corrupted', 'Mirrored', 'Sanctified'):
            self.assertEqual(self.open_rows(self.raw(self.P, tail=f'--------\n{state}\n')), {})
        # A plain copy has no affix headers, so the open slots are unknown.
        self.assertEqual(self.open_rows(self.raw('+80 to maximum Life\n')), {})
        self.assertEqual(self.open_rows(self.raw(self.P, rarity='Unique')), {})

    def test_no_row_for_waystones(self):
        self.assertEqual(self.open_rows(self.raw(self.P + self.S, item_class='Waystones')), {})

    def test_row_is_optional_and_searches_the_full_count(self):
        raw = self.raw(self.P * 3 + self.S)
        _, filters = self.query(raw, [], auto=True)
        self.assertNotIn(self.SUFFIX, [f['id'] for f in filters])
        # The count does not follow Min %, and it stays available with individual mods.
        res, filters = self.query(raw, dict(mods=[], props={self.SUFFIX: None}, pseudo=False, percent=50))
        self.assertEqual(filters, [{'id': self.SUFFIX, 'value': {'min': 2}}])
        self.assertIn('Empty Suffix Modifiers: 2 · ≥ 2', res['details'])
        _, filters = self.query(raw, dict(mods=[], props={self.SUFFIX: 1}))
        self.assertEqual(filters, [{'id': self.SUFFIX, 'value': {'min': 1}}])

    def test_both_sides_are_searched_separately_or_together(self):
        raw = self.raw(self.P + self.S * 2)
        _, filters = self.query(raw, dict(mods=[], props={self.PREFIX: None}))
        self.assertEqual(filters, [{'id': self.PREFIX, 'value': {'min': 2}}])
        _, filters = self.query(raw, dict(mods=[], props={self.PREFIX: None, self.SUFFIX: None}))
        self.assertEqual(filters, [{'id': self.PREFIX, 'value': {'min': 2}}, {'id': self.SUFFIX, 'value': {'min': 1}}])


class ExceptionalItemTests(_NoLiveItems):
    """Items above the normal socket count or above 20% quality."""

    def gear(self, item_class, base, sockets=0, quality=0, rarity='Normal', corrupted=False):
        name = base if rarity in ('Normal', 'Magic') else f'Doom Shell\n{base}'
        raw = f'Item Class: {item_class}\nRarity: {rarity}\n{name}\n--------\n'
        if quality:
            raw += f'Quality: +{quality}% (augmented)\n'
        raw += 'Armour: 300\n--------\n'
        if sockets:
            raw += 'Sockets: ' + 'S ' * sockets + '\n--------\n'
        raw += 'Item Level: 80\n'
        return raw + ('--------\nCorrupted\n' if corrupted else '')

    def auto(self, raw, selected=(), auto=True):
        with patch('main.request', return_value=STATS_FIXTURE):
            item = main.parse(raw)
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            res = main.price(item, 'Standard', selected if selected else [], auto=auto)
        self.assertEqual(req.call_count, 2)  # one search, one fetch
        f = req.call_args_list[0].args[1]['query']['filters']
        return dict(item=item, res=res,
                    sockets=f.get('equipment_filters', {}).get('filters', {}).get('rune_sockets'),
                    quality=f['type_filters']['filters'].get('quality'),
                    corrupted=f.get('misc_filters', {}).get('filters', {}).get('corrupted'))

    def test_extra_socket_is_searched(self):
        for item_class, normal in (('Body Armours', 2), ('Two Hand Maces', 2), ('Talismans', 2),
                                   ('Boots', 1), ('Foci', 1), ('Wands', 1)):
            with self.subTest(item_class=item_class):
                got = self.auto(self.gear(item_class, 'Exceptional Test Base', normal + 1))
                self.assertEqual(got['item']['exceptional'], [f'{normal + 1} sockets'])
                self.assertEqual(got['sockets'], {'min': normal + 1})
                self.assertIsNone(got['quality'])
                self.assertEqual(got['res']['match'], 'Exceptional base')
                plain = self.auto(self.gear(item_class, 'Test Base', normal))
                self.assertNotIn('exceptional', plain['item'])
                self.assertIsNone(plain['sockets'])
                self.assertIsNone(plain['corrupted'])
                self.assertEqual(plain['res']['match'], 'Same base')

    def test_overquality_is_searched_with_its_exact_value(self):
        got = self.auto(self.gear('Body Armours', 'Exceptional Soldier Cuirass', 2, 27))
        self.assertEqual(got['item']['exceptional'], ['27% quality'])
        self.assertEqual(got['quality'], {'min': 27})
        self.assertIsNone(got['sockets'])
        plain = self.auto(self.gear('Body Armours', 'Superior Soldier Cuirass', 2, 20))
        self.assertNotIn('exceptional', plain['item'])
        self.assertIsNone(plain['quality'])

    def test_rare_searches_sockets_but_only_offers_overquality(self):
        got = self.auto(self.gear('Body Armours', 'Soldier Cuirass', 3, 27, rarity='Rare'))
        self.assertEqual(got['sockets'], {'min': 3})
        self.assertIsNone(got['quality'])
        opts = dict(mods=[], props={'type.quality': 25}, percent=80)
        self.assertEqual(self.auto(self.gear('Body Armours', 'Soldier Cuirass', 3, 27, rarity='Rare'),
                                   opts, auto=False)['quality'], {'min': 25})

    def test_corrupted_listings_do_not_price_a_clean_exceptional_item(self):
        clean = self.auto(self.gear('Boots', 'Exceptional Test Boots', 2))
        self.assertEqual(clean['corrupted'], {'option': 'false'})
        self.assertEqual(clean['res']['filters']['corrupted'], 'false')
        corrupted = self.auto(self.gear('Boots', 'Test Boots', 2, corrupted=True))
        self.assertEqual(corrupted['sockets'], {'min': 2})
        self.assertIsNone(corrupted['corrupted'])

    def test_listing_shows_its_socket_count(self):
        # Shape of a fetched listing; filled sockets name their augment type.
        item = {'baseType': 'Arcane Raiment', 'sockets': [
            {'group': 0, 'type': 'rune'}, {'group': 1, 'type': 'rune', 'item': 'rune'}, {'group': 2, 'type': 'rune'}]}
        self.assertEqual(main.summarize_listed_item(item)['sockets'], 3)
        for sockets in ([], None):
            self.assertNotIn('sockets', main.summarize_listed_item({'baseType': 'Gold Ring', 'sockets': sockets}))

    def test_unique_socket_counts_and_jewellery_are_not_exceptional(self):
        cases = (
            'Item Class: Body Armours\nRarity: Unique\nMorior Invictus\nGrand Regalia\n--------\nSockets: S S S S\n',
            'Item Class: Helmets\nRarity: Unique\nTest Helmet\n--------\nSockets: S S S S\n--------\nUnidentified\n',
            'Item Class: Rings\nRarity: Rare\nDoom Loop\nGrasping Ring\n--------\n'
            'Quality (Life Modifiers): +40% (augmented)\n--------\nSockets: S\n',
        )
        for raw in cases:
            with self.subTest(raw=raw), patch('main.request', return_value=STATS_FIXTURE):
                self.assertNotIn('exceptional', main.parse(raw))


class SpecialModSearchTests(unittest.TestCase):
    STATS = {'result': [
        {'id': 'explicit', 'entries': [{'id': 'explicit.life', 'text': '# to maximum Life'},
                                       {'id': 'explicit.ms', 'text': '#% increased Movement Speed'}]},
        {'id': 'fractured', 'entries': [{'id': 'fractured.life', 'text': '# to maximum Life'},
                                        {'id': 'fractured.only', 'text': '#% increased Mana Regeneration Rate'}]},
        {'id': 'desecrated', 'entries': [{'id': 'desecrated.ms', 'text': '#% increased Movement Speed'}]},
    ]}

    def mods(self, lines):
        with patch('main.request', return_value=self.STATS):
            return main.parse('Rarity: Rare\nStorm Stride\nSekhema Sandals\n--------\n' + lines)['mods']

    def test_fractured_and_desecrated_search_the_normal_modifier(self):
        # The explicit id also matches fractured and desecrated rolls, not the other way round.
        mods = self.mods('+113 to maximum Life (fractured)\n30% increased Movement Speed (desecrated)')
        self.assertEqual([m['id'] for m in mods], ['explicit.life', 'explicit.ms'])

    def test_kind_stays_visible(self):
        mods = self.mods('+113 to maximum Life (fractured)\n30% increased Movement Speed (desecrated)')
        self.assertEqual([m['kind'] for m in mods], ['fractured', 'desecrated'])

    def test_modifier_without_a_normal_id_keeps_its_own(self):
        mods = self.mods('20% increased Mana Regeneration Rate (fractured)')
        self.assertEqual([(m['id'], m['kind']) for m in mods], [('fractured.only', 'fractured')])


class ItemLevelCapTests(unittest.TestCase):
    def minimum(self, category, ilvl, rarity='Rare'):
        return main.search_ilvl(dict(category=category, ilvl=ilvl, rarity=rarity))

    def test_level_above_the_last_tier_is_capped(self):
        for category, cap in [('armour.chest', 82), ('accessory.ring', 82), ('weapon.bow', 82),
                              ('weapon.sceptre', 82), ('weapon.wand', 80), ('weapon.staff', 80)]:
            with self.subTest(category=category):
                self.assertEqual(self.minimum(category, 84), cap)
                self.assertEqual(self.minimum(category, cap), cap)

    def test_lower_level_is_kept(self):
        self.assertEqual(self.minimum('armour.chest', 81), 81)
        self.assertEqual(self.minimum('weapon.wand', 75), 75)

    def test_exact_level_without_a_known_cap(self):
        self.assertEqual(self.minimum('map.waystone', 84), 84)
        self.assertEqual(self.minimum(None, 84), 84)
        self.assertEqual(self.minimum('armour.chest', 84, 'Unique'), 84)

    def test_parsed_item_carries_the_searched_level(self):
        item = main.parse('Item Class: Wands\nRarity: Normal\nWithered Wand\n--------\nItem Level: 84\n')
        self.assertEqual((item['ilvl'], item['ilvl_min']), (84, 80))


class FracturedOnlyTests(_NoLiveItems):
    RAW = ('Item Class: Boots\nRarity: Rare\nStorm Stride\nSekhema Sandals\n--------\nItem Level: 80\n--------\n'
           '30% increased Movement Speed (fractured)\n+112 to maximum Life\n')
    STATS = {'result': [
        {'id': 'explicit', 'entries': [{'id': 'explicit.life', 'text': '# to maximum Life'},
                                       {'id': 'explicit.ms', 'text': '#% increased Movement Speed'}]},
        {'id': 'fractured', 'entries': [{'id': 'fractured.life', 'text': '# to maximum Life'},
                                        {'id': 'fractured.ms', 'text': '#% increased Movement Speed'}]},
    ]}

    def item(self):
        with patch('main.request', return_value=self.STATS):
            return main.parse(self.RAW)

    def search(self, selected, auto=False):
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            res = main.price(self.item(), 'Standard', selected, auto=auto)
        self.assertEqual(req.call_count, 2)  # one search, one fetch
        return res, req.call_args_list[0].args[1]['query']['stats'][0]['filters']

    def test_only_fractured_mods_offer_the_fractured_id(self):
        mods = {m['id']: m for m in self.item()['mods']}
        self.assertEqual(mods['explicit.ms']['fractured_id'], 'fractured.ms')
        self.assertNotIn('fractured_id', mods['explicit.life'])

    def test_any_is_the_default(self):
        for selected, auto in ((dict(mods={'explicit.ms': 30}), False), ([], True)):
            res, filters = self.search(selected, auto)
            self.assertIn('explicit.ms', [f['id'] for f in filters])
            self.assertNotIn('fractured.ms', [f['id'] for f in filters])
            self.assertEqual(res['filters']['fractured'], [])

    def test_forced_mod_is_searched_as_fractured(self):
        res, filters = self.search(dict(mods={'explicit.ms': 30, 'explicit.life': 90}, fractured=['explicit.ms']))
        self.assertEqual(filters, [{'id': 'fractured.ms', 'value': {'min': 30}},
                                   {'id': 'explicit.life', 'value': {'min': 90}}])
        # The overlay keeps using the normal id for selection and minimum.
        self.assertEqual(res['bounds'], {'explicit.ms': 30, 'explicit.life': 90})
        self.assertEqual(res['filters']['fractured'], ['explicit.ms'])
        self.assertTrue(any('fractured only' in d for d in res['details']))

    def test_sum_with_a_normal_roll_searches_only_the_fractured_share(self):
        raw = self.RAW.replace('+112 to maximum Life\n', '+90 to maximum Life\n+30 to maximum Life (fractured)\n')
        with patch('main.request', return_value=self.STATS):
            item = main.parse(raw)
        life = next(m for m in item['mods'] if m['id'] == 'explicit.life')
        self.assertEqual((life['roll'], life['fractured_id'], life['fractured_share']), (120, 'fractured.life', 0.25))
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            main.price(item, 'Standard', dict(mods={'explicit.life': 100}, fractured=['explicit.life']))
        self.assertEqual(req.call_args_list[0].args[1]['query']['stats'][0]['filters'],
                         [{'id': 'fractured.life', 'value': {'min': 25}}])

    def test_force_needs_a_selected_fractured_mod(self):
        _, filters = self.search(dict(mods={'explicit.life': 90}, fractured=['explicit.ms', 'explicit.life', 'x']))
        self.assertEqual(filters, [{'id': 'explicit.life', 'value': {'min': 90}}])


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


class NinjaCategoryTests(_NoLiveItems):
    ITEMS = [
        ('Omen of Whittling', 'Ritual'),
        ("Uhtred's Saga", 'Ritual'),
        ('Greater Essence of the Body', 'Essences'),
        ("Refined Xoph's Catalyst", 'Breach'),
        ('Breach Splinter', 'Breach'),
        ('Simulacrum Splinter', 'Fragments'),
        ('Ancient Crisis Fragment', 'Fragments'),
        ('Diluted Liquid Ire', 'Delirium'),
        ('Liquid Verisium', 'Verisium'),
        ('Runic Alloy', 'Verisium'),
        ('Preserved Rib', 'Abyss'),
        ('Blazing Flux', 'Expedition'),
    ]

    def price(self, name, listed_in):
        calls = []
        def fake(url, body=None, ttl=300):
            calls.append(url)
            if listed_in and url.endswith('type=' + listed_in):
                return _overview(items=[('wanted', name)], lines=[{'id': 'wanted', 'primaryValue': 0.5}])
            return _overview(items=[])
        raw = f'Item Class: Stackable Currency\nRarity: Currency\n{name}\n--------\nStack Size: 1/10\n'
        with patch('main.request', side_effect=fake), patch('main.leagues', return_value=['Standard']):
            try:
                return main.price(main.parse(raw), 'Standard', []), calls
            except ValueError as err:
                return err, calls

    def test_item_is_priced_with_one_request_to_its_category(self):
        for name, category in self.ITEMS:
            with self.subTest(name=name):
                res, calls = self.price(name, category)
                self.assertNotIsInstance(res, ValueError)
                self.assertEqual(res['source'], 'poe.ninja · per unit')
                self.assertEqual({q['name']: q['amount'] for q in res['quotes']}['Exalted'], '200')
                self.assertEqual(len(calls), 1)

    def test_unlisted_item_stops_after_two_ninja_requests(self):
        res, calls = self.price('Omen of Nothing', None)
        self.assertIsInstance(res, ValueError)
        self.assertEqual([u.rsplit('type=')[-1] for u in calls], ['Ritual', 'Currency'])
        self.assertTrue(all(u.startswith(main.NINJA) for u in calls))

    def test_regular_currency_only_queries_currency(self):
        for name in ('Vaal Catalysing Infuser', 'Transmutation Shard', 'Cryptic Key', 'Unknown Orb'):
            with self.subTest(name=name):
                _, calls = self.price(name, None)
                self.assertEqual([u.rsplit('type=')[-1] for u in calls], ['Currency'])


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

    def test_reply_names_the_search_it_came_from(self):
        league = 'Some League'
        item = dict(name='Gold Ring', base='Gold Ring', rarity='Normal', mods=[])
        hit = {'result': ['1'], 'id': 'first', 'total': 1}
        fetched = {'result': [{'listing': {'price': {'amount': 1, 'currency': 'exalted'}}, 'item': {}}]}
        none = {'result': [], 'id': 'second', 'total': 0}
        for auto in (True, False):
            with self.subTest(auto=auto), patch('main.leagues', return_value=[league]):
                with patch('main.request', side_effect=[hit, fetched]):
                    self.assertEqual(main.price(item, league, [], auto)['search'], {'league': league, 'id': 'first'})
                with patch('main.request', return_value=none):
                    reply = main.price(item, league, [], auto)
                self.assertIn('error', reply)
                self.assertEqual(reply['search'], {'league': league, 'id': 'second'})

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


TIER_STATS = {'result': [
    {'id': 'explicit', 'entries': [
        {'id': 'life', 'text': '# to maximum Life'},
        {'id': 'ms', 'text': '#% increased Movement Speed'},
        {'id': 'minion', 'text': '# to Level of all Minion Skills'},
        {'id': 'fire', 'text': '#% to Fire Resistance'},
        {'id': 'cold', 'text': '#% to Cold Resistance'},
        {'id': 'phys', 'text': 'Adds # to # Physical Damage to Attacks'},
    ]},
]}
TIER_HEAD = 'Item Class: Boots\nRarity: Rare\nStorm Stride\nExpert Greaves\n--------\nItem Level: 82\n--------\n'


class TierMinimumTests(_NoLiveItems):
    def parse(self, body, head=TIER_HEAD):
        with patch('main.request', return_value=TIER_STATS):
            return main.parse(head + body)

    def tier_mins(self, item):
        return {m['id']: m.get('tier_min') for m in item['mods']}

    def test_lower_end_of_range_or_exact_value(self):
        item = self.parse(
            '{ Prefix Modifier "Vigorous" (Tier: 2) }\n+120(110-129) to maximum Life\n'
            '{ Prefix Modifier "Fast" (Tier: 1) }\n35% increased Movement Speed\n'
            '{ Suffix Modifier "of Minions" (Tier: 3) }\n+3 to Level of all Minion Skills\n'
            '{ Suffix Modifier "of Flames" (Tier: 4) }\n+19(21-25)% to Fire Resistance\n')
        # A roll below its range must not exclude the item itself.
        self.assertEqual(self.tier_mins(item), {'life': 110, 'ms': 35, 'minion': 3, 'fire': 19})

    def test_two_value_mod_averages_lower_ends(self):
        for line, low in (('Adds 10(8-12) to 20(18-24)', [8, 18]), ('Adds 1 to 20(18-24)', [1, 18])):
            mod = self.parse('{ Prefix Modifier "Flaring" (Tier: 1) }\n' + line + ' Physical Damage to Attacks\n')['mods'][0]
            self.assertEqual(mod['tier_range'], low)
            self.assertEqual(mod['tier_min'], sum(low) // 2)
            self.assertIn(f'min {low[0]} to {low[1]} (avg', main.format_mod_bound(mod, mod['tier_min']))

    def test_wide_tier_never_goes_below_80_percent(self):
        item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n+150(100-150) to maximum Life\n'
                          '{ Prefix Modifier "Flaring" (Tier: 1) }\nAdds 54(37-55) to 94(63-94) Physical Damage to Attacks\n')
        phys = next(m for m in item['mods'] if m['id'] == 'phys')
        self.assertEqual(self.tier_mins(item), {'life': 120, 'phys': main.range_query_min(54, 94, 80)})
        # The shown range is the scaled roll then, not the tier's lower ends.
        self.assertIn('min 43 to 75 (avg', main.format_mod_bound(phys, phys['tier_min']))

    def test_pseudo_total_never_goes_below_80_percent(self):
        item = self.parse('{ Suffix Modifier "of Flames" (Tier: 4) }\n+15(11-15)% to Fire Resistance\n'
                          '{ Suffix Modifier "of Ice" (Tier: 4) }\n+15(11-15)% to Cold Resistance\n')
        pseudo = next(e for e in item['extras'] if e['id'] == main.PSEUDO_IDS['ele_res'])
        self.assertEqual(pseudo['tier_min'], 24)  # 80% of 30, above 11 + 11

    def test_reversed_and_negative_ranges(self):
        for line, minimum in (('+120(129-110) to maximum Life', 110), ('+5(-10-10) to maximum Life', 4)):
            item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n' + line + '\n')
            bounds = next(main.plans(item, dict(mods=['life'], percent='tier'), False))[1]
            self.assertEqual(bounds, {'life': minimum})

    def test_pseudo_total_sums_lower_ends(self):
        item = self.parse('{ Suffix Modifier "of Flames" (Tier: 4) }\n+24(21-25)% to Fire Resistance\n'
                          '{ Suffix Modifier "of Ice" (Tier: 1) }\n+45(41-45)% to Cold Resistance\n')
        pseudo = next(e for e in item['extras'] if e['id'] == main.PSEUDO_IDS['ele_res'])
        self.assertEqual((pseudo['roll'], pseudo['tier_min']), (69, 62))
        bounds = next(main.plans(item, [], True))[1]
        self.assertEqual(bounds[pseudo['id']], 62)

    def test_auto_tier_minimum_adds_no_search(self):
        item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n+120(110-129) to maximum Life\n'
                          '{ Prefix Modifier "Fast" (Tier: 1) }\n35% increased Movement Speed\n')
        steps = list(main.plans(item, [], True))
        self.assertEqual([s[1] for s in steps], [{'ms': 35, 'life': 110}, {'ms': 21}])
        self.assertEqual([s[2] for s in steps], ['2 mods · Tier min', '1 mod · 60%'])
        self.assertEqual([s[3]['percent'] for s in steps], ['tier', 60])
        switched_off = list(main.plans(item, dict(mods=[], tier_default=False), True))
        self.assertEqual(len(steps), len(switched_off))

    def test_auto_tier_start_can_be_switched_off(self):
        item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n+120(110-129) to maximum Life\n')
        steps = list(main.plans(item, dict(mods=[], tier_default=False), True))
        self.assertEqual(steps[0][1], {'life': 96})
        self.assertEqual([s[3]['percent'] for s in steps], [80, 0])
        # The setting only changes where Auto starts; the tier stays available as a manual choice.
        manual = dict(mods=['life'], percent='tier', tier_default=False)
        self.assertEqual(next(main.plans(item, manual, False))[1], {'life': 110})
        self.assertEqual(next(main.plans(item, dict(mods=[], tier_default=True), True))[1], {'life': 110})

    def test_side_panel_saves_tier_default(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'index.tsx'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('label="Start at tier minimum"', src)
        self.assertIn('localStorage.setItem(tierDefaultKey,String(v))', src)
        self.assertEqual(src.count('query("auto"'), src.count('tier_default:tierDefault()'))

    def test_manual_tier_option(self):
        item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n+120(110-129) to maximum Life\n')
        for percent, minimum in (('tier', 110), (90, 108), ('bogus', 96)):
            bounds = next(main.plans(item, dict(mods=['life'], percent=percent), False))[1]
            self.assertEqual(bounds, {'life': minimum})

    def test_without_advanced_text_keeps_percent(self):
        item = self.parse('+120 to maximum Life\n')
        self.assertEqual(self.tier_mins(item), {'life': None})
        self.assertEqual(next(main.plans(item, [], True))[1], {'life': 96})
        self.assertEqual(next(main.plans(item, dict(mods=['life'], percent='tier'), False))[1], {'life': 96})

    def test_properties_keep_percent(self):
        item = self.parse('{ Prefix Modifier "Vigorous" (Tier: 2) }\n+120(110-129) to maximum Life\n',
                          TIER_HEAD.replace('Item Level', 'Armour: 200\nItem Level'))
        opts = dict(mods=['life'], percent='tier', potential_quality=False)
        self.assertEqual(next(main.plans(item, opts, False))[1], {'life': 110, 'equipment.ar': 160})

    def test_uniques_have_no_tier_minimum(self):
        with patch('main.request', return_value=STATS):
            item = main.parse(UNIQUE)
        self.assertFalse(any('tier_min' in m for m in item['mods']))
        self.assertEqual(next(main.plans(item, [], True))[3]['percent'], 80)


class InstantBuyoutTests(_NoLiveItems):
    RARE = dict(name='Grim Knot', base='Gold Ring', rarity='Rare',
                mods=[dict(label='+90 to maximum Life', id='life', roll=90, min=72)])
    UNIQUE = dict(name='Astramentis', base='Stellar Amulet', rarity='Unique', mods=[])
    BOTH = dict(mods=[], instant_only=False)

    def statuses(self, item, selected, auto=True):
        return [s[0] for s in main.plans(item, selected, auto)]

    def test_auto_only_searches_instant_buyout_by_default(self):
        self.assertEqual(self.statuses(self.RARE, []), ['securable', 'securable'])
        # No silent fallback to in-person or offline sellers.
        self.assertEqual(self.statuses(self.UNIQUE, []), ['securable'])

    def test_setting_off_restores_in_person_and_offline_fallback(self):
        self.assertEqual(self.statuses(self.RARE, self.BOTH), ['available', 'available'])
        self.assertEqual(self.statuses(self.UNIQUE, self.BOTH), ['available', 'any'])

    def test_manual_status(self):
        for sent, used in (('securable', 'securable'), ('available', 'available'), ('any', 'any'), ('bogus', 'securable')):
            self.assertEqual(self.statuses(self.RARE, dict(mods=['life'], status=sent), False), [used])
        self.assertEqual(self.statuses(self.RARE, ['life'], False), ['securable'])

    @patch('main.leagues', return_value=['Standard'])
    @patch('main._ninja_overview', side_effect=ValueError('down'))
    @patch('main.request', return_value={'result': []})
    def test_rune_trade_fallback_follows_setting(self, req, *_):
        item = dict(name='Iron Rune', base='Iron Rune', rarity='Currency', mods=[], socketable=True)
        for selected, used in (([], 'securable'), (self.BOTH, 'available')):
            with self.assertRaises(ValueError):
                main.price(item, 'Standard', selected, auto=True)
            self.assertEqual(req.call_args.args[1]['query']['status'], {'option': used})

    def test_side_panel_saves_setting(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'index.tsx'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('label="Instant buyout only"', src)
        self.assertIn('localStorage.setItem(instantOnlyKey,String(v))', src)
        self.assertEqual(src.count('query("auto"'), src.count('instant_only:instantOnly()'))

    def test_setting_is_independent_of_tier_default(self):
        item = dict(self.RARE, mods=[dict(self.RARE['mods'][0], tier_min=85)])
        for tier in (True, False):
            for instant in (True, False):
                steps = list(main.plans(item, dict(mods=[], tier_default=tier, instant_only=instant), True))
                self.assertEqual(steps[0][1], {'life': 85 if tier else 72})
                self.assertEqual({s[0] for s in steps}, {'securable' if instant else 'available'})


class AutoRetryTests(_NoLiveItems):
    LIFE = dict(label='+90 to maximum Life', id='life', roll=90, min=72)
    SPEED = dict(label='30% increased Movement Speed', id='ms', roll=30, min=24)
    ROLL = dict(label='50% increased Energy Shield', id='es', roll=50, min=48, variable=True, roll_lo=40, roll_hi=60)
    ON = dict(mods=[], instant_only=False)
    OFF = dict(mods=[], instant_only=False, auto_retry=False)

    def item(self, rarity, *mods):
        return dict(name='Grim Knot', base='Gold Ring', rarity=rarity, mods=list(mods))

    def test_setting_off_stops_after_the_first_search(self):
        for item in (self.item('Rare', self.LIFE, self.SPEED), self.item('Magic', self.LIFE),
                     self.item('Unique', self.ROLL), self.item('Gem'), self.item('Normal')):
            steps = list(main.plans(item, self.ON, True))
            self.assertGreater(len(steps), 1)
            self.assertEqual(list(main.plans(item, dict(self.ON, auto_retry=True), True)), steps)
            self.assertEqual(list(main.plans(item, self.OFF, True)), steps[:1])

    @patch('main.leagues', return_value=['Standard'])
    @patch('main.request', return_value={'result': []})
    def test_no_match_keeps_searched_filters_to_loosen(self, req, _):
        item = self.item('Rare', self.LIFE, self.SPEED)
        res = main.price(item, 'Standard', self.OFF, auto=True)
        self.assertEqual(req.call_count, 1)
        self.assertEqual(res['bounds'], {'life': 72, 'ms': 24})
        self.assertIn('after 1 search.', res['error'])
        res = main.price(item, 'Standard', [], auto=True)
        self.assertEqual(res['bounds'], {})
        self.assertIn('after 2 searches.', res['error'])

    def test_side_panel_saves_setting(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'index.tsx'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('label="Retry with fewer filters"', src)
        self.assertIn('localStorage.setItem(autoRetryKey,String(v))', src)
        self.assertEqual(src.count('query("auto"'), src.count('auto_retry:autoRetry()'))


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


class RepeatedModTests(_NoLiveItems):
    """A stat that appears on several affixes is one trade filter with the sum of its rolls."""
    STATS = {'result': [
        {'id': 'explicit', 'entries': [
            {'id': 'explicit.phys', 'text': '#% increased Physical Damage'},
            {'id': 'explicit.acc', 'text': '# to Accuracy Rating'},
            {'id': 'explicit.adds', 'text': 'Adds # to # Physical Damage'},
            {'id': 'explicit.life', 'text': '# to maximum Life'},
            {'id': 'explicit.str', 'text': '# to Strength'},
            {'id': 'explicit.fire', 'text': '#% to Fire Resistance'},
            {'id': 'explicit.regen', 'text': '# Life Regeneration per second'},
            {'id': 'explicit.pierce', 'text': 'Projectiles Pierce all Targets'},
            {'id': 'explicit.every', 'text': 'Gain # Rage every # seconds'},
        ]},
        {'id': 'implicit', 'entries': [
            {'id': 'implicit.life', 'text': '# to maximum Life'},
            {'id': 'implicit.str', 'text': '# to Strength'},
        ]},
        {'id': 'fractured', 'entries': [{'id': 'fractured.phys', 'text': '#% increased Physical Damage'}]},
    ]}
    HYBRID = ('{ Prefix Modifier "Merciless" (Tier: 1) }\n173(170-179)% increased Physical Damage\n'
              '{ Prefix Modifier "Dictator\'s" (Tier: 2) }\n78(75-79)% increased Physical Damage\n'
              '+175(175-200) to Accuracy Rating\n')

    def parse(self, mods, item_class='Crossbows', rarity='Rare', props=''):
        with patch('main.request', return_value=self.STATS):
            return main.parse(f'Item Class: {item_class}\nRarity: {rarity}\nTest Name\nTest Base\n--------\n'
                              f'{props}Item Level: 80\n--------\n{mods}')

    def mods(self, *args, **kw):
        return {m['id']: m for m in self.parse(*args, **kw)['mods']}

    def test_hybrid_is_one_row_with_the_sum(self):
        item = self.parse(self.HYBRID)
        self.assertEqual([m['id'] for m in item['mods']], ['explicit.phys', 'explicit.acc'])
        phys, acc = item['mods']
        self.assertEqual(phys['label'], '251% increased Physical Damage')
        self.assertEqual((phys['roll'], phys['min'], phys['parts']), (251, 200, '173 + 78'))
        self.assertEqual((phys['tier'], phys['tiers']), (1, [1, 2]))
        self.assertEqual((acc['label'], acc['roll']), ('+175 to Accuracy Rating', 175))
        self.assertNotIn('parts', acc)

    def test_search_sends_the_sum_once(self):
        _, bounds, _, _ = next(main.plans(self.parse(self.HYBRID), ['explicit.phys'], False))
        self.assertEqual(bounds['explicit.phys'], 200)
        _, bounds, _, _ = next(main.plans(self.parse(self.HYBRID), {'tier_default': False}, True))
        self.assertEqual(bounds['explicit.phys'], 200)
        _, bounds, _, _ = next(main.plans(self.parse(self.HYBRID), {'mods': ['explicit.phys'], 'percent': 60}, False))
        self.assertEqual(bounds['explicit.phys'], 150)

    def test_range_mods_add_both_ends(self):
        mod = self.mods('Adds 6 to 11 Physical Damage\nAdds 10 to 20 Physical Damage\n')['explicit.adds']
        self.assertEqual(mod['label'], 'Adds 16 to 31 Physical Damage')
        self.assertEqual((mod['lo'], mod['hi'], mod['roll']), (16, 31, 23.5))
        self.assertEqual(mod['parts'], '6 to 11 + 10 to 20')
        self.assertEqual(main.format_mod_bound(mod, main.range_query_min(16, 31, 80)),
                         'Adds 16 to 31 Physical Damage · min 13 to 25 (avg ≥ 19)')

    def test_three_sources_and_decimals(self):
        mod = self.mods('1.1 Life Regeneration per second\n2.2 Life Regeneration per second\n'
                        '3.3 Life Regeneration per second\n')['explicit.regen']
        self.assertEqual((mod['label'], mod['roll'], mod['parts']),
                         ('6.6 Life Regeneration per second', 6.6, '1.1 + 2.2 + 3.3'))

    def test_fractured_and_normal_rolls_add_up_but_implicits_do_not(self):
        mods = self.mods('+40 to maximum Life (implicit)\n--------\n+98 to maximum Life\n'
                         '100% increased Physical Damage (fractured)\n50% increased Physical Damage\n')
        self.assertEqual({k: m['roll'] for k, m in mods.items()},
                         {'implicit.life': 40, 'explicit.life': 98, 'explicit.phys': 150})

    def test_every_line_below_an_implicit_header_is_implicit(self):
        mods = self.mods('{ Implicit Modifier }\n+40(30-50) to maximum Life\n+10(5-15) to Strength\n--------\n'
                         '{ Suffix Modifier "of the Ox" (Tier: 5) }\n+20(18-22) to Strength\n')
        self.assertEqual({k: m['roll'] for k, m in mods.items()},
                         {'implicit.life': 40, 'implicit.str': 10, 'explicit.str': 20})

    def test_lines_that_cannot_be_added_are_kept_once(self):
        mods = self.mods('Projectiles Pierce all Targets\nProjectiles Pierce all Targets\n'
                         'Gain 5 Rage every 3 seconds\nGain 4 Rage every 3 seconds\n')
        self.assertIsNone(mods['explicit.pierce']['roll'])
        self.assertEqual(mods['explicit.every']['label'], 'Gain 5 Rage every 3 seconds')
        self.assertFalse(any('parts' in m for m in mods.values()))

    def test_negative_line_is_not_added(self):
        item = self.parse('+30% to Fire Resistance\n-10% to Fire Resistance\n', 'Rings')
        self.assertEqual([m['roll'] for m in item['mods']], [30])
        self.assertEqual(item['unmatched'], ['-10% to Fire Resistance'])

    def test_pseudo_totals_count_every_source_once(self):
        item = self.parse('+90 to maximum Life\n+40 to maximum Life\n+20 to Strength\n'
                          '+30% to Fire Resistance\n+12% to Fire Resistance\n', 'Rings')
        extras = {e['id']: e for e in item['extras']}
        life = extras[main.PSEUDO_IDS['life']]
        self.assertEqual(life['roll'], 90 + 40 + 2 * 20)
        self.assertEqual(life['sources'], ['explicit.life', 'explicit.str'])
        fire = extras[main.PSEUDO_IDS['ele_res']]
        self.assertEqual((fire['roll'], fire['sources']), (42, ['explicit.fire']))

    def test_weapon_dps_is_unchanged(self):
        props = 'Physical Damage: 100-200\nAttacks per Second: 2.00\n--------\n'
        dps = [next(e['roll'] for e in self.parse(mods, props=props)['extras'] if e['id'] == main.EQUIP_IDS['dps'])
               for mods in (self.HYBRID, '{ Prefix Modifier "Merciless" (Tier: 1) }\n'
                                         '251(170-279)% increased Physical Damage\n')]
        self.assertEqual(dps[0], dps[1])

    def test_unique_range_covers_all_sources(self):
        mods = self.mods('{ Unique Modifier }\n56(50-70)% increased Physical Damage\n'
                         '{ Unique Modifier }\n20% increased Physical Damage\n'
                         '{ Unique Modifier }\nAdds 1 to 15(10-20) Physical Damage\n'
                         '{ Unique Modifier }\nAdds 5(4-6) to 9(8-12) Physical Damage\n', rarity='Unique')
        phys, adds = mods['explicit.phys'], mods['explicit.adds']
        self.assertEqual((phys['roll'], phys['roll_lo'], phys['roll_hi']), (76, 70, 90))
        self.assertEqual(phys['range_text'], '76 (70–90)')
        self.assertEqual(adds['range_text'], '6 to 24 (5–7 to 18–32)')

    def test_tier_minimum_is_the_sum_of_the_lower_ends(self):
        item = self.parse(self.HYBRID)
        self.assertEqual(item['mods'][0]['tier_min'], 170 + 75)
        _, bounds, _, _ = next(main.plans(item, [], True))
        self.assertEqual(bounds['explicit.phys'], 245)

    def test_tier_minimum_never_drops_below_80_percent_of_the_sum(self):
        mod = self.mods('{ Prefix Modifier "A" (Tier: 1) }\n+150(100-150) to maximum Life\n'
                        '{ Prefix Modifier "B" (Tier: 1) }\n+50(20-50) to maximum Life\n')['explicit.life']
        self.assertEqual(mod['tier_min'], 160)

    def test_tier_minimum_of_range_mods(self):
        mod = self.mods('{ Prefix Modifier "A" (Tier: 1) }\nAdds 6(5-7) to 11(10-12) Physical Damage\n'
                        '{ Prefix Modifier "B" (Tier: 2) }\nAdds 10(9-12) to 20(18-22) Physical Damage\n')['explicit.adds']
        self.assertEqual((mod['tier_range'], mod['tier_min']), ([14, 28], 21))

    def test_pseudo_tier_minimum_includes_every_source(self):
        item = self.parse('{ Prefix Modifier "A" (Tier: 1) }\n+90(85-99) to maximum Life\n'
                          '{ Prefix Modifier "B" (Tier: 1) }\n+40(38-42) to maximum Life\n'
                          '{ Suffix Modifier "C" (Tier: 1) }\n+20(19-22) to Strength\n', 'Rings')
        life = next(e for e in item['extras'] if e['id'] == main.PSEUDO_IDS['life'])
        self.assertEqual(life['tier_min'], 85 + 38 + 2 * 19)

    def test_both_affixes_take_a_prefix_slot(self):
        item = self.parse(self.HYBRID)
        free = {e['id']: e['roll'] for e in item['extras'] if e['id'] in main.EMPTY_AFFIX_IDS.values()}
        self.assertEqual(free, {main.EMPTY_AFFIX_IDS['prefix']: 1, main.EMPTY_AFFIX_IDS['suffix']: 3})

    def test_reduced_and_increased_are_not_added(self):
        mods = [dict(id='x', label=label, roll=roll, min=None, source_tier=None, **more) for label, roll, more in (
            ('30% increased Charges', 30, {}), ('20% reduced Charges', 20, {'negated': True}))]
        merged = main.merge_repeated_mods(mods)
        self.assertEqual([(m['roll'], 'parts' in m) for m in merged], [(30, False)])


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

    def test_copy_last_error_sends_report_to_clipboard_tool(self):
        report = {'error': 'Search · HTTP 400. Invalid query.', 'log_path': '/tmp/last_error_report.txt'}
        with patch.object(main, 'last_error_report', report), \
             patch('shutil.which', side_effect=lambda name: '/usr/bin/xsel' if name == 'xsel' else None), \
             patch('main.subprocess.run') as run:
            res = asyncio.run(main.Plugin().copy_last_error())
        self.assertTrue(res['ok'])
        self.assertTrue(res['copied'])
        self.assertIn('Invalid query', res['text'])
        self.assertEqual(run.call_args.args[0][0], 'xsel')
        self.assertEqual(run.call_args.kwargs['input'], res['text'].encode('utf-8'))

    def test_copy_last_error_returns_report_without_clipboard_tool(self):
        with patch.object(main, 'last_error_report', {'error': 'Invalid query'}), \
             patch('shutil.which', return_value=None):
            res = asyncio.run(main.Plugin().copy_last_error())
        self.assertTrue(res['ok'])
        self.assertFalse(res['copied'])
        self.assertIn('Invalid query', res['text'])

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


class ChatCommandTests(unittest.TestCase):
    # US layout: '/' is unshifted, '_' is Shift + '-'.
    CODES = {0xff0d: 36, 0xffe1: 50, 0xffe3: 37, 0xffe9: 64, 0xffc2: 71, 0xffc4: 73, 0xffc6: 75, 0xffc7: 76, ord('_'): 20, ord('/'): 61}

    def setUp(self):
        self.saved = (main.active_hotkey, main.active_rune_hotkey, main.active_chat_hotkeys)
        main.active_hotkey, main.active_rune_hotkey, main.active_chat_hotkeys = 'F9', 'F10', {}

    def tearDown(self):
        main.active_hotkey, main.active_rune_hotkey, main.active_chat_hotkeys = self.saved

    def screen(self, held=(), focus=True):
        """A Hotkey on a fake X display: records injected keys and reports the held ones."""
        import ctypes
        codes = {**self.CODES, **{ord(ch): 100 + i for i, ch in enumerate('abcdefghijklmnopqrstuvwxyz')}}
        screen = object.__new__(main.Hotkey)
        screen.c, screen.d = ctypes, 1
        screen.sent, screen.held = [], set(held)

        def keymap(d, buf):
            for i in range(32):
                buf[i] = 0
            for k in screen.held:
                buf[k // 8] |= 1 << (k % 8)

        def level_sym(d, code, group, level):
            if code == 20:
                return ord('_') if level else ord('-')
            return 0 if level else next((s for s, k in codes.items() if k == code), 0)

        screen.x = types.SimpleNamespace(
            XKeysymToKeycode=lambda d, sym: codes.get(sym, 0), XkbKeycodeToKeysym=level_sym,
            XQueryKeymap=keymap, XFlush=lambda d: None)
        screen.xt = types.SimpleNamespace(XTestFakeKeyEvent=lambda d, k, down, t: screen.sent.append((k, down)))
        screen.focused = focus if callable(focus) else lambda: focus
        screen.bound_name = screen.bound_rune = ''
        screen.bound_chat = None
        screen.keys, screen.rune_key = [0, 0, 0, 0], 0
        screen.down = screen.rune_down = False
        screen.sync_key()
        return screen

    def send(self, screen, command):
        with patch('main.time.sleep'):
            return screen.send_chat(command, 73)

    def test_all_commands_are_off_by_default(self):
        self.assertEqual(asyncio.run(main.Plugin().set_chat_hotkeys({})), {})
        self.assertIsNone(self.screen(held=[73]).poll())

    def test_set_chat_hotkeys_keeps_only_known_commands_and_free_keys(self):
        p = main.Plugin()
        got = asyncio.run(p.set_chat_hotkeys({
            '/hideout': 'F7', '/exit': 'F7', '/leave': 'F9', '/guild': 'F10', '/remaining': 'F4', 'hello': 'F8'}))
        self.assertEqual(got, {'/hideout': 'F7'})
        for bad in (None, [], 'F7', {'/hideout': None}, {'/hideout': ['F7']}):
            self.assertEqual(asyncio.run(p.set_chat_hotkeys(bad)), {})

    def test_f5_is_available_for_chat_commands(self):
        self.assertEqual(asyncio.run(main.Plugin().set_chat_hotkeys({'/hideout': 'F5'})), {'/hideout': 'F5'})
        screen = self.screen()
        screen.held = {71}
        self.assertEqual(screen.poll(), '/hideout')

    def test_other_hotkeys_cannot_take_a_chat_key(self):
        p = main.Plugin()
        asyncio.run(p.set_chat_hotkeys({'/hideout': 'F7'}))
        self.assertEqual(asyncio.run(p.set_hotkey('F7')), 'F9')
        self.assertEqual(asyncio.run(p.set_rune_hotkey('F7')), 'F10')

    def test_one_press_reports_one_command(self):
        main.active_chat_hotkeys = {'/hideout': 'F7'}
        screen = self.screen()
        self.assertIsNone(screen.poll())
        screen.held = {73}
        self.assertEqual(screen.poll(), '/hideout')
        self.assertIsNone(screen.poll())
        screen.held = set()
        self.assertIsNone(screen.poll())
        screen.held = {73}
        screen.sync_edges()
        self.assertIsNone(screen.poll())

    def test_types_enter_command_enter(self):
        screen = self.screen()
        self.assertTrue(self.send(screen, '/exit'))
        keys = [36, 61, 104, 123, 108, 119, 36]
        self.assertEqual(screen.sent, [(k, down) for k in keys for down in (1, 0)])

    def test_enter_is_held_across_a_frame_and_waits_for_the_text(self):
        screen = self.screen()
        with patch('main.time.sleep', side_effect=lambda s: screen.sent.append(('sleep', s))):
            self.assertTrue(screen.send_chat('/exit', 73))
        frame = 1 / 30
        for at in [i for i, event in enumerate(screen.sent) if event == (36, 1)]:
            self.assertEqual(screen.sent[at + 1][0], 'sleep')
            self.assertGreater(screen.sent[at + 1][1], frame)
        last = max(i for i, event in enumerate(screen.sent) if event == (36, 1))
        pause = 0
        while screen.sent[last - 1][0] == 'sleep':
            last -= 1
            pause += screen.sent[last][1]
        self.assertGreater(pause, 2 * frame)
        self.assertEqual(screen.sent.count((36, 1)), 2)

    def test_shift_is_held_only_for_characters_that_need_it(self):
        screen = self.screen()
        self.assertTrue(self.send(screen, '/reset_xp'))
        at = screen.sent.index((50, 1))
        self.assertEqual(screen.sent[at:at + 4], [(50, 1), (20, 1), (20, 0), (50, 0)])
        self.assertEqual(screen.sent.count((50, 1)), 1)

    def test_sends_nothing_when_text_could_be_garbled_or_misdirected(self):
        for held in (50, 37, 64):
            screen = self.screen(held=[held])
            self.assertFalse(self.send(screen, '/hideout'))
            self.assertEqual(screen.sent, [])
        unfocused = self.screen(focus=False)
        self.assertFalse(self.send(unfocused, '/hideout'))
        self.assertEqual(unfocused.sent, [])
        screen = self.screen()
        self.assertFalse(self.send(screen, 'hello'))
        screen.x.XKeysymToKeycode = lambda d, sym: 0 if sym == ord('/') else 36
        self.assertFalse(self.send(screen, '/hideout'))
        self.assertEqual(screen.sent, [])

    def test_stops_typing_when_focus_is_lost(self):
        left = [True, True, True]
        screen = self.screen(focus=lambda: bool(left and left.pop()))
        self.assertFalse(self.send(screen, '/hideout'))
        self.assertEqual(screen.sent.count((36, 1)), 1)
        self.assertEqual(len(screen.sent) % 2, 0)

    def test_blocked_by_open_modal_or_running_check_but_not_by_a_panel(self):
        p = main.Plugin()
        self.assertTrue(main.chat_allowed(p, True))
        self.assertFalse(main.chat_allowed(p, False))
        p.panel = object()
        self.assertTrue(main.chat_allowed(p, True))
        p.modal_open = True
        self.assertFalse(main.chat_allowed(p, True))
        p.modal_open = False
        p.begin_busy()
        self.assertFalse(main.chat_allowed(p, True))

    def test_side_panel_lists_the_same_commands(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'index.tsx'), encoding='utf-8') as f:
            src = f.read()
        for command in main.CHAT_COMMANDS:
            self.assertIn(f'["{command}",', src)
        for key in main.CHAT_HOTKEYS:
            self.assertRegex(src, rf'CHAT_HOTKEY_OPTIONS=.*"{key}"')
        self.assertIn('void setChatHotkeysBackend(', src)
SEARCH_LIMITS = [(5, 10, 60), (15, 60, 300), (30, 300, 1800), (300, 21600, 3600)]
FETCH_LIMITS = [(12, 4, 10), (16, 12, 300), (50, 300, 300), (1000, 21600, 1800)]


class _TradeServer:
    """Offline stand-in for the trade site: counts requests and locks like its headers announce."""
    def __init__(self, now=1_800_000_000.0):
        self.now = now
        self.hits = {'search': [], 'fetch': []}
        self.sent = {'search': 0, 'fetch': 0}
        self.locks = 0
        self.limits = {'search': SEARCH_LIMITS, 'fetch': FETCH_LIMITS}

    def sleep(self, seconds):
        self.now += seconds

    def others(self, count, ago=0, kind='search'):
        self.hits[kind] += [self.now - ago] * count

    def open(self, req, timeout=0, context=None):
        kind = 'search' if '/search/' in req.full_url else 'fetch'
        self.sent[kind] += 1
        self.hits[kind].append(self.now)
        counts = [sum(self.now - t < period for t in self.hits[kind]) for _, period, _ in self.limits[kind]]
        broken = [lock for (most, _, lock), n in zip(self.limits[kind], counts) if n > most]
        headers = {
            'X-Rate-Limit-Policy': f'trade-{kind}-request-limit',
            'X-Rate-Limit-Ip': ','.join('%d:%d:%d' % rule for rule in self.limits[kind]),
            'X-Rate-Limit-Ip-State': ','.join(f'{n}:{rule[1]}:0' for rule, n in zip(self.limits[kind], counts)),
        }
        if broken:
            self.locks += 1
            raise main.HTTPError(req.full_url, 429, 'slow down', {**headers, 'Retry-After': str(max(broken))}, None)
        response = types.SimpleNamespace(status=200, headers=headers,
                                         read=lambda: main.json.dumps({'id': 'q', 'result': ['a']}).encode())
        return contextlib.nullcontext(response)


class TradeRateLimitTests(unittest.TestCase):
    def setUp(self):
        self.server = _TradeServer()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for p in (patch.dict(os.environ, {'DECKY_PLUGIN_RUNTIME_DIR': folder.name}),
                  patch('main.urlopen', self.server.open),
                  patch('main.time.time', lambda: self.server.now),
                  patch('main.time.monotonic', lambda: self.server.now),
                  patch('main.time.sleep', self.server.sleep)):
            p.start()
            self.addCleanup(p.stop)
        self.forget()
        self.addCleanup(self.forget)
        self.query = 0

    def forget(self):
        """What a plugin restart does to the module state."""
        main.cache.clear()
        main.wait_until.clear()
        main.trade_hits.clear()
        main.trade_rules.clear()
        main._rate_state_loaded = False

    def scan(self):
        self.query += 1
        main.request(main.TRADE + 'search/poe2/L', {'query': self.query})
        main.request(main.TRADE + f'fetch/{self.query}')

    def scans(self, count, gap):
        """Scan at a steady pace and return the messages of the refused ones."""
        refused = []
        for _ in range(count):
            try:
                self.scan()
            except ValueError as e:
                refused.append(str(e))
            self.server.now += gap
        return refused

    def test_steady_scans_never_trigger_a_lock(self):
        for gap in (3, 20):
            with self.subTest(gap=gap):
                self.forget()
                self.server.now += 30000
                self.scans(400, gap)
                self.assertEqual(self.server.locks, 0)

    def test_requests_of_other_devices_count(self):
        self.server.others(25, ago=100)
        self.assertTrue(self.scans(40, 15))
        self.assertEqual(self.server.locks, 0)

    def test_count_survives_a_restart(self):
        self.scans(24, 6)
        self.forget()
        self.scans(60, 6)
        self.assertEqual(self.server.locks, 0)

    def test_paid_search_still_loads_its_listings(self):
        self.server.others(13, ago=20)
        self.scan()
        self.assertEqual(self.server.sent, {'search': 1, 'fetch': 1})

    def test_changed_limits_are_followed(self):
        self.server.limits['search'] = [(3, 10, 60), (8, 300, 1800)]
        self.scans(100, 11)
        self.assertEqual(self.server.locks, 0)

    def test_server_count_corrects_a_count_that_is_too_high(self):
        main._rate_state_loaded = True
        main.trade_hits[('Search', 21600)] = [[self.server.now - 400, 0]] * 250
        self.scan()
        self.assertEqual(len(main.trade_hits[('Search', 21600)]), 1)

    def test_unknown_requests_never_block_longer_than_the_lock_itself(self):
        # 298 foreign requests of unknown age fill the 6 hour window.
        self.server.others(298, ago=20000)
        self.scan()
        self.assertEqual(len(self.scans(1, 0)), 1)
        self.server.now += 3601
        self.scan()
        self.assertEqual(self.server.locks, 0)

    def test_own_pause_is_named_with_its_real_length(self):
        self.scans(14, 4)
        sent = self.server.sent['search']
        message = self.scans(1, 0)[0]
        self.assertRegex(message, r'^ExileDeck pause · .*Retry in \d+s\.$')
        self.assertNotIn('lock', message.lower())
        self.assertEqual(self.server.sent['search'], sent)

    def test_lock_of_the_trade_site_is_named_with_its_end(self):
        self.server.others(30, ago=100)
        message = self.scans(2, 0)
        for text in message:
            self.assertRegex(text, r'^Trade site lock · .*Retry in 30 min \(\d\d:\d\d\)')
        self.assertIn('HTTP 429', message[0])
        self.assertEqual(self.server.sent['search'], 1)

    def test_lock_survives_a_restart(self):
        self.server.others(30, ago=100)
        self.scans(1, 0)
        self.forget()
        self.assertIn('Trade site lock', self.scans(1, 0)[0])
        self.assertEqual(self.server.sent['search'], 1)

    def test_broken_state_file_is_ignored(self):
        for text in ('{', '[]', '{"hits": 5}', '{"hits": {"Search|x": [1]}}', '{"hits": {"Search|300": ["a", [1]]}}'):
            with self.subTest(text=text):
                self.forget()
                with open(main._rate_file(), 'w', encoding='utf-8') as f:
                    f.write(text)
                self.server.now += 30000
                self.scan()

    def test_wait_text(self):
        for seconds, text in ((0.2, '1s'), (59, '59s'), (89, '89s'), (90, '2 min ('), (1800, '30 min (')):
            self.assertTrue(main.wait_text(seconds).startswith(text), (seconds, main.wait_text(seconds)))

    def test_429_never_shortens_an_announced_lock(self):
        headers = {
            'X-Rate-Limit-Ip': '5:10:60,30:300:1800',
            'X-Rate-Limit-Ip-State': '1:10:0,31:300:1800',
        }
        error = main.HTTPError(main.TRADE, 429, 'slow down', headers, None)
        with patch('main.urlopen', side_effect=error):
            with self.assertRaisesRegex(ValueError, r'Trade site lock.*31 min'):
                main.request(main.TRADE + 'search/poe2/L', {'query': 'lock'})
        self.server.now += 120
        self.forget()
        with self.assertRaisesRegex(ValueError, 'Trade site lock'):
            main.request(main.TRADE + 'search/poe2/L', {'query': 'later'})
        self.assertEqual(self.server.sent['search'], 0)

    def test_retry_after_accepts_http_dates(self):
        from email.utils import formatdate
        date = formatdate(self.server.now + 600, usegmt=True)
        self.assertEqual(main.retry_after_seconds({'Retry-After': date}), 600)
        self.assertEqual(main.retry_after_seconds({'Retry-After': 'invalid'}), 60)
        self.assertEqual(main.retry_after_seconds({}), 60)

    def test_account_limits_survive_a_restart(self):
        self.scan()
        main.update_ggg_limits('Search', {
            'X-Rate-Limit-Rules': 'ip,account',
            'X-Rate-Limit-Ip': '5:10:60',
            'X-Rate-Limit-Ip-State': '1:10:0',
            'X-Rate-Limit-Account': '2:120:300',
            'X-Rate-Limit-Account-State': '1:120:0',
        })
        main._save_rate_state()
        self.forget()
        self.server.now += 20
        with self.assertRaisesRegex(ValueError, 'ExileDeck pause'):
            main.request(main.TRADE + 'search/poe2/L', {'query': 'account'})
        self.assertEqual(self.server.sent['search'], 1)

    def test_changed_ip_limits_survive_a_restart(self):
        self.server.limits['search'] = [(2, 120, 300)]
        self.scan()
        self.forget()
        self.server.now += 20
        with self.assertRaisesRegex(ValueError, 'ExileDeck pause'):
            main.request(main.TRADE + 'search/poe2/L', {'query': 'restart'})

    def test_consecutive_searches_are_spaced_but_listings_are_not(self):
        start = self.server.now
        self.scan()
        self.assertEqual(self.server.now, start)
        self.scan()
        self.assertGreaterEqual(self.server.now - start, 1)

    def test_search_is_not_spent_while_listings_are_full(self):
        main._rate_state_loaded = True
        main.trade_hits[('Listings', 300)] = [[self.server.now, 1] for _ in range(49)]
        with self.assertRaisesRegex(ValueError, 'ExileDeck pause'):
            self.scan()
        self.assertEqual(self.server.sent['search'], 0)
