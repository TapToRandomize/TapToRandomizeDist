import gzip
import json
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import md5
from io import SEEK_END, BytesIO
from math import ceil
from os import environ, path
from sys import argv, stdout
from traceback import format_exc

from randomtools.interface import (clean_and_write, finish_interface,
                                   get_activated_codes, get_flags, get_outfile,
                                   run_interface)
from randomtools.scriptparser import Parser
from randomtools.tablereader import (TableObject, addresses,
                                     gen_random_gravity, gen_random_normal,
                                     get_activated_patches, get_difficulty,
                                     get_global_label, get_open_file,
                                     get_psx_file_manager, get_random_degree,
                                     get_seed, mutate_normal, names,
                                     reimport_psx_file, tblpath, write_patch)
from randomtools.unpacker import Unpacker, search_nested_key
from randomtools.utils import (NamedStruct, cached_property, clached_property,
                               classproperty, read_lines_nocomment)
from randomtools.utils import utilrandom as random

VERSION = '1'
ALL_OBJECTS = None


def hexify(s):
    if isinstance(s, int):
        return f'{s:0>2x}'
    return ' '.join([f'{w:0>2x}' for w in s])


def rewrite_gameboy_header(msg):
    DESTINATION_CODE_OFFSET = 0x14a
    TITLE_OFFSET = 0x134
    TITLE_LENGTH = 0x10
    assert len(msg) <= TITLE_LENGTH
    msg = msg.encode('ascii')
    while len(msg) < TITLE_LENGTH:
        msg += b'\x00'
    HEADER_RANGE = (0x134, 0x14d)
    VERSION_OFFSET = 0x14c
    HEADER_CHECKSUM_OFFSET = 0x14d
    ROM_CHECKSUM_OFFSET = 0x14e
    f = get_open_file(get_outfile())
    f.seek(DESTINATION_CODE_OFFSET)
    f.write(b'\xab')
    f.seek(TITLE_OFFSET)
    f.write(msg)
    f.seek(VERSION_OFFSET)
    f.write(int(VERSION).to_bytes(length=1, byteorder='big'))
    f.seek(HEADER_RANGE[0])
    header = f.read(HEADER_RANGE[1]-HEADER_RANGE[0])
    header_checksum = 0x8000
    for c in header:
        header_checksum -= (c + 1)
    header_checksum &= 0xff
    f.seek(HEADER_CHECKSUM_OFFSET)
    f.write(header_checksum.to_bytes(length=1, byteorder='big'))
    f.seek(ROM_CHECKSUM_OFFSET)
    f.write(b'\x00\x00')
    f.seek(0)
    rom_checksum = 0
    while True:
        c = f.read(1)
        if c == b'':
            break
        rom_checksum += ord(c)
    f.seek(ROM_CHECKSUM_OFFSET)
    f.write((rom_checksum & 0xffff).to_bytes(length=2, byteorder='big'))


ELEMENTS = {
    0: 'Earth',
    1: 'Water',
    2: 'Fire',
    3: 'Air',
    }

SORTED_ELEMENTS = [v for (k, v) in sorted(ELEMENTS.items())]

GENUSES = {
    0: 'Robot',
    1: 'Cyborg',
    2: 'Human',
    3: 'Beast',
    4: 'Monster',
    }

EFFECT_CODES = {
    0x01: 'Fatal',
    0x02: 'Stone',
    0x03: 'Mute',
    0x04: 'Blind',
    0x05: 'Poison',
    0x06: 'Curse',
    0x07: 'Para',
    0x08: 'Sleep',
    0x09: 'Confuse',
    0x0a: 'All (ailments)',
    0x0b: 'Dahak (All ailments except Mute)',
    0x0c: 'Maitreya (All ailments except Blind)',
    0x0d: 'Fenrir (All ailments except Poison)',
    0x0e: 'Agron (All ailments except Curse)',
    0x10: 'Quake',
    0x20: 'Tornado',
    0x30: 'Fire',
    0x40: 'Ice',
    0x50: 'Thunder (Tornado & Ice)',
    0x60: 'Dragon',
    0x70: 'Holy',
    0x80: 'Drain',
    0x90: 'Damage (Physical)',
    0xA0: 'Change (All elements)',
    }


class NameMixin(TableObject):
    ALT_NAMES = {}

    TABLE = {
        0xd4: 'abcdefghijklmnopqrstuvwxyz',
        0xba: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
        0xb0: '0123456789',
        0xaf: '.',
        0xf2: '-',
        0xf3: '!',
        0xf4: '?',
        0xf5: '〇',
        0xf6: 'ｘ',
        0xff: '_',
        }

    REVERSE_TABLE = {}
    for k, v in sorted(TABLE.items()):
        for i, c in enumerate(v):
            assert c not in REVERSE_TABLE
            REVERSE_TABLE[c] = k + i

    LABELS = {
        0x88: '[ITEM]',
        0x89: '[PART]',
        0x8a: '[STON]',
        0x8b: '[PLNT]',
        0x8d: '[TRSR]',
        0x8c: '[KEY.]',
        0x8e: '[DEVC]',
        0x8f: '[UNIT]',
        0x90: '[SWD1]',
        0x91: '[SWD2]',
        0x92: '[KNFE]',
        0x93: '[NCHK]',
        0x94: '[AXE.]',
        0x95: '[CLAW]',
        0x96: '[HAMR]',
        0x97: '[LNCE]',
        0x98: '[CANE]',
        0x99: '[ARTS]',
        0x9a: '[WHIP]',
        0x9b: '[THRW]',
        0x9c: '[GUN.]',
        0x9d: '[BOW.]',
        0x9e: '[BOMB]',
        0x9f: '[RCKT]',
        0xa0: '[SPRY]',
        0xa1: '[SHLD]',
        0xa2: '[HELM]',
        0xa3: '[ARMR]',
        0xa4: '[GLVE]',
        0xa5: '[BOOT]',
        0xa6: '[XTRA]',
        0xa7: '[WHTE]',
        0xa8: '[BLCK]',
        0xa9: '[LOST]',
        0xaa: '[TENT]',
        }

    def __repr__(self):
        return f'{self.index:0>2x}:{self.name}'

    @property
    def name(self):
        if self.index in self.ALT_NAMES:
            return self.ALT_NAMES[self.index]
        return self.decode(self.name_str).strip()

    @classmethod
    def decode(self, instr):
        outstr = ''
        for c in instr:
            assert isinstance(c, int)
            if c in self.LABELS:
                outstr += self.LABELS[c]
                continue
            for k, v in self.TABLE.items():
                start = k
                finish = k + len(v)
                if start <= c < finish:
                    index = c-start
                    outstr += v[index]
                    break
            else:
                outstr += f'[{c:0>2x}]'
        return outstr

    @classmethod
    def encode(self, msg):
        msg = msg.replace(' ', '_')
        return bytes([self.REVERSE_TABLE[c] for c in msg])


