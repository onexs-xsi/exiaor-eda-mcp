"""Pinned installed font faces for explicit native-SVG export projection."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import os


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _font_faces(raw):
    from fontTools.ttLib import TTCollection, TTFont
    stream = BytesIO(raw)
    collection = TTCollection(stream, lazy=True) if raw[:4] == b'ttcf' else None
    fonts = collection.fonts if collection else [TTFont(stream, lazy=True)]
    try:
        result = []
        for index, font in enumerate(fonts):
            def names(ids):
                return sorted({record.toUnicode() for record in font['name'].names if record.nameID in ids})
            face = {'index': index, 'family_names': names((1, 16)), 'style_names': names((2, 17)),
                    'weight': int(font['OS/2'].usWeightClass),
                    'italic': bool(font['OS/2'].fsSelection & 1),
                    'tables': {name: sha256(font.reader[name]).hexdigest()
                               for name in ('name', 'cmap', 'OS/2')}}
            result.append(face)
        return result
    finally:
        if collection:
            collection.close()
        else:
            fonts[0].close()


def create_font_profile(paths, *, aliases=None, fallbacks=None):
    """Freeze bytes, complete face identities and explicitly allowed fallbacks."""
    from PySide6.QtCore import qVersion
    fonts = []
    for path in paths:
        path = Path(path).resolve()
        raw = path.read_bytes()
        if not 0 < len(raw) <= 64 * 1024 * 1024:
            raise ValueError('Font file exceeds the rendering budget')
        fonts.append({'path': str(path), 'sha256': sha256(raw).hexdigest(),
                      'bytes': len(raw), 'faces': _font_faces(raw)})
    if not 1 <= len(fonts) <= 16 or len({font['path'].casefold() for font in fonts}) != len(fonts):
        raise ValueError('Font profile requires 1..16 distinct actual font files')
    faces = [face for font in fonts for face in font['faces']]
    aliases, fallbacks = dict(aliases or {}), dict(fallbacks or {})
    for alias, target in aliases.items():
        if not any(alias in face['family_names'] and target in face['family_names'] for face in faces):
            raise ValueError('Font alias must name the same actual font face')
    families = {name for face in faces for name in face['family_names']}
    for family, targets in fallbacks.items():
        if (family not in families or not isinstance(targets, list) or not targets
                or any(target not in families for target in targets)):
            raise ValueError('Fallback families must be present in the frozen font profile')
    value = {'schema': 1, 'qt_version': qVersion(), 'fonts': fonts,
             'aliases': aliases, 'fallbacks': fallbacks}
    return {**value, 'id': fingerprint(value)}


def verified_font_bytes(profile):
    """Verify a frozen profile and return its exact bytes for Qt to load once."""
    if not isinstance(profile, dict) or profile.get('schema') != 1:
        raise ValueError('A frozen font profile is required')
    wanted = {key: value for key, value in profile.items() if key != 'id'}
    if profile.get('id') != fingerprint(wanted):
        raise ValueError('Font profile identity changed')
    result = []
    for font in profile.get('fonts', []):
        raw = Path(font['path']).read_bytes()
        if len(raw) != font['bytes'] or sha256(raw).hexdigest() != font['sha256']:
            raise ValueError('Pinned font bytes changed: ' + font['path'])
        result.append(raw)
    actual = create_font_profile([font['path'] for font in profile['fonts']],
                                 aliases=profile['aliases'], fallbacks=profile['fallbacks'])
    if actual != profile:
        raise ValueError('Font face metadata or Qt version changed')
    return result


def load_qt_fonts(profile, raw_fonts):
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QFont, QFontDatabase
    for raw in raw_fonts:
        if QFontDatabase.addApplicationFontFromData(QByteArray(raw)) < 0:
            raise ValueError('Qt rejected a pinned font file')
    for alias, target in profile['aliases'].items():
        QFont.insertSubstitution(alias, target)
    for family, targets in profile['fallbacks'].items():
        QFont.insertSubstitutions(family, targets)


def verify_text_runs(profile, segments):
    """Record actual Qt glyph-run faces; reject undeclared fallback or synthesis."""
    from PySide6.QtGui import QFont, QTextLayout
    faces = [face for font in profile['fonts'] for face in font['faces']]
    aliases = {key.casefold(): value for key, value in profile['aliases'].items()}
    fallbacks = {key.casefold(): value for key, value in profile['fallbacks'].items()}
    result = []
    for segment in segments:
        family = segment['family']
        requested = aliases.get(family.casefold(), family)
        allowed = {name.casefold() for name in (requested, *fallbacks.get(family.casefold(), []),
                                               *fallbacks.get(requested.casefold(), []))}
        candidates = [face for face in faces if requested.casefold() in {name.casefold() for name in face['family_names']}
                      and face['weight'] == segment['weight'] and face['italic'] == segment['italic']]
        if not candidates:
            raise ValueError('SVG requested font face/style is absent from the frozen profile: ' + family)
        font = QFont(family)
        font.setWeight(QFont.Weight(segment['weight']))
        font.setItalic(segment['italic'])
        font.setPixelSize(20)
        layout = QTextLayout(segment['text'], font)
        layout.beginLayout()
        while layout.createLine().isValid():
            pass
        layout.endLayout()
        runs = layout.glyphRuns()
        if not runs and segment['text'].strip():
            raise ValueError('SVG text produced no font glyph runs')
        for run in runs:
            raw_font = run.rawFont()
            actual_family = raw_font.familyName()
            if actual_family.casefold() not in allowed or 0 in run.glyphIndexes():
                raise ValueError('SVG text requires an undeclared fallback or missing glyph: ' + actual_family)
            tables = {name: sha256(bytes(raw_font.fontTable(name))).hexdigest()
                      for name in ('name', 'cmap', 'OS/2')}
            matching = [face for face in faces if actual_family.casefold() in {name.casefold() for name in face['family_names']}
                        and face['tables'] == tables and face['weight'] == segment['weight']
                        and face['italic'] == segment['italic']]
            if not matching:
                raise ValueError('Qt glyph face differs from pinned font bytes/style: ' + actual_family)
            result.append({'requested_family': family, 'family': actual_family,
                           'style': raw_font.styleName(), 'weight': int(raw_font.weight()),
                           'italic': segment['italic'], 'glyph_count': len(run.glyphIndexes()),
                           'font_tables': tables})
    return result


def _installed_font_paths():
    import winreg
    base = Path(os.environ.get('WINDIR', 'C:/Windows'))/'Fonts'
    user = Path(os.environ.get('LOCALAPPDATA', str(Path.home()/'AppData/Local')))/'Microsoft/Windows/Fonts'
    result = {}
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts')
        except OSError:
            continue
        with key:
            index = 0
            while True:
                try:
                    _, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if not isinstance(value, str):
                    continue
                path = Path(value)
                if not path.is_absolute():
                    path = base/value if (base/value).is_file() else user/value
                if path.suffix.casefold() in ('.ttf', '.otf', '.ttc', '.otc') and path.is_file():
                    path = path.resolve()
                    result[str(path).casefold()] = path
    return sorted(result.values(), key=lambda path: str(path).casefold())


def create_installed_font_profile(raw_svg):
    """Resolve current installed faces; never guess another requested family."""
    from fontTools.ttLib import TTCollection, TTFont, TTLibError
    from .native_svg_render import svg_text_segments
    segments = svg_text_segments(raw_svg)
    requested = {segment['family'] for segment in segments} or {'Arial'}
    needs_cjk_fallback = any(segment['family'].casefold() == 'arial'
                             and any(ord(char) > 127 for char in segment['text']) for segment in segments)
    needed = requested | ({'SimSun'} if needs_cjk_fallback else set())
    found, selected, aliases = set(), [], {}
    for path in _installed_font_paths():
        collection, font = None, None
        try:
            if path.suffix.casefold() in ('.ttc', '.otc'):
                collection = TTCollection(str(path), lazy=True)
                faces = collection.fonts
            else:
                font = TTFont(str(path), lazy=True)
                faces = [font]
            matched = False
            for face in faces:
                names = {record.toUnicode() for record in face['name'].names if record.nameID in (1, 16)}
                folded = {name.casefold() for name in names}
                preferred = face['name'].getDebugName(16) or face['name'].getDebugName(1)
                for family in needed:
                    if family.casefold() in folded:
                        found.add(family)
                        matched = True
                        if family in names and family != preferred:
                            aliases[family] = preferred
            if matched:
                selected.append(path)
        except (OSError, TTLibError, UnicodeError):
            # Only an actually resolved requested family may enter the profile.
            continue
        finally:
            if collection:
                collection.close()
            elif font:
                font.close()
    if needed != found:
        raise ValueError('Requested installed font families are unavailable: ' + ', '.join(sorted(needed-found)))
    fallbacks = {'Arial': ['SimSun']} if needs_cjk_fallback else {}
    return create_font_profile(selected, aliases=aliases, fallbacks=fallbacks)
