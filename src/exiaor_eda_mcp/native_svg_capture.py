"""Explicit SaveAll-backed native SVG capture with durable, one-shot evidence."""
import asyncio
import base64
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from .check_recovery import _strict_source_comparison
from .document_persistence import _current_save_scope, prepare_schematic_save
from .jobs import JobCancelled
from .native_svg_render import projection
from .native_svg_fonts import verified_font_bytes, create_installed_font_profile
from .schematic_documents import _decode_file, MAX_FILE_BYTES
from .store import now
from .workflows import plain
from .visual import valid_box


def _typed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def valid_host(host):
    if not isinstance(host, dict) or any(not isinstance(host.get(k), str) or not host[k].strip()
                                         for k in ('session', 'instance_id', 'eda_version', 'runtime')):
        return False
    if host.get('transport') == 'official-cli':
        return ('shell' not in host and 'runtime_hash' not in host
                and all(isinstance(host.get(k), str) and re.fullmatch('[a-f0-9]{64}', host[k])
                        for k in ('instance_id', 'cli_host_sha256')))
    return all(isinstance(host.get(k), str) and host[k].strip() for k in ('shell', 'runtime_hash'))


def _cli_identity(w, p):
    from . import __version__, cli_host
    session = p['session']
    peer = w.service.extensions.get(session) or {}
    render = peer.get('render_id')
    adapter = getattr(getattr(w.service, 'cli_host', None), 'adapter_sha256', None)
    host = dict(session=session, transport='official-cli', instance_id=peer.get('instance_id'),
                eda_version=peer.get('eda_version'), runtime=peer.get('version'), cli_host_sha256=adapter)
    if (peer.get('transport') != 'official-cli' or not valid_host(host)
            or type(render) is not int or host['instance_id'] != sha256(f'{session}/{render}'.encode()).hexdigest()
            or host['runtime'] != __version__ or adapter != sha256(cli_host.adapter_source().encode()).hexdigest()):
        raise ValueError('Official CLI window, runtime or adapter identity is unconfirmed')
    return host


async def _host(w, p):
    peer = w.service.extensions.get(p['session']) or {}
    if peer.get('transport') == 'official-cli':
        host = _cli_identity(w, p)
        version = await w.api(p, 'sys_Environment.getEditorCurrentVersion', [True])
        if version != host['eda_version'] or _cli_identity(w, p) != host:
            raise ValueError('Official CLI editor version or host identity changed')
        return host
    required = ('instance_id', 'version', 'shell_version', 'runtime_hash')
    if any(not isinstance(peer.get(key), str) or not peer[key] for key in required):
        raise ValueError('Complete actual host/runtime/shell identity is required')
    version = await w.api(p, 'sys_Environment.getEditorCurrentVersion', [True])
    if not isinstance(version, str) or not version.strip():
        raise ValueError('Actual EDA version is unavailable')
    return {'session': p['session'], 'instance_id': peer['instance_id'], 'eda_version': version,
            'runtime': peer['version'], 'shell': peer['shell_version'], 'runtime_hash': peer['runtime_hash']}


async def _scope_state(w, p, prepared):
    opened = [tuple(item) for item in prepared['opened']]
    expected_scope = (prepared['schematic_id'], opened)
    if await _current_save_scope(w, p) != expected_scope:
        raise ValueError('Native SVG Save All scope changed')
    pages = {}
    try:
        for doc, tab in opened:
            q = {**p, 'document_id': doc, 'kind': 'sch'}
            await w.service.activate_target(p['session'], p['project_id'], doc)
            identity = await w.check_target(q)
            if (identity.get('uuid') != doc or identity.get('parentProjectUuid') != p['project_id']
                    or identity.get('documentType') != 1 or identity.get('tabId') != tab):
                raise ValueError('Native SVG capture page/tab identity changed')
            snapshot = await w.capture(q)
            strict = _strict_source_comparison(snapshot['source'], doc)
            components = plain(await w.api(q, 'sch_PrimitiveComponent.getAll'))
            if (not isinstance(components, list) or len(components) > 250
                    or any(not isinstance(item, dict) or not isinstance(item.get('PrimitiveId'), str)
                           or not item['PrimitiveId'] for item in components)
                    or len({item['PrimitiveId'] for item in components}) != len(components)):
                raise ValueError('Complete unique native component identities are required')
            source_ids = [record['id'] for record in snapshot['records'] if record['type'] == 'COMPONENT']
            if (len(source_ids) != len(set(source_ids))
                    or set(source_ids) != {item['PrimitiveId'] for item in components}):
                raise ValueError('Native component identities differ from the complete source')
            pins = {}
            ordinary = [c['PrimitiveId'] for c in components if c.get('ComponentType') == 'part']
            calls = [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [c['PrimitiveId']]) for c in components]
            calls.extend(('sch_Primitive.getPrimitivesBBox', [[key]]) for key in ordinary)
            values = await w.api_reads(q, calls)
            if len(values) != len(calls):
                raise ValueError('Incomplete native SVG geometry reads')
            boxes = dict(zip(ordinary, map(plain, values[len(components):]), strict=True))
            for component, value in zip(components, values[:len(components)], strict=True):
                key = component['PrimitiveId']
                pins[key] = plain(value)
                if (not isinstance(pins[key], list)
                        or any(not isinstance(pin, dict) or not isinstance(pin.get('PrimitiveId'), str)
                               or not pin['PrimitiveId'] or any(type(pin.get(field)) not in (int, float)
                                     or not math.isfinite(pin[field]) for field in ('X', 'Y', 'Rotation', 'PinLength'))
                               for pin in pins[key])
                        or len({pin['PrimitiveId'] for pin in pins[key]}) != len(pins[key])):
                    raise ValueError('Complete native pin identities and geometry are required')
                if component.get('ComponentType') == 'part':
                    if not valid_box(boxes[key]):
                        raise ValueError('Complete ordinary native BBox evidence is required')
            if _strict_source_comparison((await w.capture(q))['source'], doc) != strict:
                raise ValueError('Complete source changed during native image evidence collection')
            pages[doc] = {'snapshot': snapshot, 'identity': identity, 'strict_source': strict,
                          'native': {'components': {item['PrimitiveId']: item for item in components},
                                     'all_component_pins': pins, 'ordinary_component_boxes': boxes}}
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    if await _current_save_scope(w, p) != expected_scope:
        raise ValueError('Native SVG Save All scope changed during complete capture')
    return {'schematic_id': prepared['schematic_id'], 'opened': prepared['opened'], 'pages': pages}