class VanillaObject(TableObject):
    flag = 'v'
    flag_description = 'nothing'


class MagicCraftObject(TableObject):
    flag = 's'
    custom_random_enable = True

    RECIPES = [(a, b) for a in SORTED_ELEMENTS for b in SORTED_ELEMENTS]

    def __repr__(self):
        return f'{self.description}: {self.summary}'

    @classproperty
    def after_order(self):
        return [ShopObject]

    @classproperty
    def randomize_order(self):
        return sorted(self.every, key=lambda mco: (mco.signature, mco.index))

    @property
    def summary(self):
        if None in (self.recipe, self.item):
            return 'NULL'
        part1, part2 = self.recipe
        return f'{part1:5} + {part2:5} = {self.item.name}'

    @property
    def item(self):
        if self.spell_index > 0:
            return PriceObject.get(self.spell_index)
        return None

    def preprocess(self):
        if self.old_data['spell_index'] > 0:
            self.recipe = MagicCraftObject.RECIPES[self.index]
        else:
            self.recipe = None

    def mutate(self):
        if None in (self.recipe, self.item):
            return
        done = {mco.item for mco in self.every
                if hasattr(mco, 'mutated') and mco.item is not None}
        shop_done = {i for s in ShopObject.every for i in s.items}
        candidates = {p for p in PriceObject.every
                      if p.rank >= 0 and p.item_type == 'spell'}
        candidates -= done
        if candidates - shop_done:
            candidates -= shop_done
        candidates = sorted(candidates,
                            key=lambda i: (-i.rank, i.signature, i.index))
        chosen = gen_random_gravity(candidates,
                                    random_degree=self.random_degree)
        self.spell_index = chosen.index


class EquipmentCraftObject(TableObject):
    flag = 's'
    custom_random_enable = True

    randomselect_attributes = ['light', 'dark']

    def __repr__(self):
        return f'{self.description}: {self.summary}'

    @classproperty
    def after_order(self):
        return [ShopObject]

    @classproperty
    def randomize_order(self):
        return sorted(self.every, key=lambda eco: (eco.signature, eco.index))

    @property
    def summary(self):
        return f'{self.light} Light + {self.dark} Dark = {self.item.name}'

    @property
    def item(self):
        return PriceObject.get(self.item_index)

    def mutate(self):
        done = {eco.item for eco in self.every if hasattr(eco, 'mutated')}
        shop_done = {i for s in ShopObject.every for i in s.items}
        candidates = {p for p in PriceObject.every
                      if p.rank >= 0 and p.item_type == self.item.item_type}
        candidates -= done
        if candidates - shop_done:
            candidates -= shop_done
        candidates = sorted(candidates,
                            key=lambda i: (-i.rank, i.signature, i.index))
        chosen = gen_random_gravity(candidates,
                                    random_degree=self.random_degree)
        self.item_index = chosen.index


class ShopObject(TableObject):
    flag = 's'
    flag_description = 'shops'
    custom_random_enable = True

    def __repr__(self):
        s = self.description
        for i in self.items:
            if i is None:
                continue
            s += f'\n  {i.name:<11} {i.price:>5}'
        return s.strip()

    @property
    def description(self):
        return f'{self.index:0>2x} {self.shop_type.upper()} SHOP'

    @property
    def items(self):
        return [PriceObject.get(i) if i < PriceObject.count else None
                for i in self.item_indexes]

    @property
    def old_items(self):
        return [PriceObject.get(i) if i < PriceObject.count else None
                for i in self.old_data['item_indexes']]

    @cached_property
    def shop_type(self):
        item_types = {i.item_type for i in self.items if i is not None}
        assert len(item_types) == 1
        return item_types.pop()

    def preprocess(self):
        self.shop_type

    def update_items(self, items):
        self.item_indexes = sorted(i.index for i in items)
        while len(self.item_indexes) < 6:
            self.item_indexes.append(0xff)

    def mutate(self):
        candidates = [i for i in PriceObject.every
                      if i.item_type == self.shop_type
                      and i.rank >= 0 and i.index <= 0xd7]
        new_items = set()
        old_items = [i for i in self.items if i is not None]
        while len(new_items) < len(old_items):
            base = random.choice(old_items)
            new = base.get_similar(candidates=candidates,
                                   random_degree=self.random_degree)
            new_items.add(new)
        self.update_items(new_items)

        for i in self.items:
            if i and i.price == 0:
                candidates = sorted([i2 for i2 in PriceObject.every
                                     if 1 <= i2.rank <= 0xffff
                                     and i2.old_data['price'] > 0],
                                    key = lambda i: (-i.price, i.signature,
                                                     i.index))
                chosen = gen_random_gravity(candidates,
                                            random_degree=self.random_degree)
                i.price = chosen.old_data['price']


class SimilarityMixin:
    SIMILARITY_WEIGHTS = None
    SIMILARITY_CACHE_FILENAME = None
    SIMILARITY_CACHE = None

    @classmethod
    def similarity_initialize(self):
        if self.SIMILARITY_CACHE:
            return

        self.SIMILARITY_CACHE = {}
        if path.exists(self.SIMILARITY_CACHE_FILENAME):
            with gzip.open(self.SIMILARITY_CACHE_FILENAME) as f:
                temp = json.loads(f.read())
                for k, v in temp.items():
                    a, b = k.split('.')
                    a = int(a, 0x10)
                    b = int(b, 0x10)
                    self.SIMILARITY_CACHE[a, b] = v

        full_weight = sum(self.SIMILARITY_WEIGHTS.values())
        for k, v in self.SIMILARITY_WEIGHTS.items():
            self.SIMILARITY_WEIGHTS[k] = \
                    self.SIMILARITY_WEIGHTS[k] / full_weight

    @classmethod
    def dump_similarities(self):
        similarities = {}
        for a in self.every:
            for b in self.every:
                key = f'{a.index:x}.{b.index:x}'
                similarities[key] = a.get_similarity(b)
        with gzip.open(self.SIMILARITY_CACHE_FILENAME, 'w+') as f:
            f.write(json.dumps(similarities).encode('ascii'))

    @cached_property
    def similarity_ranked(self):
        simranked = sorted(self.every,
                           key=lambda m: (-self.get_similarity(m),
                                          m.signature, m.index))
        return simranked

    def get_deep_attr(self, attr):
        obj = self
        while '.' in attr:
            base, attr = attr.split('.', 1)
            obj = getattr(obj, base)
        return getattr(obj, attr)

    def calculate_similarity(self, other):
        raise NotImplementedError

    def get_similarity(self, other):
        if other.index < self.index:
            return other.get_similarity(self)
        self.similarity_initialize()
        if (self.index, other.index) in self.SIMILARITY_CACHE:
            return self.SIMILARITY_CACHE[self.index, other.index]
        if not hasattr(self, '_similarities'):
            self._similarities = {}
        if other in self._similarities:
            return self._similarities[other]
        similarity = self.calculate_similarity(other)
        self._similarities[other] = similarity
        return self.get_similarity(other)

    def get_similar_gravity(self, candidates=None, gravity=3):
        if candidates is None:
            candidates = self.similarity_ranked
        return gen_random_gravity(
                candidates, random_degree=self.random_degree, gravity=gravity)


