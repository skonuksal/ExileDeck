"""Greater Iron Runes in the empty sockets of rare and magic weapons and armour.

The trade site counts the runes of a listing in its DPS and defences, so an item with empty sockets is compared
with runes added, like it is with 20% quality."""
import math
import re

RUNE_NAME = 'Greater Iron Rune'
RUNE_INCREASE = 18  # % increased Physical Damage on martial weapons, Armour, Evasion and Energy Shield on armour
DEFENCES = {'equipment.ar': 'Armour', 'equipment.ev': 'Evasion', 'equipment.es': 'Energy Shield'}

_INCREASE_RE = re.compile(r'^(\d+(?:\.\d+)?)(?:\([^)]*\))?% (increased|reduced) ([A-Za-z, ]+?)'
                          r'(?: \([a-z]+\))?(?:\s+[-\u2013\u2014]\s+Unscalable Value)?$')
# Only local modifiers: 'Global' defences or 'Evasion Rating while ...' do not match.
_DEFENCE_RE = re.compile(r'(?:Armour|Evasion(?: Rating)?|Energy Shield)'
                         r'(?:(?:, | and )(?:Armour|Evasion(?: Rating)?|Energy Shield))*')


def _lines(raw):
    return [line.strip() for line in raw.replace('\r', '').splitlines()]


def empty_sockets(item, raw):
    """Sockets to fill with runes. None once one is used: the item text does not say which sockets are still empty."""
    lines = _lines(raw)
    if item['rarity'] not in ('Rare', 'Magic') or 'Unidentified' in lines:
        return 0
    # Corrupted items still take runes. For mirrored and sanctified ones that is not confirmed.
    if 'Mirrored' in lines or 'Sanctified' in lines:
        return 0
    if any(line.endswith('(rune)') or re.match(r'\{[^"}]*\bRune\b', line) for line in lines):
        return 0
    return item.get('sockets', 0)


def local_increase(raw, name):
    """Sum of the item's own '% increased' modifiers for Physical Damage or one defence."""
    total = 0.0
    for line in _lines(raw):
        m = _INCREASE_RE.match(line)
        if not m:
            continue
        stat = m[3]
        if stat == name or (name in DEFENCES.values() and _DEFENCE_RE.fullmatch(stat) and name in stat):
            total += float(m[1]) * (1 if m[2] == 'increased' else -1)
    return total


def add_runes(item, raw, extras):
    """Raise the potential of physical DPS and defences by the runes that fit into the empty sockets."""
    count = empty_sockets(item, raw)
    if not count:
        return
    by_id = {e['id']: e for e in extras}

    def gain(name):
        # Runes add to the local increases; quality multiplies on top and is already part of the potential.
        return count * RUNE_INCREASE / (100 + local_increase(raw, name))

    changed = []
    for ident, name in DEFENCES.items():
        if ident in by_id:
            e = by_id[ident]
            changed.append((e, math.floor(e['potential'] * (1 + gain(name)) + 1e-9)))
    pdps = by_id.get('equipment.pdps')
    if pdps:
        added = pdps['potential'] * gain('Physical Damage')
        for e in (pdps, by_id['equipment.dps']):
            changed.append((e, math.floor((e['potential'] + added) * 10 + 1e-9) / 10))
    if not changed:
        return
    runes = f"{count} {RUNE_NAME}{'s' if count > 1 else ''}"
    note = f'at 20% quality + {runes}' if item.get('quality_potential') else f'with {runes}'
    for e, potential in changed:
        e['potential'] = potential
        e['potential_note'] = note
    item['rune_potential'] = count