def _same_state(before, after):
    if before['opened'] != after['opened'] or set(before['pages']) != set(after['pages']):
        raise ValueError('Native SVG capture scope drift')
    for doc, original in before['pages'].items():
        current = after['pages'][doc]
        if (original['strict_source'] != current['strict_source']
                or original['snapshot']['fingerprint'] != current['snapshot']['fingerprint']
                or _typed(original['identity']) != _typed(current['identity'])
                or _typed(original['native']) != _typed(current['native'])):
            raise ValueError('Complete source or native identity/pin/BBox evidence changed during SVG capture: ' + doc)


async def _render_worker(contract):
    command = ([sys.executable] if getattr(sys, 'frozen', False) else
               [sys.executable, '-B', '-m', 'exiaor_eda_mcp'])
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
    process = await asyncio.create_subprocess_exec(*command, 'render-svg', '--render-contract', str(contract),
                                                  stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **flags)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    (contract.parent/'worker-stdout.json').write_bytes(stdout)
    (contract.parent/'worker-stderr.log').write_bytes(stderr)
    if process.returncode != 0:
        raise ValueError('Isolated SVG renderer failed: ' + stderr.decode('utf8', errors='replace')[-3000:])
    return json.loads((contract.parent/'render-result.json').read_text(encoding='utf8'))