class PriceObject(TableObject, SimilarityMixin):
    flag = 's'
    custom_random_enable = True

    ITEM_TYPES = {
        0x30: 'spell',
        0x78: 'weapon',
        0xc0: 'armor',
        0xd8: 'consumable',
        0xff: 'rare',
        }

    KEY_ITEMS = {0x20, 0x21, 0x25, 0xcc}
    UNKEY_ITEMS = {0xd9, 0xda, 0xdb, 0xdc, 0xdd, 0xe4,
                   0xf0, 0xf1, 0xf2, 0xf3, 0xf4}

    mutate_attributes = {'price': None}

    SIMILARITY_WEIGHTS = {
        'item_type':                    0.25,
        'prefix':                       1.0,
        'rank':                         0.5,
        'genus_affinity':               0.5,
        }

    SIMILARITY_CACHE_FILENAME = path.join(tblpath,
                                          'item.similarity_cache.json.gz')

    @classproperty
    def after_order(self):
        return [ShopObject]

    @property
    def name(self):
        if self.item_type == 'spell':
            no = SpellNameObject.get(self.index)
        else:
            no = ItemNameObject.get(self.index-0x30)
        name = no.name
        return name

    @property
    def description(self):
        return f'{self.index:0>2x} {self.rank:>5} {self.name}'

    @property
    def item_type(self):
        for key, value in sorted(self.ITEM_TYPES.items()):
            if self.index < key:
                return value

    @cached_property
    def prefix(self):
        if not self.name.startswith('['):
            return None
        assert self.name[5] == ']'
        return self.name[:6]

    @cached_property
    def prefix_class(self):
        candidates = {i for i in self.every if i.item_type == self.item_type
                      and i.prefix == self.prefix}
        return candidates

    @property
    def genus_affinity(self):
        if hasattr(self, '_genus_affinity'):
            return self._genus_affinity

        affinities = defaultdict(set)
        for m in MonsterObject.every:
            if m.drop.old_drop is not None:
                affinities[m.drop.old_drop].add(m.genus)
                affinities[m.drop.old_drop].add(m.sprite.signature)
            for category, index in m.talents.old_expanded_indexes:
                if category is True:
                    continue
                item = PriceObject.get(index)
                affinities[item].add(m.genus)
                affinities[item].add(m.sprite.signature)

        for item in PriceObject.every:
            item._genus_affinity = set()
        for item, alist in affinities.items():
            item._genus_affinity = alist
        return self.genus_affinity

    @cached_property
    def rank(self):
        if self.index in self.KEY_ITEMS:
            return -1
        if self.index in self.UNKEY_ITEMS:
            return 99999
        if self.item_type == 'rare':
            return -1
        if self.old_data['price'] == 0:
            if self not in ChestContentsObject.NONUNIQUES:
                return 99999
            return 99998
        return self.old_data['price']

    @property
    def mutate_valid(self):
        return self.rank >= 0 and self.index <= 0xd7

    def calculate_similarity(self, other):
        max_rank = max(i.rank for i in self.every)
        similarity = 0
        for attr, weight in self.SIMILARITY_WEIGHTS.items():
            a = self.get_deep_attr(attr)
            b = other.get_deep_attr(attr)
            if attr in ('item_type', 'prefix'):
                c = int(a == b)
            elif attr == 'rank':
                c = (1 - (abs(a-b) / max_rank))
            elif attr == 'genus_affinity':
                full = a | b
                both = a & b
                if full:
                    c = len(both) / len(full)
                else:
                    c = 0.5
            else:
                raise Exception(f'No handler for attr {attr}')
            similarity += c * weight
        return similarity

    def cleanup(self):
        if self.index >= 0xd8:
            # NOTE: This is actually battle program data.
            assert self.price == self.old_data['price']
            return
        if 's' not in get_flags():
            return
        if self.rank < 0:
            assert self.price == self.old_data['price']
            return
        if 'easymodo' in get_activated_codes():
            self.price = 1
            return

        self.price *= 2
        counter = 0
        while True:
            if self.price < 100 and counter >= 1:
                break
            if self.price < 10:
                break
            self.price //= 10
            counter += 1
        self.price = int(round(self.price * (10**counter) / 2))
        if self.old_data['price'] >= 5:
            self.price = max(self.price, 5)


