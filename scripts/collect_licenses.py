"""Archive installed third-party notices; not a license-compliance certification."""
import hashlib
import io
import json
import re
import shutil
import subprocess
import sysconfig
import tarfile
import zipfile
from importlib.metadata import distributions
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from bundled_licenses import fetch

ROOT = Path(__file__).resolve().parent.parent / 'licenses' / 'installed'
NAME = re.compile(r'^(licen[cs]es?|copying|copyright|notices?|authors|legal)(?:$|[. _-]|v?\d)', re.I)
CODE = {'.py', '.pyc', '.pyo', '.so', '.dll', '.js', '.c', '.h', '.class'}


def relative(value):
    p = PurePosixPath(str(value))
    if p.is_absolute() or not p.parts or '..' in p.parts or '\\' in str(value):
        raise ValueError(f'Unsafe relative path: {value!r}')
    return p


def notice_name(value):
    p = PurePosixPath(str(value))
    return bool(NAME.match(p.name)) and p.suffix.lower() not in CODE


def primary(value):
    return not PurePosixPath(str(value)).name.lower().startswith('authors')


def save(root, name, data, origin):
    p = root / relative(name)
    if not data.strip():
        raise ValueError(f'Empty notice: {origin}')
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() and p.read_bytes() != data:
        raise ValueError(f'Conflicting notices: {p}')
    p.write_bytes(data)
    return {'path': str(p.relative_to(root)), 'origin': str(origin),
            'sha256': hashlib.sha256(data).hexdigest()}


def source_notices(name, version, out, required=()):
    """Fallback only: the matching sdist is not evidence of every wheel component."""
    release = json.loads(fetch(f'https://pypi.org/pypi/{quote(name, safe="")}/{quote(version, safe="")}/json'))
    sdists = [f for f in release['urls'] if f['packagetype'] == 'sdist']
    if len(sdists) != 1:
        raise ValueError(f'Expected one source distribution, found {len(sdists)}')
    sdist = sdists[0]
    data = fetch(sdist['url'])
    digest = hashlib.sha256(data).hexdigest()
    if digest != sdist['digests']['sha256']:
        raise ValueError('Source distribution SHA-256 mismatch')
    found = []

    def add(path, contents):
        if contents.strip():
            found.append(save(out, 'source/' + str(relative(path)), contents,
                              sdist['url'] + '#' + path))

    def wanted(path):
        return notice_name(path) or any(path.endswith('/' + item) or path == item for item in required)

    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                if not member.is_dir() and wanted(member.filename):
                    add(member.filename, archive.read(member))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
            for member in archive:
                if member.isfile() and wanted(member.name):
                    with archive.extractfile(member) as file:
                        add(member.name, file.read())
    if not any(primary(f['path']) for f in found):
        raise ValueError('No license or copyright notices found in source distribution')
    return found, {'url': sdist['url'], 'sha256': digest}


