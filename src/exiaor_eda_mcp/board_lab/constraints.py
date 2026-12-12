"""Translate named official clearances without inventing missing rule values."""
from itertools import chain
from math import isfinite

_PAIR_KEYS = {
    ('track', 'track'): 'trackToTrack',
    ('track', 'via'): 'trackToVia',
    ('pad', 'track'): 'trackToPad',
    ('fill', 'track'): 'trackToFillRegion',
    ('keepout', 'track'): 'trackToProhibitedRegion',
    ('via', 'via'): 'viaToVia',
    ('pad', 'via'): 'viaToPad',
    ('fill', 'via'): 'viaToFillRegion',
    ('fill', 'pad'): 'padToFillRegion',
    ('fill', 'fill'): 'fillRegionToFillRegion',
    ('keepout', 'via'): 'viaToProhibitedRegion',
}
_EDGE_KEYS = {'track': 'trackToBoardOutline', 'via': 'viaToBoardOutline'}


def pair_key(first, second):
    roles = ['fill' if kind in ('poured', 'artwork') else kind for kind in (first, second)]
    return _PAIR_KEYS.get(tuple(sorted(roles)))


def positive_fields(values):
    return (float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)
            and isfinite(v) and v > 0)


class BoardRules:
    def __init__(self, board):
        self.net_rules = board.rules.get('net_rules') or {}
        self.outline_slot = board.rules.get('outline_slot')
        self.hole_gap = (board.rules.get('hole_gap') or {}).get('minimum_mm')
        self.copper_zone = board.rules.get('copper_zone') or {}
        layer_gaps = (v for rule in self.net_rules.values() for layer in rule['layers'].values()
                      for v in layer['clearances_mm'].values())
        zone_gaps = (v for rule in self.copper_zone.values() for v in rule['clearances_mm'].values())
        self.maximum_clearance = max(positive_fields(chain(layer_gaps, zone_gaps, (self.hole_gap,))), default=0.0)

    def layer(self, net, layer):
        return self.net_rules.get(net, {}).get('layers', {}).get(layer, {})

    def clearance(self, key, layer, *nets):
        return max(positive_fields(self.layer(net, layer).get('clearances_mm', {}).get(key)
                                   for net in nets), default=None) if key else None

    def edge(self, kind, layer, net):
        return self.clearance(_EDGE_KEYS.get(kind), layer, net)

    def zone_clearance(self, kind, *nets):
        names = {self.net_rules.get(net, {}).get('rule_names', {}).get('safeClearance') for net in nets}
        values = (self.copper_zone.get(name, {}).get('clearances_mm', {}).get(kind) for name in names)
        return max((value for value in values if value is not None), default=None)

    def pour_edge(self, layer, net):
        if (minimum := self.zone_clearance('outline', net)) is not None:
            return minimum
        return self.clearance('fillRegionToBoardOutline', layer, net) or self.edge('via', layer, net)

    def pour_clearance(self, kind, layer, *nets):
        if (minimum := self.zone_clearance(kind, *nets)) is not None:
            return minimum
        specific = self.clearance(pair_key('poured', kind), layer, *nets)
        return specific or max(positive_fields(self.layer(net, layer).get('clearance_mm') for net in nets),
                               default=self.maximum_clearance)


def forbids(feature, kind, *, native=False):
    values = feature.native_keepout_rules if native and feature.native_keepout_rules else feature.constraints
    return kind in values or not values or (kind == 'poured' and 'pour' in values) or (
        'routing-and-fill' in values and kind in ('track', 'via', 'fill', 'poured')
    ) or ('pour-and-plane' in values and kind in ('fill', 'poured'))
