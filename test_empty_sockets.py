import unittest
from unittest.mock import patch

import main
from test_main import _NoLiveItems, trade_reply

STATS = {'result': [
    {'id': 'explicit', 'entries': [
        {'id': 'explicit.stat_1509134228', 'text': '#% increased Physical Damage'},
        {'id': 'explicit.stat_3372524247', 'text': '#% to Fire Resistance'},
    ]},
    {'id': 'rune', 'entries': [{'id': 'rune.stat_1509134228', 'text': '#% increased Physical Damage'}]},
]}


def bow(damage='235-354', quality=20, sockets='S S', rune='', end='', rarity='Rare'):
    return (f"Item Class: Bows\nRarity: {rarity}\nDoom Bow\nWarmonger Bow\n--------\n"
            f"Quality: +{quality}% (augmented)\nPhysical Damage: {damage} (augmented)\n"
            f"Critical Hit Chance: 5.00%\nAttacks per Second: 1.20\n--------\n"
            + (f"Sockets: {sockets}\n--------\n" if sockets else '') + "Item Level: 82\n--------\n" + rune +
            "{ Prefix Modifier \"Cruel\" (Tier: 2) — Damage, Physical, Attack }\n"
            "154(135-154)% increased Physical Damage\n"
            "{ Prefix Modifier \"Flaring\" (Tier: 2) — Damage, Physical, Attack }\n"
            "Adds 21(18-24) to 32(30-40) Physical Damage\n" + end)


def armour(mods, sockets='S'):
    return ("Item Class: Helmets\nRarity: Rare\nDoom Crest\nHeavy Crown\n--------\nQuality: +20% (augmented)\n"
            f"Armour: 200 (augmented)\nEnergy Shield: 100 (augmented)\n--------\nSockets: {sockets}\n--------\n"
            "Item Level: 82\n--------\n" + mods)


class EmptySocketTests(_NoLiveItems):
    def parse(self, raw):
        with patch('main.request', return_value=STATS):
            return main.parse(raw)

    def potentials(self, raw):
        item = self.parse(raw)
        return item, {e['id']: e for e in item['extras']}

    def assert_no_runes(self, raw):
        item, ex = self.potentials(raw)
        self.assertNotIn('rune_potential', item)
        self.assertFalse(any('potential_note' in e for e in ex.values()))
        return ex

    def test_bow_matches_the_listed_bow_with_runes(self):
        # A listed bow with the same modifiers and two Greater Iron Runes has 268-404 damage, 403.2 DPS on trade.
        item, ex = self.potentials(bow())
        self.assertEqual(ex['equipment.pdps']['current'], 353.4)
        self.assertAlmostEqual(ex['equipment.pdps']['potential'], 403.2, delta=1)
        self.assertAlmostEqual(ex['equipment.dps']['potential'], 403.2, delta=1)
        self.assertEqual(item['rune_potential'], 2)
        self.assertEqual(ex['equipment.dps']['potential_note'], 'with 2 Greater Iron Runes')

    def test_quality_and_runes_multiply(self):
        # Without quality: 245.5 average * 1.2 speed * 1.2 quality * (254 + 36) / 254
        item, ex = self.potentials(bow('196-295', quality=0))
        self.assertAlmostEqual(ex['equipment.pdps']['potential'], 245.5 * 1.2 * 1.2 * 290 / 254, delta=1)
        self.assertEqual(ex['equipment.pdps']['potential_note'], 'at 20% quality + 2 Greater Iron Runes')

    def test_elemental_damage_gets_no_runes(self):
        raw = bow().replace('Critical Hit', 'Elemental Damage: 10-20 (augmented)\nCritical Hit', 1)
        _, ex = self.potentials(raw)
        self.assertEqual(ex['equipment.edps']['potential'], 18)
        self.assertAlmostEqual(ex['equipment.dps']['potential'], ex['equipment.pdps']['potential'] + 18, delta=0.7)

    def test_used_sockets_add_nothing(self):
        for rune in ('36% increased Physical Damage (rune)\n--------\n',   # both sockets
                     '18% increased Physical Damage (rune)\n--------\n'):  # one of two
            with self.subTest(rune=rune):
                ex = self.assert_no_runes(bow(rune=rune))
                self.assertAlmostEqual(ex['equipment.pdps']['potential'], 353.4, delta=0.7)

    def test_items_that_get_no_runes(self):
        for name, raw in (('no sockets', bow(sockets='')), ('mirrored', bow(end='--------\nMirrored\n')),
                          ('sanctified', bow(end='--------\nSanctified\n')), ('normal', bow(rarity='Normal')),
                          ('unique', bow(rarity='Unique')), ('unidentified', bow(end='--------\nUnidentified\n'))):
            with self.subTest(name):
                self.assert_no_runes(raw)

    def test_corrupted_keeps_its_quality_but_gets_runes(self):
        item, ex = self.potentials(bow('196-295', quality=0, end='--------\nCorrupted\n'))
        self.assertFalse(item['quality_potential'])
        self.assertAlmostEqual(ex['equipment.pdps']['potential'], 245.5 * 1.2 * 290 / 254, delta=1)
        self.assertEqual(ex['equipment.pdps']['potential_note'], 'with 2 Greater Iron Runes')

    def test_exceptional_base_fills_all_sockets(self):
        item, ex = self.potentials(bow(sockets='S S S'))
        self.assertEqual(item['rune_potential'], 3)
        self.assertAlmostEqual(ex['equipment.pdps']['potential'], 353.4 * 308 / 254, delta=1)

    def test_defences_use_their_own_increases(self):
        _, ex = self.potentials(armour(
            "50% increased Armour\n30% increased Armour and Energy Shield\n"
            "40% increased Global Armour, Evasion and Energy Shield\n+15% to Fire Resistance\n"))
        self.assertEqual(ex['equipment.ar']['potential'], int(200 * 198 / 180))
        self.assertEqual(ex['equipment.es']['potential'], int(100 * 148 / 130))
        self.assertEqual(ex['equipment.ar']['potential_note'], 'with 1 Greater Iron Rune')
        # one rune per socket: the resistance total stays the item's own
        self.assertEqual(ex['pseudo.pseudo_total_elemental_resistance']['roll'], 15)

    def search(self, selected, auto):
        item = self.parse(bow())
        with patch('main.leagues', return_value=['Standard']), \
             patch('main.request', side_effect=trade_reply()) as req:
            result = main.price(item, 'Standard', selected, auto=auto)
        self.assertEqual(req.call_count, 2)  # one search, one listing fetch
        return result, req.call_args_list[0].args[1]['query']['filters']['equipment_filters']['filters']

    def test_search_uses_the_value_with_runes_and_can_be_switched_off(self):
        _, filters = self.search([], True)
        self.assertEqual(filters['dps'], {'min': 322})
        _, filters = self.search(dict(mods=[], props={'equipment.dps': None}, potential_quality=False), False)
        self.assertNotEqual(filters.get('dps'), {'min': 322})


if __name__ == '__main__':
    unittest.main()