class ChestContentsObject(TableObject):
    flag = 'c'
    flag_description = 'treasure chests'
    custom_random_enable = True

    @classproperty
    def after_order(self):
        return [MapObjectsObject]

    @classproperty
    def randomize_order(self):
        return sorted(self.every, key=lambda cc: (cc.signature, cc.index))

    @classproperty
    def done_chests(self):
        return {c.item for c in self.every
                if hasattr(c, 'mutated') and c.mutate_valid}

    @clached_property
    def CANDIDATES(self):
        candidates = {i for i in PriceObject.every if i.rank >= 0
                      and i.index not in PriceObject.KEY_ITEMS
                      and i.index not in PriceObject.UNKEY_ITEMS}
        candidates |= self.UNKEYS
        return frozenset(candidates)

    @clached_property
    def OLD_CONTENTS_POOL(self):
        return frozenset({c.item for c in self.every if c.mutate_valid})

    @clached_property
    def UNKEYS(self):
        unkeys = {i for i in PriceObject.every
                  if i.index in PriceObject.UNKEY_ITEMS}
        return frozenset(unkeys & self.OLD_CONTENTS_POOL)

    @clached_property
    def NONUNIQUES(self):
        counts = Counter(c.old_item for c in self.every)
        chestset = {k for (k, v) in counts.items() if v > 1}
        shopset = {i for s in ShopObject.every for i in s.old_items}
        dropset = {m.drop.drop for m in MonsterObject.every}
        return chestset | shopset | dropset

    @clached_property
    def UNIQUES(self):
        return frozenset(self.CANDIDATES - self.NONUNIQUES)

    @clached_property
    def RESTRICTED(self):
        chestset = {c.old_item for c in self.every}
        restricted = sorted(self.UNIQUES - chestset, key=lambda r: r.index)
        unrestrict_factor = mutate_normal(
                self.random_degree, minimum=0, maximum=1,
                random_degree=0.5, return_float=True)
        num_restrict = int(round(len(restricted) * (1-unrestrict_factor)))
        if num_restrict == 0:
            return frozenset()
        if num_restrict >= len(restricted):
            return frozenset(restricted)
        return frozenset(random.sample(restricted, num_restrict))

    @clached_property
    def WILDCARDS(self):
        return sorted(self.UNIQUES - (self.UNKEYS | self.RESTRICTED),
                      key=lambda u: u.index)

    @clached_property
    def KNOWN_CHESTS(self):
        known = set()
        for moo in MapObjectsObject.every:
            for c in moo.chests:
                known.add(c)
        return frozenset(known)

    @clached_property
    def UNKNOWN_CHESTS(self):
        return frozenset(set(self.every) - self.KNOWN_CHESTS)

    @cached_property
    def rank(self):
        if self.old_item is None:
            assert self.index == 0
            return -1

        if self.old_item.rank >= 0:
            a = self.old_item.ranked_ratio
        else:
            a = None

        map_ranks = [m.ranked_ratio for m in self.linked_maps
                     if m.rank >= 0]
        if map_ranks:
            b = sum(map_ranks) / len(map_ranks)
        else:
            b = None

        if a is None:
            a = b
        if b is None:
            b = a

        if a is None:
            return -1

        return (a * b) ** 0.5

    @cached_property
    def mutate_valid(self):
        if self.rank < 0:
            return False
        if self.old_item.rank < 0:
            return False
        if self.item is None:
            return False
        if self in self.KNOWN_CHESTS:
            return True
        return False

    @property
    def linked_maps(self):
        if hasattr(self, '_linked_maps'):
            return self._linked_maps

        links = defaultdict(set)
        for mo in MapObjectsObject.every:
            for c in mo.chests:
                links[c].add(mo)

        for c in self.every:
            c._linked_maps = set()
        for c, mos in links.items():
            c._linked_maps = mos

        return self.linked_maps

    @property
    def item(self):
        if self.index == 0:
            assert self.contents == 0xff
            return None
        return PriceObject.get(self.contents)

    @cached_property
    def old_item(self):
        if self.index == 0:
            assert self.old_data['contents'] == 0xff
            return None
        return PriceObject.get(self.old_data['contents'])

    @property
    def name(self):
        return self.item.name

    @property
    def description(self):
        return f'{self.index:0>2x}-{self.contents:0>2x}-{self.name}'

    @classmethod
    def mutate_all(self):
        super().mutate_all()
        remaining = self.UNKEYS - self.done_chests
        if remaining:
            candidates = {c for c in self.every if c.mutate_valid
                          and c.item not in self.UNKEYS}
            candidates = sorted(candidates, key=lambda c: c.index)
            chosen = random.sample(candidates, len(remaining))
            remaining = sorted(remaining, key=lambda r: r.index)
            for c, r in zip(chosen, remaining):
                c.contents = r.index

    def mutate(self):
        wildcard = random.choice(self.WILDCARDS)
        uniques = ChestContentsObject.UNKEYS | ChestContentsObject.UNIQUES
        candidates = set(self.CANDIDATES) - (self.done_chests & uniques)
        candidates.add(wildcard)
        candidates -= self.RESTRICTED
        new = self.old_item.get_similar(candidates=candidates,
                                        random_degree=self.random_degree,
                                        override_outsider=True)
        self.contents = new.index


class FormationChanceObject(TableObject):
    @classproperty
    def chances(self):
        thresholds = [fco.threshold for fco in FormationChanceObject.every]
        thresholds = [0x100] + thresholds + [0]
        chances = []
        for (a, b) in zip(thresholds, thresholds[1:]):
            chances.append((a-b) / 0x100)
            assert chances[-1] >= 0
        assert len(chances) == 7
        return chances


class FormationPackObject(TableObject):
    flag = 'f'
    custom_random_enable = True

    DONE_FORMATIONS = set()

    @clached_property
    def mutate_pool(self):
        return [f for f in FormationObject.ranked
                if not f.is_special_formation]

    @cached_property
    def rank(self):
        chances = FormationChanceObject.chances
        franks = [f.rank for f in self.formations]
        rank = 0
        for chance, frank in zip(chances, franks):
            rank += frank * (chance / 256)
        return rank

    @property
    def formations(self):
        return [FormationObject.get(fitem.formation_index)
                for fitem in self.formation_items]

    @cached_property
    def old_formations(self):
        return self.formations

    def __repr__(self):
        s = self.description
        chances = FormationChanceObject.chances
        for chance, fitem in zip(chances, self.formation_items):
            formation = FormationObject.get(fitem.formation_index)
            c = 'A' if fitem.unknown else 'B'
            chance = int(round(chance * 100))
            s += (f'\n  {chance:0>2}% {formation.index:0>2x}-{c} '
                  f'{formation.summary}')
        s += f' (VARIATION: 0x-{formation.variation+1}x)'
        return s.strip()

    def mutate(self):
        new_formations = [
                f.get_similar(candidates=self.mutate_pool, presorted=True)
                if f in self.mutate_pool else f
                for f in self.formations]
        random.shuffle(new_formations)
        for fitem, new_formation in zip(self.formation_items, new_formations):
            pack_items = new_formation.pack_items
            unknowns = sorted(pitem.unknown for pitem in pack_items)
            fitem.formation_index = new_formation.index
            fitem.unknown = random.choice(unknowns)

    def preprocess(self):
        self.old_formations


class WeaponObject(TableObject):
    flag = 'q'
    flag_description = 'equipment stats'
    custom_random_enable = True

    mutate_attributes = {
        'power': None,
        'cyborg_bonus': None,
        }

    DONE_NAMES = None

    @classproperty
    def randomize_order(self):
        return sorted(self.every, key=lambda w: (w.signature, w.index))

    @property
    def name(self):
        return ItemNameObject.get(self.index).name