def collect_python(dist, root):
    meta = dist.metadata
    name = meta['Name']
    version = dist.version
    # Use a path-safe identifier, retaining the original spelling in the report.
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name):
        raise ValueError(f'Unexpected distribution name: {name!r}')
    out = root / 'python' / name
    out.mkdir(parents=True, exist_ok=True)
    declared = meta.get_all('License-File', [])
    legacy = meta.get('License') or ''
    result = {'name': name, 'version': version,
              'metadata_version': meta.get('Metadata-Version'),
              'license_expression': meta.get('License-Expression'),
              'legacy_license': legacy,
              'license_classifiers': [s for s in meta.get_all('Classifier', []) if s.startswith('License ::')],
              'declared_files': declared, 'files': [], 'warnings': [], 'errors': []}
    files = list(dist.files or [])
    metadata = next((Path(dist.locate_file(f)).parent for f in files
                     if str(f).endswith('.dist-info/METADATA')), None)
    seen = set()
    missing_legacy = []

    def record(path, archive_name):
        path = Path(path)
        if not path.is_file():
            return False
        data = path.read_bytes()
        if not data.strip():
            return False
        if archive_name not in seen:
            result['files'].append(save(out, archive_name, data, path))
            seen.add(archive_name)
        return True

    # All files in the standardized licenses directory are notices, even if
    # their names are unusual. Also recognize legacy and vendored notices.
    if metadata and (metadata / 'licenses').is_dir():
        for path in sorted((metadata / 'licenses').rglob('*')):
            if path.is_file():
                record(path, 'installed/' + metadata.name + '/' + str(path.relative_to(metadata)))
    for f in files:
        if not notice_name(f):
            continue
        try:
            rel = str(relative(f))
        except ValueError:
            rel = 'external/' + hashlib.sha256(str(f).encode()).hexdigest() + '/' + PurePosixPath(str(f)).name
        record(dist.locate_file(f), 'installed/' + rel)

    # PEP 639 (metadata >=2.4): declared notices MUST be in dist-info/licenses.
    modern = tuple(int(x) for x in (meta.get('Metadata-Version') or '0').split('.')) >= (2, 4)
    for item in declared:
        rel = relative(item)
        if metadata and record(metadata / 'licenses' / rel,
                               'installed/' + metadata.name + '/licenses/' + str(rel)):
            continue
        if not modern and metadata and record(metadata / rel,
                                              'installed/' + metadata.name + '/' + str(rel)):
            continue
        if not modern and metadata and sum(PurePosixPath(x).name == rel.name for x in declared) == 1 and record(metadata / rel.name,
                                              'installed/' + metadata.name + '/' + rel.name):
            continue
        message = f'Declared License-File missing: {item}'
        if modern:
            result['errors'].append(message)
        else:
            missing_legacy.append(item)
            result['warnings'].append(message)

    if missing_legacy or not any(primary(f['path']) for f in result['files']):
        # Some legacy packages carry full legal text only in the License field.
        # Preserve it verbatim in the report; the heuristic is NOT legal validation.
        substantive_legacy = len(legacy.strip()) >= 300 and '\n' in legacy.strip()
        if substantive_legacy and not declared:
            result['warnings'].append('No standalone license file; retaining legacy metadata text (not validated).')
        elif not modern or not declared:
            try:
                notices, source = source_notices(name, version, out, missing_legacy)
                result['files'].extend(notices)
                result['source_fallback'] = source
                for item in missing_legacy:
                    if not any(f['path'].endswith('/' + item) for f in notices):
                        result['errors'].append(f'Declared legacy notice not recovered: {item}')
                result['warnings'].append('Notices recovered from matching PyPI source release; wheel-specific notices may differ.')
            except Exception as exc:
                result['errors'].append(f'Required notices unavailable; source fallback failed: {exc}')
    (out / 'metadata.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return result


def collect_debian(root, doc=Path('/usr/share/doc'), common=Path('/usr/share/common-licenses')):
    output = subprocess.check_output(['dpkg-query', '-W', '-f=${db:Status-Abbrev}\t${binary:Package}\t${Package}\t${Version}\n'], text=True)
    result = {'packages': [], 'common_licenses': [], 'errors': []}
    for line in output.splitlines():
        status, binary, name, version = line.split('\t')
        if status[1:2] != 'i':
            continue
        path = next((p for p in (doc / binary / 'copyright', doc / name / 'copyright') if p.is_file()), None)
        if path is None:
            result['errors'].append(f'{binary} {version}: installed Debian copyright file missing')
            continue
        record = save(root, 'debian/packages/' + binary + '/copyright', path.read_bytes(), path)
        result['packages'].append({'name': binary, 'version': version, **record})
    if not common.is_dir():
        result['errors'].append('Debian common-license directory missing')
    else:
        for path in sorted(common.iterdir()):
            if path.is_file():
                result['common_licenses'].append(save(root, 'debian/common-licenses/' + path.name, path.read_bytes(), path))
    return result


def main():
    if ROOT.exists():
        shutil.rmtree(ROOT)
    ROOT.mkdir(parents=True)
    report = {'schema_version': 1, 'python_packages': [], 'errors': [], 'warnings': []}
    for dist in sorted(distributions(), key=lambda d: d.metadata['Name'].lower()):
        result = collect_python(dist, ROOT)
        report['python_packages'].append(result)
        report['errors'].extend(f"{result['name']}: {m}" for m in result['errors'])
        report['warnings'].extend(f"{result['name']}: {m}" for m in result['warnings'])
    report['debian'] = collect_debian(ROOT)
    report['errors'].extend(report['debian']['errors'])
    runtime = Path(sysconfig.get_path('stdlib')) / 'LICENSE.txt'
    if runtime.is_file():
        report['python_runtime'] = save(ROOT, 'runtime/Python-LICENSE.txt', runtime.read_bytes(), runtime)
    else:
        report['errors'].append(f'Python runtime license missing: {runtime}')
    script_license = Path(__file__).with_name('bundled_licenses.LICENSE')
    report['collector_license'] = save(ROOT, 'automation/bundled_licenses.LICENSE', script_license.read_bytes(), script_license)
    (ROOT / 'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f"Collected notices for {len(report['python_packages'])} Python distributions and {len(report['debian']['packages'])} Debian packages")
    for warning in report['warnings']:
        print('NOTICE:', warning)
    for error in report['errors']:
        print('ERROR:', error)
    if report['errors']:
        raise SystemExit('Unresolved license collection errors; refusing to publish')


if __name__ == '__main__':
    main()
