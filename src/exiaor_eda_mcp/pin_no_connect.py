"""Change one ordinary schematic component pin's explicit NC flag, once."""
from copy import deepcopy
import math


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if key != '$handle'}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _text(value, field):
    if (not isinstance(value, str) or not value or len(value) > 128
            or value.strip() != value or any(ord(char) < 32 for char in value)):
        raise ValueError(f'{field} requires a bounded explicit identifier')
    return value


def _pins(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 2000:
        raise ValueError('The component has no bounded native pin list')
    result, numbers = {}, set()
    for pin in value:
        if not isinstance(pin, dict):
            raise ValueError('Invalid native component pin')
        identity = _text(pin.get('PrimitiveId'), 'Native pin identity')
        number = _text(pin.get('PinNumber'), 'Native pin number')
        if identity in result or number in numbers:
            raise ValueError('Native pin identity or number is not unique')
        if type(pin.get('NoConnected')) is not bool:
            raise ValueError('Native pin NC state is not explicit')
        if any(isinstance(pin.get(axis), bool) or not isinstance(pin.get(axis), (int, float))
               or not math.isfinite(pin[axis]) for axis in ('X', 'Y')):
            raise ValueError('Native pin coordinates are not finite')
        result[identity] = _plain(pin)
        numbers.add(number)
    return result


def _same_pins(before, after):
    if before.keys() != after.keys():
        return False
    for identity, old in before.items():
        new = after[identity]
        if old.keys() != new.keys():
            return False
        for key, value in old.items():
            if key in ('X', 'Y'):
                if not math.isclose(value, new[key], rel_tol=0, abs_tol=1e-6):
                    return False
            elif not _same(value, new[key]):
                return False
    return True


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(value, b[key]) for key, value in a.items())
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


class PinNoConnect:
    async def component_pin_no_connect(self, p):
        primitive = _text(p.get('primitive_id'), 'primitive_id')
        number = _text(p.get('pin_number'), 'pin_number')
        enabled = p.get('enabled', True)
        if type(enabled) is not bool:
            raise ValueError('enabled must be a boolean')
        target = await self.check_target(p)
        if target.get('documentType') != 1:
            raise ValueError('Explicit NC changes require a schematic page')

        async def read():
            component = await self.api(p, 'sch_PrimitiveComponent.get', [primitive])
            if (not isinstance(component, dict) or component.get('ComponentType') != 'part'
                    or component.get('PrimitiveId') != primitive):
                raise ValueError('NC changes require the exact ordinary component')
            pins = _pins(await self.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [primitive]))
            await self.check_target(p)
            return _plain(component), pins

        component, before = await read()
        matching = [pin for pin in before.values() if pin['PinNumber'] == number]
        if len(matching) != 1:
            raise ValueError('Requested pin number does not uniquely identify a component pin')
        selected = matching[0]
        result = {'project_id': p['project_id'], 'document_id': p['document_id'],
                  'primitive_id': primitive, 'pin_number': number, 'enabled': enabled,
                  'previous': selected['NoConnected'], 'write_attempted': False,
                  'scope': 'One explicit schematic pin NC flag; no network planning or document save'}
        if selected['NoConnected'] == enabled:
            return {**result, 'state': 'unchanged', 'changed': False, 'needs_review': False}

        backup = await self.backup(p)
        result.update(backup_id=backup['backup_id'], backup_fingerprint=backup.get('fingerprint'))
        before_id = self.store.save('component-pin-nc-before', {**result, 'component': component, 'pins': list(before.values())})
        result['before_artifact_id'] = before_id
        try:
            current_component, current_pins = await read()
            if not _same(current_component, component) or not _same_pins(before, current_pins):
                raise ValueError('Component or pin state changed during backup; no NC write was made')
            # A single host call uses the freshly measured pin coordinates. The
            # native adapter checks identity, coordinates and the returned flag.
            result['write_attempted'] = True
            returned = await self.service.call(p['session'], 'pin.no_connect', {
                'document_id': p['document_id'], 'project_id': p['project_id'],
                'component_id': primitive, 'pin_number': number,
                'x': selected['X'], 'y': selected['Y'], 'value': enabled,
            })
            if (not isinstance(returned, dict) or returned.get('PrimitiveId') != selected['PrimitiveId']
                    or returned.get('PinNumber') != number or returned.get('NoConnected') is not enabled):
                raise ValueError('Native NC response did not confirm the requested pin and flag')
            after_component, after = await read()
            result['after'] = {'component': after_component, 'pins': list(after.values())}
            expected = deepcopy(before)
            expected[selected['PrimitiveId']]['NoConnected'] = enabled
            if not _same(component, after_component) or not _same_pins(expected, after):
                raise ValueError('Native NC change altered other component/pin state or did not persist')
            result.update(state='updated', changed=True, needs_review=False,
                          verified_pin_count=len(after), preserved_other_pins=True)
        except Exception as error:
            result.update(state='needs_review', needs_review=True, changed=None,
                          error=f'{type(error).__name__}: {error}',
                          note='Backup retained. No NC write, rollback or other mutation was replayed.')
        result['artifact_id'] = self.store.save('component-pin-nc-result', result)
        return result