class ArmorObject(TableObject):
    flag = 'q'
    custom_random_enable = True

    mutate_attributes = {
        'defense': None,
        'mdefense': None,
        'evade': None,
        'mevade': None,
        'cyborg_bonus': None,
        }

    @property
    def name(self):
        return ItemNameObject.get(self.index+WeaponObject.count).name


class MapExitsObject(TableObject):
    def __repr__(self):
        s = self.description
        for e in self.exits:
            sources = self.get_pretty_sources(e)
            s += (f'\n  {sources} -> {e.destination_map_index:0>2x}:'
                  f'{e.destination_x:0>2x},{e.destination_y:0>2x} '
                  f'Facing: {e.facing}')
        return s.strip()

    def get_pretty_sources(self, anexit):
        x_region = anexit.source_x_region
        y_region = anexit.source_y_region
        min_x = (x_region * 4) - 5
        max_x = (x_region * 4) - 2
        min_y = (y_region * 4) - 5
        max_y = (y_region * 4) - 2
        return f'{min_x:0>2x},{min_y:0>2x}..{max_x:0>2x},{max_y:0>2x}'


class MapObjectsObject(TableObject):
    class Meta(NamedStruct):
        FIELD_NAMES = ['misc_tilemap_index', 'unknown', 'formation_pack']
        FORMAT_STRING = 'B4sB'

    class Chest(NamedStruct):
        FIELD_NAMES = ['unk0', 'contents_index', 'unk2', 'unk3', 'chestsig']
        FORMAT_STRING = 'BBBB2s'

        @property
        def contents(self):
            return ChestContentsObject.get(self.contents_index)

        @property
        def description(self):
            return self.contents.description

    def __repr__(self):
        s = self.description
        for i, o in enumerate(self.objects):
            if i in self._chests:
                continue
            s = f'{s}\n{i}. {hexify(o)}'
        for chest in self._chests.values():
            s = f'{s}\nCHEST: {chest.description}'
        s = f'{s}\n{self.exits}'
        s = f'{s}\n{self.pack}'
        s = s.replace('\n', '\n  ')
        return s.strip()

    @property
    def rank(self):
        if self.pack.index == 0:
            return -1
        return self.pack.rank

    @property
    def pack(self):
        self.load_metadata()
        return FormationPackObject.get(self.metadata.formation_pack)

    @property
    def exits(self):
        return MapExitsObject.get(self.index)

    @cached_property
    def chests(self):
        self.load_metadata()
        return [c.contents for c in self._chests.values()]

    def load_metadata(self):
        if hasattr(self, 'metadata'):
            return
        self._chests = {}
        for i, o in enumerate(self.objects):
            if o.endswith(b'\x4a\x54'):
                assert i > 0
                self._chests[i] = self.Chest(o)
            if i == 0:
                self.metadata = self.Meta(o)

    def preprocess(self):
        self.load_metadata()


class MonsterSpriteObject(TableObject):
    @property
    def meta(self):
        return MonsterSpriteMetaObject.get(self.meta_index)

    @property
    def signature(self):
        return (f'{self.meta_index:0>2x}.{self.image:x},'
                f'{self.meta.pretty_dimensions},'
                f'{self.meta.unknown:x}')


class MonsterSpriteMetaObject(TableObject):
    @property
    def pretty_dimensions(self):
        assert self.always_set == 3
        assert self.never_set == 0
        width = (self.width+1) * ((self.xlarge*2)+1)
        height = (self.height+1) * ((self.xlarge*2)+1)
        return f'{width}x{height}'


