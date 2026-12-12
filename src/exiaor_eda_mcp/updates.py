"""Read only locally published, immutable runtime releases; never accept a download URL."""
import hashlib
import json
from pathlib import Path
import re
import sys
from . import __version__


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError('Release version must be major.minor.patch')
    return tuple(map(int, value.split('.')))


class RuntimeFeed:
    def __init__(self, directory=None, *, profile_directory=None):
        default = Path(sys.executable).parent / 'updates' if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2] / 'dist' / __version__ / 'updates'
        self.directory = Path(directory) if directory else default
        self.signature = None
        self.release = None
        self.error = None
        self.selection = None
        self.selection_error = None
        # A backend-only deployment can keep a verified installed runtime. The
        # selection applies to exactly one backend build, never future releases.
        if directory is None and profile_directory is not None:
            selected = Path(profile_directory) / 'runtime-publication.json'
            try:
                if selected.stat().st_size > 4096:
                    raise ValueError('Runtime publication selection is too large')
                choice = json.loads(selected.read_text(encoding='utf-8'))
                if choice.get('backend_version') == __version__:
                    chosen = Path(choice['directory'])
                    if not chosen.is_absolute():
                        raise ValueError('Runtime publication directory must be absolute')
                    version(choice['version'])
                    if not re.fullmatch('[a-f0-9]{64}', choice['sha256']):
                        raise ValueError('Invalid selected runtime hash')
                    self.directory = chosen
                    self.selection = {k: choice[k] for k in ('backend_version', 'version', 'sha256')}
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                self.selection_error = str(error)

    def read(self):
        path = self.directory / 'latest.json'
        try:
            if self.selection_error:
                raise ValueError(self.selection_error)
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            if signature == self.signature:
                return self.release
            if stat.st_size > 8192:
                raise ValueError('Update manifest is too large')
            manifest = json.loads(path.read_text(encoding='utf-8'))
            version(manifest['version'])
            version(manifest['min_shell_version'])
            if self.selection and any(manifest[k] != self.selection[k] for k in ('version', 'sha256')):
                raise ValueError('Runtime publication differs from its verified selection')
            digest = manifest['sha256']
            if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
                raise ValueError('Invalid update hash')
            if manifest['filename'] != f'runtime-{digest}.js' or manifest['updater_protocol'] != 1:
                raise ValueError('Invalid update filename/protocol')
            source = self.directory / manifest['filename']
            # Also reject symlinks escaping the dedicated publication directory.
            if not source.resolve().is_relative_to(self.directory.resolve()):
                raise ValueError('Update file escapes the publication directory')
            if not 0 < source.stat().st_size <= 2 * 1024 * 1024:
                raise ValueError('Update source size is invalid')
            data = source.read_bytes()
            if len(data) != manifest['bytes'] or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('Update content does not match its manifest')
            self.release = {k: manifest[k] for k in ['version', 'sha256', 'bytes', 'updater_protocol', 'min_shell_version']}
            self.release['code'] = data.decode('utf-8')
            self.signature = signature
            self.error = None
            return self.release
        except FileNotFoundError:
            self.error = 'No complete local runtime release is published; run build-extension'
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.error = str(error)
        self.signature = None
        self.release = None
        return None

    def summary(self):
        release = self.read()
        return {'published': {k: v for k, v in release.items() if k != 'code'} if release else None,
                'error': self.error, 'directory': str(self.directory), 'selection': self.selection}