async def capture_export_view(w, p):
    """Capture once; unknown host outcomes and postcheck failures never replay."""
    geometry = projection(p['region'], p['pixel_width'], p['pixel_height'])
    if not p.get('expected_fingerprint') or not p.get('schematic_id'):
        raise ValueError('Explicit schematic and current source fingerprint are required')
    profile_key = p.get('font_profile_id')
    saved_profile = w.store.get(profile_key) if profile_key else None
    if profile_key and (not saved_profile or saved_profile.get('workflow') != 'native-svg-font-profile'):
        raise ValueError('A frozen native SVG font profile is required')
    if saved_profile:
        verified_font_bytes(saved_profile['profile'])
    host = await _host(w, p)
    schematic, _ = await _current_save_scope(w, p)
    if schematic != p['schematic_id']:
        raise ValueError('Explicit schematic differs from the native active Save All scope')
    if (await w.capture(p))['fingerprint'] != p['expected_fingerprint']:
        raise ValueError('Expected native SVG source fingerprint is stale')
    prepared = await prepare_schematic_save(w, p)
    before = await _scope_state(w, p, prepared)
    for doc, state in before['pages'].items():
        backup = w.store.get(prepared['backup_ids'][doc])
        if (_strict_source_comparison(backup['source'], doc) != state['strict_source']
                or backup['fingerprint'] != state['snapshot']['fingerprint']):
            raise ValueError('Complete source changed after the fresh backup: ' + doc)
    if before['pages'][p['document_id']]['snapshot']['fingerprint'] != p['expected_fingerprint']:
        raise ValueError('Native SVG target source changed before export')
    folder = Path(w.store.directory)/'exports'/uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    result = {'state': 'capturing', 'capture_method': 'native_svg_projection', 'viewport_verified': False,
              'document': {'id': p['document_id'], 'project_id': p['project_id'], 'type': 1,
                           'tab_id': before['pages'][p['document_id']]['identity']['tabId']}, 'host': host,
              'fingerprint': p['expected_fingerprint'], 'font_profile_id': profile_key,
              'save_scope_document_ids': [doc for doc, _ in prepared['opened']],
              'backup_ids': prepared['backup_ids'], 'prepared_scope_artifact_id': prepared['artifact_id'],
              'before_scope_artifact_id': w.store.save('native-svg-scope-before', before),
              'native_dispatch': {'state': 'not_started'}, 'stages': [],
              'current_state_verified': False, 'requires_attention': True}

    def journal(stage):
        result['stage'] = stage
        key = w.store.save('native-svg-capture-stage', {'at': now(), **deepcopy(result)})
        result['stages'].append(key)

    # Host identity RPC must precede the last SaveAll scope/source check: a tab
    # can be opened during that await, so do not put it between scope and export.
    if await _host(w, p) != host:
        raise ValueError('Native host identity changed before SVG export')
    _same_state(before, await _scope_state(w, p, prepared))
    if host.get('transport') == 'official-cli' and _cli_identity(w, p) != host:
        raise ValueError('Official CLI identity changed during SVG scope verification')
    result['native_dispatch'] = {'state': 'intent', 'path': 'sch_ManufactureData.getExportDocumentFile',
                                 'save_all_side_effect': True, 'attempts': 1}
    journal('export_intent')
    try:
        value = await w.api(p, 'sch_ManufactureData.getExportDocumentFile',
                            ['native-export', 'SVG', {}, 'Current Schematic Page',
                             {'range': 'All', 'outputMethod': 'Separated sheet'}])
        ack = w.store.save('native-svg-export-native-ack', value)
        result['native_dispatch'].update(state='returned', ack_artifact_id=ack)
        journal('native_file_received')
        # Retain decodable original bytes immediately, including rejected files.
        encoded = value.get('base64') if isinstance(value, dict) else None
        if isinstance(encoded, str) and len(encoded) <= 4*((MAX_FILE_BYTES+2)//3):
            raw = base64.b64decode(encoded, validate=True)
            path = folder/'native-export.svg'
            with path.open('xb') as stream:
                stream.write(raw)
            result['native_svg'] = {'path': str(path), 'bytes': len(raw), 'sha256': sha256(raw).hexdigest(),
                                    'host_scope': value.get('export_scope')}
            journal('raw_native_svg_retained')
        _, raw, _ = _decode_file(value, 'svg', 'page', 1)
        host_scope = value.get('export_scope')
        if host_scope is not None and (not isinstance(host_scope, dict)
                or host_scope.get('requested') != 'Current Schematic Page'
                or host_scope.get('effective') not in ('Current Schematic Page', 'Current Page')):
            raise ValueError('Native SVG export file scope differs from the selected page')
        after = await _scope_state(w, p, prepared)
        result['after_scope_artifact_id'] = w.store.save('native-svg-scope-after', after)
        _same_state(before, after)
        if saved_profile is None:
            profile = create_installed_font_profile(raw)
            saved_profile = {'workflow': 'native-svg-font-profile', 'profile': profile}
            profile_key = w.store.save('native-svg-font-profile', saved_profile)
            result['font_profile_id'] = profile_key
            journal('font_profile_frozen')
        contract = {'schema': 1, 'svg_path': result['native_svg']['path'], 'svg_sha256': sha256(raw).hexdigest(),
                    'region': p['region'], 'pixel_dimensions': geometry['pixel_dimensions'],
                    'font_profile': saved_profile['profile'], 'output_png': 'rendered.png', 'output_json': 'render-result.json'}
        contract_path = folder/'render-contract.json'
        contract_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
        journal('renderer_intent')
        rendered = await _render_worker(contract_path)
        result['render_metadata_artifact_id'] = w.store.save('native-svg-render-metadata', rendered)
        if rendered.get('projection') != geometry or rendered.get('svg_sha256') != result['native_svg']['sha256']:
            raise ValueError('Native SVG worker projection/source differs from the requested capture')
        image = rendered['image']
        png = Path(image['path']).read_bytes()
        if len(png) != image['bytes'] or sha256(png).hexdigest() != image['sha256']:
            raise ValueError('Native SVG rendered image bytes changed')
        final = await _scope_state(w, p, prepared)
        result['final_scope_artifact_id'] = w.store.save('native-svg-scope-final', final)
        _same_state(before, final)
        if await _host(w, p) != host:
            raise ValueError('Native SVG host identity changed during capture')
        result.update(state='captured', image=image, projection=geometry,
                      renderer=rendered['renderer'], font_profile_sha256=rendered['font_profile_id'],
                      current_state_verified=True, requires_attention=False, visual_acceptance='needs_visual_review')
        journal('capture_verified')
    except JobCancelled:
        journal('cancelled_after_export_intent')
        raise
    except Exception as error:
        uncertain = result['native_dispatch']['state'] == 'intent'
        if uncertain:
            result['native_dispatch']['state'] = 'uncertain'
        result.update(state='capture_uncertain' if uncertain else 'capture_failed',
                      error_type=type(error).__name__, error=str(error), requires_attention=True,
                      current_state_verified=False)
        journal('capture_not_accepted')
    return {**result, 'artifact_id': w.store.save('native-svg-capture', result)}