class MonsterObject(TableObject, SimilarityMixin):
    flag = 'e'
    flag_description = 'enemy stats'
    custom_random_enable = True

    mutate_attributes = {
        'hp': None,
        'mp': None,
        'attack': None,
        'defense': None,
        'magic': None,
        'agility': None,
        'evade': None,
        'mdefense': None,
        'mevade': None,
        }

    #randomselect_attributes = list(mutate_attributes.keys())

    SIMILARITY_WEIGHTS = {
        'genus':                        0.5,
        'sprite.signature':             1.0,
        'drop.element':                 0.25,
        'hp_rank':                      1.0,
        'talents.old_expanded_indexes': 0.5,
        }

    SIMILARITY_CACHE_FILENAME = path.join(tblpath,
                                          'monster.similarity_cache.json.gz')

    def __repr__(self):
        talents = self.talents.summary.replace('\n', '\n  ')
        return (f'{self.index:0>2x} {self.name:8} '
                f'{GENUSES[self.genus]} {self.sprite.signature}\n'
                f'{self.converted_hp:>4} HP, {self.converted_mp:>4} MP  '
                f'({hexify(self.unknown)})\n'
                f'  DROP: {self.drop.summary}\n  {talents}')

    @property
    def converted_hp(self):
        if self.index >= 0xbb:
            return self.hp << 4
        return self.hp

    @property
    def converted_mp(self):
        if self.index >= 0xbb:
            return self.mp << 4
        return self.mp

    @cached_property
    def old_converted_hp(self):
        if self.index >= 0xbb:
            return self.old_data['hp'] << 4
        return self.old_data['hp']

    @property
    def intershuffle_valid(self):
        return self.index <= 0xb3

    @property
    def name(self):
        return MonsterNameObject.get(self.index).name

    @property
    def talents(self):
        return MonsterTalentsObject.get(self.index)

    @property
    def drop(self):
        return MonsterDropObject.get(self.index)

    @property
    def level(self):
        return self.drop.level

    @property
    def sprite(self):
        return MonsterSpriteObject.get(self.index)

    @property
    def pretty_dimensions(self):
        return self.sprite.meta.pretty_dimensions

    @property
    def pretty_element(self):
        return ELEMENTS[self.drop.element]

    @property
    def pretty_genus(self):
        return GENUSES[self.genus]

    @cached_property
    def rank(self):
        if self.index == 0xc1:
            return -1
        return self.old_converted_hp * self.drop.old_data['level']

    @cached_property
    def hp_rank(self):
        if hasattr(self, '_hp_rank'):
            return self._hp_rank
        ranked = sorted(self.every, key=lambda m: (m.old_converted_hp,
                                                   m.signature, m.index))
        for i, m in enumerate(ranked):
            m._hp_rank = i
        return self.hp_rank

    def calculate_similarity(self, other):
        max_hp = max(m.hp_rank for m in self.every)
        max_genus = max(GENUSES.keys())
        similarity = 0
        for attr, weight in self.SIMILARITY_WEIGHTS.items():
            a = self.get_deep_attr(attr)
            b = other.get_deep_attr(attr)
            if attr in ('drop.element', 'sprite.signature'):
                c = int(a == b)
            elif attr == 'genus':
                c = (1 - (abs(a-b) / max_genus))
            elif attr == 'hp_rank':
                c = (1 - (abs(a-b) / max_hp))
            elif attr == 'talents.old_expanded_indexes':
                full = a | b
                both = a & b
                c = len(both) / len(full)
            else:
                raise Exception(f'No handler for attr {attr}')
            similarity += c * weight
        return similarity

    def preprocess(self):
        for m in MonsterObject.every:
            m.similarity_ranked

    def cleanup(self):
        if 'easymodo' in get_activated_codes():
            for attr in ['mp', 'attack', 'magic', 'agility']:
                setattr(self, attr, 1)
        if self.intershuffle_valid:
            for attr in ('hp', 'mp'):
                while True:
                    value = getattr(self, attr)
                    if value > 999:
                        setattr(self, attr, 999 - abs((value-999)//2))
                    elif value < 0:
                        setattr(self, attr, abs(value) // 2)
                    else:
                        break
        else:
            for attr in self.old_data:
                value = getattr(self, attr)
                setattr(self, attr, max(value, self.old_data[attr]))


class MonsterDropObject(TableObject):
    flag = 'd'
    flag_description = 'enemy drops'
    custom_random_enable = True

    mutate_attributes = {
        'xp': None,
        'gp': None,
        }
    #randomselect_attributes = ['xp', 'gp']

    def __repr__(self):
        return f'{self.description} {self.summary}'

    @property
    def intershuffle_valid(self):
        return self.index <= 0xb3

    @property
    def summary(self):
        if self.drop_index != 0xff:
            drop_name = self.drop.name
        else:
            drop_name = 'N/A'
        return (f'{drop_name}, {self.xp} XP, {self.gp*10} GP, '
                f'({ELEMENTS[self.element]}, Lv{self.level})')

    @property
    def monster(self):
        return MonsterObject.get(self.index)

    @property
    def drop(self):
        if self.drop_index == 0xff:
            return None
        return PriceObject.get(self.drop_index)

    @cached_property
    def old_drop(self):
        if self.old_data['drop_index'] == 0xff:
            return None
        return PriceObject.get(self.old_data['drop_index'])

    def mutate(self):
        template = self.monster.get_similar_gravity(gravity=2)
        if template.drop.old_drop is None:
            self.drop_index = 0xff
        else:
            new_drop = template.drop.old_drop.get_similar_gravity(gravity=3)
            self.drop_index = new_drop.index

    def cleanup(self):
        if self.drop is not None:
            if MonsterTalentsObject.flag in get_flags():
                self.monster.talents.add_if_able(self.drop)


class MonsterTalentsObject(TableObject):
    flag = 'a'
    flag_description = 'enemy attributes/skills'
    custom_random_enable = True

    def __repr__(self):
        s = f'{self.description} ({self.talent_or_spell_bits:0>2x})'
        summary = self.summary.replace('\n', '\n  ')
        return f'{s}\n  {summary}'

    @property
    def expanded_indexes(self):
        indexes = []
        for i, talent_index in enumerate(self.talent_indexes):
            if talent_index == 0xff:
                continue
            talent_or_spell_bit = self.talent_or_spell_bits & (1 << (7-i))
            indexes.append((bool(talent_or_spell_bit), talent_index))
        return set(indexes)

    @cached_property
    def old_expanded_indexes(self):
        return self.expanded_indexes

    @property
    def summary(self):
        s = ''
        for i, talent_index in enumerate(self.talent_indexes):
            if talent_index == 0xff:
                continue
            talent_or_spell_bit = self.talent_or_spell_bits & (1 << (7-i))
            obj = PriceObject
            if talent_or_spell_bit:
                obj = TalentNameObject
            try:
                name = obj.get(talent_index).name
            except KeyError:
                name = f'UNKNOWN ({talent_or_spell_bit:0>2x})'
            s += f'{talent_index:0>2x} {name}\n'
        return s.strip()

    @property
    def monster(self):
        return MonsterObject.get(self.index)

    @classmethod
    def check_is_actionable(self, talent):
        (a, b) = talent
        return (a and b < 0x70) or (b < 0x30 and not a)

    def update_talents(self, talents):
        assert len(talents) <= 8
        self.talent_or_spell_bits = 0
        self.talent_indexes = []
        for (talent_or_spell_bit, talent_index) in talents:
            self.talent_or_spell_bits <<= 1
            self.talent_or_spell_bits |= talent_or_spell_bit
            self.talent_indexes.append(talent_index)
        while len(self.talent_indexes) < 8:
            self.talent_or_spell_bits <<= 1
            self.talent_indexes.append(0xff)

    def add_if_able(self, item_or_talent):
        if not isinstance(item_or_talent, PriceObject):
            raise NotImplementedError
        if 0xff not in self.talent_indexes:
            return
        if item_or_talent.index in self.talent_indexes:
            index = self.talent_indexes.index(item_or_talent.index)
            bit_mask = 0x80 >> index
            if not (bit_mask & self.talent_or_spell_bits):
                return
        index = self.talent_indexes.index(0xff)
        self.talent_indexes[index] = item_or_talent.index
        bit_mask = (0x80 >> index) ^ 0xff
        self.talent_or_spell_bits &= bit_mask

    def preprocess(self):
        self.old_expanded_indexes

    def mutate(self):
        candidates = self.monster.similarity_ranked
        other = gen_random_gravity(
                candidates, random_degree=self.random_degree, gravity=3)
        target_num = len(other.talents.old_expanded_indexes)
        new_talents = set()
        while True:
            if len(new_talents) >= target_num:
                actionable = any(self.check_is_actionable(t)
                                 for t in new_talents)
                if actionable:
                    break
                if len(new_talents) >= 8:
                    chosen = random.choice(sorted(new_talents))
                    new_talents.remove(chosen)
            assert len(new_talents) <= 7
            other = gen_random_gravity(
                    candidates, random_degree=self.random_degree, gravity=3)
            chosen = random.choice(sorted(other.talents.old_expanded_indexes))
            new_talents.add(chosen)
        new_talents = sorted(new_talents)
        random.shuffle(new_talents)
        x = [t for t in new_talents if self.check_is_actionable(t)]
        x1 = [(a, b) for (a, b) in x if a]
        x2 = [(a, b) for (a, b) in x if not a]
        y = [t for t in new_talents if not self.check_is_actionable(t)]
        y1 = [(a, b) for (a, b) in y if a]
        y2 = [(a, b) for (a, b) in y if not a]
        new_talents = x1 + x2 + y1 + y2
        self.update_talents(new_talents)

    def cleanup(self):
        assert len(self.talent_indexes) == 8


class FormationObject(TableObject):
    flag = 'f'
    flag_description = 'enemy formations'
    custom_random_enable = True

    DONE_MUTATIONS = set()

    def __repr__(self):
        return f'{self.description}: {self.summary}'

    @classproperty
    def randomize_order(self):
        return sorted(self.every, key=lambda f: (f.signature, f.index))

    @clached_property
    def mutate_pool(self):
        return [f for f in self.ranked if f.mutate_pool_valid]

    @cached_property
    def rank(self):
        ranks = []
        for count, monster in zip(self.counts, self.monsters):
            for i in range(count+1):
                ranks.append(monster.rank)
        return sum(ranks)

    @property
    def monsters(self):
        return [MonsterObject.get(m) for m in self.monster_indexes
                if m != 0xff]

    @property
    def old_monsters(self):
        return [MonsterObject.get(m) for m in self.old_data['monster_indexes']
                if m != 0xff]

    @property
    def pack_items(self):
        if hasattr(self, '_pack_items'):
            return self._pack_items

        pack_items = defaultdict(set)
        for fpo in FormationPackObject.every:
            for fitem in fpo.formation_items:
                formation = self.get(fitem.formation_index)
                pack_items[formation].add(fitem)

        for formation in self.every:
            formation._pack_items = set()
        for formation, pitems in pack_items.items():
            formation._pack_items = pitems

        return self.pack_items

    @property
    def summary(self):
        monster_names = [MonsterNameObject.get(m).name
                         if m < MonsterNameObject.count
                         else f'UNKNOWN {m:0>2x}'
                         for m in self.monster_indexes]
        monster_names = [f'{n} x{c+1}' for (n, c)
                         in zip(monster_names, self.counts)
                         if 'UNKNOWN ff' not in n]
        monster_names = ', '.join(monster_names)
        s = (f'{hexify(self.unknown)} {monster_names}')
        return s

    @cached_property
    def mutate_pool_valid(self):
        if any(m.rank < 0 for m in self.old_monsters):
            return False
        if any(m.pretty_dimensions in ('6x3')
               for m in self.old_monsters):
            return False
        return True

    @property
    def is_special_formation(self):
        return (self.inescapable or self.unknown)

    @cached_property
    def boss(self):
        if not self.is_special_formation:
            return None
        return max(self.old_monsters,
                   key=lambda m: (m.rank, m.signature, m.index))

    def mutate(self):
        if not self.mutate_pool_valid:
            return

        while True:
            if self.boss is not None:
                template = self
                #if self.index == 0x75 and random.choice([True, False]):
                #    template = FormationObject.get(0x74)
                #if self.index == 0x7f and random.choice([True, False]):
                #    template = FormationObject.get(0x73)
            else:
                template = self.get_similar(candidates=self.mutate_pool,
                                            override_outsider=True,
                                            wide=True, presorted=True)
            if self.boss is not None:
                assert template.boss is not None
            for attr in template.old_data:
                setattr(self, attr, deepcopy(template.old_data[attr]))
            for i, mindex in enumerate(self.monster_indexes):
                if mindex == 0xff:
                    continue
                m = MonsterObject.get(mindex)
                if m is self.boss:
                    continue
                candidates = [c for c in MonsterObject.ranked
                              if c.rank >= 0]
                if self.boss is None:
                    candidates = [c for c in candidates if
                                  c.pretty_dimensions == m.pretty_dimensions]
                    old = random.choice(self.old_monsters)
                else:
                    candidates = [c for c in candidates if
                                  c.pretty_dimensions <= m.pretty_dimensions]
                    old = m
                new = old.get_similar(candidates, override_outsider=True,
                                      allow_intershuffle_invalid=True)
                self.monster_indexes[i] = new.index
            key = (tuple(self.monsters), tuple(self.counts))
            if key not in self.DONE_MUTATIONS:
                self.DONE_MUTATIONS.add(key)
                break
            if self.is_special_formation:
                break

        if self.boss is not None:
            assert template.boss is not None
            for i, index in enumerate(template.old_data['monster_indexes']):
                if index == template.boss.index:
                    self.monster_indexes[i] = self.boss.index

    def cleanup(self):
        self.inescapable = self.old_data['inescapable']
        self.unknown = self.old_data['unknown']


class TransObject(TableObject):
    flag = 't'
    custom_random_enable = True

    REVERSE_GENUSES = {v: k for (k, v) in GENUSES.items()}
    OPPOSITE_ELEMENTS = {
        'earth': 'air',
        'water': 'fire',
        'fire': 'water',
        'air': 'earth',
        }
    ELEMENT_ORDER = [
        'earth', 'water', 'fire', 'air', 'earth_water', 'fire_air',
        ]

    RANDOMIZED_MONSTERS = False

    @property
    def description(self):
        order = [attr for attr in self.ELEMENT_ORDER if attr in self.old_data]
        s = []
        for attr in order:
            m = MonsterObject.get(getattr(self, attr))
            s.append(f'{m.name}.{m.drop.level:0>2}')
        s = ' / '.join(s)
        s = f'{self.GENUS} {self.index:0>2x}: {s}'
        return s

    @classmethod
    def randomize_monsters(self):
        signature_dict = defaultdict(set)
        for m in MonsterObject.every:
            if m.index >= 0xb4:
                continue
            m.drop.level = mutate_normal(
                m.drop.level, minimum=1, maximum=30,
                random_degree=self.random_degree**2)
            signature_dict[m.sprite.signature].add(m.genus)
        genus_dict = {}
        for key in sorted(signature_dict):
            v = signature_dict[key]
            assert len(v) == 1
            genus = GENUSES[v.pop()]
            if genus == 'Human':
                candidates = ['Human']
            elif genus in ['Robot', 'Cyborg']:
                candidates = ['Robot', 'Cyborg']
            elif genus in ['Beast', 'Monster']:
                candidates = ['Beast', 'Monster']
            else:
                raise Exception(f'Unknown genus {genus}')
            if random.random() > self.random_degree:
                candidates.insert(0, genus)
                candidates.insert(0, genus)
            genus = random.choice(candidates)
            genus = self.REVERSE_GENUSES[genus]
            assert isinstance(genus, int)
            genus_dict[key] = genus
        for m in MonsterObject.every:
            if m.sprite.signature in genus_dict:
                genus = genus_dict[m.sprite.signature]
                m.genus = genus
            old_element = self.ELEMENT_ORDER[m.drop.element]
            opposite = self.OPPOSITE_ELEMENTS[old_element]
            candidates = self.ELEMENT_ORDER[:4] * 2
            if random.random() > self.random_degree:
                candidates.remove(opposite)
                candidates = ([old_element] * 2) + candidates
            new_element = random.choice(candidates)
            m.drop.element = self.ELEMENT_ORDER.index(new_element)
        TransObject.RANDOMIZED_MONSTERS = True
        return

    @classmethod
    def randomize_all(self):
        if self.random_degree <= 0:
            return

        if not TransObject.RANDOMIZED_MONSTERS:
            TransObject.randomize_monsters()

        super().randomize_all()
        assert self.GENUS in self.REVERSE_GENUSES
        candidates = [m for m in MonsterObject.every if m.index <= 0xb3 and
                      m.genus == self.REVERSE_GENUSES[self.GENUS]]
        candidates = sorted(candidates,
                            key=lambda c: (c.drop.level, c.signature, c.index))
        for attr, _, _ in self.specs.attributes:
            subcands = [c for c in candidates
                        if c.pretty_element.lower() in attr.lower()]
            if attr in self.OPPOSITE_ELEMENTS:
                opposite = self.OPPOSITE_ELEMENTS[attr]
                backup = {c for c in candidates
                          if c.pretty_element.lower() not in (attr, opposite)}
            else:
                backup = {c for c in candidates
                          if c.pretty_element.lower() != attr}
            chosens = set()
            while True:
                if len(chosens) >= len(self.every):
                    break
                levels = {sc.drop.level for sc in chosens}
                choices = [c for c in subcands if c.drop.level not in levels]
                if not choices:
                    choices = sorted(set(backup) - chosens,
                                     key=lambda c: c.index)
                    choices = [c for c in choices
                               if c.drop.level not in levels]
                if not choices:
                    break
                chosens.add(random.choice(choices))
            chosens = sorted(chosens, key=lambda c: c.index)
            while len(chosens) < len(self.every):
                chosens.append(random.choice(chosens))
            chosens = sorted(chosens, key=lambda c: (
                c.drop.level, c.signature, c.index))
            for c, o in zip(chosens, self.every):
                setattr(o, attr, c.index)

    def cleanup(self):
        highest = self.every[-1]
        if self is not highest:
            return
        for attr in highest.old_data:
            m = MonsterObject.get(getattr(highest, attr))
            m.drop.level = 30


class TransMonsterObject(TransObject):
    GENUS = 'Monster'

class TransBeastObject(TransObject):
    GENUS = 'Beast'

class TransCyborgObject(TransObject):
    GENUS = 'Cyborg'

class TransRobotObject(TransObject):
    flag_description = 'transformations'
    GENUS = 'Robot'

class ElementMatrixObject(TableObject):
    flag = 't'
    custom_random_enable = True

    @classmethod
    def randomize_all(self):
        super().randomize_all()

        matrices = [
                [[0, 2, 3, 1],
                 [3, 1, 0, 2],
                 [1, 3, 2, 0],
                 [2, 0, 1, 3]],
                [[0, 3, 1, 2],
                 [2, 1, 3, 0],
                 [3, 0, 2, 1],
                 [1, 2, 0, 3]],
            ]

        matrix = random.choice(matrices)
        sequence = [v for row in matrix for v in row]

        assert len(sequence) == len(self.every)
        for v, emo in zip(sequence, self.every):
            emo.element = v


class TalentNameObject(NameMixin):
    ALT_NAMES = {
        0x81: '(〇Drain__)',
        0x82: '(〇Dahak__)',
        0x83: '(〇Maitrya)',
        0x84: '(〇Fenrir_)',
        0x85: '(〇Agron__)',
        0x8b: '(ｘDragon_)',
        0x8c: '(ｘHoly___)',
        }

class SpellNameObject(NameMixin): pass
class ItemNameObject(NameMixin): pass
class MonsterNameObject(NameMixin): pass


def rewrite_title_screen():
    ALL_OBJECTS = [g for g in globals().values()
                   if isinstance(g, type) and issubclass(g, TableObject)
                   and g not in [TableObject, NameMixin]]

    f = get_open_file(get_outfile())

    msg = f'v{VERSION} {get_seed()}'
    msg = ('{:^%ss}' % addresses.copyright_length).format(msg)
    if msg.endswith(' '):
        msg = ' ' + msg[:-1]
    assert len(msg) == addresses.copyright_length
    f.seek(addresses.copyright_text)
    f.write(NameMixin.encode(msg))

    msg = get_flags()
    if get_activated_codes():
        msg += '?'

    if any(hasattr(ao, 'custom_random_degree') for ao in ALL_OBJECTS):
        msg += ' ??'
    else:
        value = int(round((get_random_degree() ** 0.5) * 100))
        if value >= 100:
            value = '!!'
        msg = f'{msg} {value:0>2}'

    if any(hasattr(ao, 'custom_difficulty') for ao in ALL_OBJECTS):
        msg += ' ???'
    else:
        value = round(get_difficulty(), 1)
        msg = f'{msg} {value:0<3}'

    if len(msg) > addresses.license_length:
        msg = msg[:addresses.license_length]

    msg = ('{:^%ss}' % addresses.license_length).format(msg)
    assert len(msg) == addresses.license_length
    f.seek(addresses.license_text)
    f.write(NameMixin.encode(msg))


if __name__ == '__main__':
    try:
        print('You are using the Final Fantasy Legend III randomizer, '
              'version %s.\n' % VERSION)

        ALL_OBJECTS = [g for g in globals().values()
                       if isinstance(g, type) and issubclass(g, TableObject)
                       and g not in [TableObject, NameMixin]]
        codes = {
            'easymodo': ['easymodo'],
            }
        run_interface(ALL_OBJECTS, snes=False, codes=codes,
                      custom_degree=True, custom_difficulty=False)

        for code in sorted(get_activated_codes()):
            print(f'Code "{code}" activated.')

        for cls in [MonsterObject, PriceObject]:
            if not path.exists(cls.SIMILARITY_CACHE_FILENAME):
                cls.dump_similarities()

        clean_and_write(ALL_OBJECTS)

        rewrite_title_screen()
        rewrite_gameboy_header(f'SAGA3 {get_seed()}')

        finish_interface()

    except Exception:
        print(format_exc())
        input('Press Enter to close this program. ')
