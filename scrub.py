"""Open-source PII scrubber and server-side double-check scanner.

Used both standalone on tester devices (manual fallback kit) and on the bot
server to double-check Luna uploads before publishing. Replaces only private
substrings Kelvaroq-style ([folder], [user], [redacted]) while keeping log
lines, module names, error codes, and benchmark numbers intact.

  python3 scrub.py run-artifacts.zip -o run-artifacts-scrubbed.zip
  python3 scrub.py --scan some.log
"""
from __future__ import annotations

import argparse
import io
import ipaddress
import json
import os
import posixpath
import re
import sys
import urllib.parse
import zipfile
from typing import Any

MAX_ZIP_BYTES = 16 * 1024 * 1024
MAX_ZIP_ENTRIES = 256
MAX_ZIP_MEMBER_BYTES = 4 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED = 24 * 1024 * 1024
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_ZIP_DEPTH = 2

# Ordered from most specific to most general so folder tokens match before bare usernames.
_WIN_QUOTED_PATH_RE = re.compile(
    r'(["\'])(?:[A-Za-z]:|(?:\\\\\\\\|\\\\|//)[^\\/\r\n"\']+)(?:\\\\|\\|/)'
    r'(?:Users|Documents and Settings)(?:\\\\|\\|/)[^"\'\r\n]+?\1',
    re.I,
)
_WIN_USER_PATH_RE = re.compile(
    r'(?:[A-Za-z]:|(?:\\\\\\\\|\\\\|//)[^\\/\s"\'<>|]+)(?:\\\\|\\|/)'
    r'(?:Users|Documents and Settings)(?:\\\\|\\|/)[^\\/:*?"<>|\r\n]+'
    r'(?:(?:\\\\|\\|/)[^\s"\'<>|]*)?',
    re.I,
)
_POSIX_QUOTED_PATH_RE = re.compile(r'(["\'])/(?:home|Users)/[^"\'\r\n]+?\1')
_POSIX_USER_PATH_RE = re.compile(r'/(?:home|Users)/[^/\s"\'<>|]+(?:/[^\s"\'<>|]*)?')
_URLENC_USER_PATH_RE = re.compile(
    r'(?i)(?:[A-Za-z]%3A%5C|%5C%5C[^%\s]+%5C|%2F)(?:Users|Documents%20and%20Settings|home)(?:%5C|%2F)[^\s"\'<>|&;]+',
)

_ENV_VALUE_KEYS = (
    'username|user_name|computername|pcname|pc_name|hostname|host_name|'
    'userdomain|serial_number|serialnumber|serial|ip_address|ipaddress|mac_address|macaddress'
)
_WIN_USER_ENV_RE = re.compile(
    rf'(?i)(["\']?(?:{_ENV_VALUE_KEYS})["\']?\s*[:=]\s*)'
    r'(?:"([^"\r\n]+)"|\'([^\'\r\n]+)\'|([^\s,;\r\n"\']+))'
)

# Bounded lookbehind guarantees O(n) evaluation even on pathological 'a.'*N inputs.
_EMAIL_RE = re.compile(
    r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}\b'
)
_DISCORD_TOKEN_RE = re.compile(r'\b[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}\b')
_WEBHOOK_RE = re.compile(
    r'(?i)https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[A-Za-z0-9_-]{20,}'
)
_PEM_KEY_RE = re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[\s\S]{0,8192}?-----END [A-Z0-9 ]*PRIVATE KEY-----)?')
_JWT_RE = re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b')
_SECRET_KV_RE = re.compile(
    r'(?i)(["\']?(?:x-api-key|api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|client[_-]?secret|password|passwd)["\']?\s*[:=]\s*)'
    r'(?:"([^"\r\n]+)"|\'([^\'\r\n]+)\'|([^\s,;\r\n"\']+))'
)
_BEARER_KEY_RE = re.compile(
    r'(?i)\b(?:(?:Bearer|Basic|Bot|Token)(?:\s+|%20)[A-Za-z0-9._~+/=-]{6,}'
    r'|sk[-_](?:live|test|proj|ant|[A-Za-z0-9_-]{2,})[A-Za-z0-9_-]{8,}'
    r'|gh[opusr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}'
    r'|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}'
    r'|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}'
    r'|ACTV-[A-F0-9]{4,8}-[A-F0-9]{4,8})\b'
)
_IPV4_RE = re.compile(r'\b(?!(?:127\.0\.0\.1|0\.0\.0\.0|255\.255\.255\.\d+)\b)(?:\d{1,3}\.){3}\d{1,3}\b')
_IPV6_CAND_RE = re.compile(r'(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[A-Za-z0-9._-]+)?(?![0-9A-Fa-f:])')
_MAC_RE = re.compile(r'\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b')

PC_INFO_PRIVATE_KEYS = {
    'pcname', 'computername', 'hostname', 'username', 'user',
    'serial', 'serialnumber', 'mac', 'macaddress', 'ip', 'ipaddress',
    'userdomain', 'home', 'userprofile',
}
TEXT_EXTS = {
    '.txt', '.log', '.json', '.csv', '.ini', '.cfg', '.conf',
    '.md', '.yaml', '.yml', '.xml', '.toml', '.properties', '.env',
    '.out', '.err', '.trace', '.stackdump', '.tsv',
}
BINARY_EXTS = {
    '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.ico',
    '.pdb', '.exe', '.dll', '.so', '.dylib', '.bin', '.dmp',
    '.zst', '.gz', '.7z', '.rar', '.tar', '.xz', '.pdf',
}


def _norm_key(key: str) -> str:
    return key.lower().replace('_', '').replace('-', '')


def _decode_text_bytes(raw: bytes) -> str:
    """Decode UTF-8 or UTF-16 (LE/BE with or without BOM) cleanly into text."""
    if raw.startswith(b'\xff\xfe') or raw.startswith(b'\xfe\xff'):
        return raw.decode('utf-16', errors='replace')
    if len(raw) >= 4:
        sample = raw[:256]
        even_nuls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nuls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        if odd_nuls > len(sample) // 6 and even_nuls == 0:
            return raw.decode('utf-16-le', errors='replace')
        if even_nuls > len(sample) // 6 and odd_nuls == 0:
            return raw.decode('utf-16-be', errors='replace')
    return raw.decode('utf-8', errors='replace')


def _scrub_ipv6(text: str) -> tuple[str, int]:
    hits = 0

    def _repl(m: re.Match[str]) -> str:
        nonlocal hits
        raw = m.group(0)
        addr_part = raw.split('%', 1)[0]
        if addr_part in ('::', '::1'):
            return raw
        try:
            ip = ipaddress.ip_address(addr_part)
        except ValueError:
            return raw
        if ip.version == 6 and not ip.is_loopback and not ip.is_unspecified:
            hits += 1
            return '[redacted]'
        return raw

    return _IPV6_CAND_RE.sub(_repl, text), hits


def _collect_private_names(val: Any, out: set[str]) -> None:
    if isinstance(val, dict):
        for k, v in val.items():
            if isinstance(k, str) and _norm_key(k) in ('username', 'user', 'pcname', 'computername', 'hostname') and isinstance(v, str):
                name = v.strip()
                if len(name) >= 3:
                    out.add(name)
            elif isinstance(v, (dict, list, tuple)):
                _collect_private_names(v, out)
    elif isinstance(val, (list, tuple)):
        for item in val:
            _collect_private_names(item, out)


def scrub_text(text: str, extra_names: tuple[str, ...] = ()) -> tuple[str, dict[str, int]]:
    """Scrub private paths, usernames, emails, tokens, and network identifiers."""
    counts: dict[str, int] = {
        'folder_paths': 0,
        'user_fields': 0,
        'emails': 0,
        'tokens': 0,
        'network_ids': 0,
    }
    # Normalize NUL-padded UTF-16 strings that survived decoding so regexes cannot be evaded.
    if '\x00' in text:
        out = text.replace('\x00', '')
    else:
        out = text

    def _count(pattern: re.Pattern[str], repl: Any, key: str, s: str) -> str:
        s_new, n = pattern.subn(repl, s)
        counts[key] += n
        return s_new

    out = _count(_WIN_QUOTED_PATH_RE, lambda m: f'{m.group(1)}[folder]{m.group(1)}', 'folder_paths', out)
    out = _count(_WIN_USER_PATH_RE, '[folder]', 'folder_paths', out)
    out = _count(_POSIX_QUOTED_PATH_RE, lambda m: f'{m.group(1)}[folder]{m.group(1)}', 'folder_paths', out)
    out = _count(_POSIX_USER_PATH_RE, '[folder]', 'folder_paths', out)
    out = _count(_URLENC_USER_PATH_RE, '[folder]', 'folder_paths', out)

    def _env_repl(m: re.Match[str]) -> str:
        prefix = m.group(1)
        if m.group(2) is not None:
            return f'{prefix}"[user]"'
        if m.group(3) is not None:
            return f"{prefix}'[user]'"
        return f'{prefix}[user]'

    out = _count(_WIN_USER_ENV_RE, _env_repl, 'user_fields', out)
    for raw_name in extra_names:
        name = (raw_name or '').strip()
        if len(name) >= 3:
            pat = re.compile(r'\b' + re.escape(name) + r'\b', re.I)
            out = _count(pat, '[user]', 'user_fields', out)

    out = _count(_PEM_KEY_RE, '[redacted]', 'tokens', out)
    out = _count(_WEBHOOK_RE, '[redacted]', 'tokens', out)
    out = _count(_DISCORD_TOKEN_RE, '[redacted]', 'tokens', out)
    out = _count(_JWT_RE, '[redacted]', 'tokens', out)

    def _secret_repl(m: re.Match[str]) -> str:
        prefix = m.group(1)
        if m.group(2) is not None:
            return f'{prefix}"[redacted]"'
        if m.group(3) is not None:
            return f"{prefix}'[redacted]'"
        return f'{prefix}[redacted]'

    out = _count(_SECRET_KV_RE, _secret_repl, 'tokens', out)
    out = _count(_BEARER_KEY_RE, '[redacted]', 'tokens', out)
    out = _count(_EMAIL_RE, '[redacted]', 'emails', out)
    out = _count(_MAC_RE, '[redacted]', 'network_ids', out)
    out = _count(_IPV4_RE, '[redacted]', 'network_ids', out)
    out, ipv6_hits = _scrub_ipv6(out)
    counts['network_ids'] += ipv6_hits
    return out, {k: v for k, v in counts.items() if v}


def scan_pii(text: str, extra_names: tuple[str, ...] = ()) -> dict[str, int]:
    """Server double-check: returns category hit counts without mutating or returning PII values."""
    _, counts = scrub_text(text, extra_names=extra_names)
    if '%' in text:
        unquoted = urllib.parse.unquote(text)
        if unquoted != text:
            _, extra_counts = scrub_text(unquoted, extra_names=extra_names)
            for k, v in extra_counts.items():
                if v > counts.get(k, 0):
                    counts[k] = v
    return counts


def _scrub_pc_info_value(val: Any, extra_names: tuple[str, ...], counts: dict[str, int]) -> Any:
    if isinstance(val, str):
        sv, c = scrub_text(val, extra_names)
        for ck, cv in c.items():
            counts[ck] = counts.get(ck, 0) + cv
        return sv
    if isinstance(val, dict):
        cleaned: dict[str, Any] = {}
        for k, v in val.items():
            if isinstance(k, str) and _norm_key(k) in PC_INFO_PRIVATE_KEYS:
                if v not in (None, '', [], {}):
                    counts['user_fields'] = counts.get('user_fields', 0) + 1
                continue
            cleaned[k] = _scrub_pc_info_value(v, extra_names, counts)
        return cleaned
    if isinstance(val, (list, tuple)):
        return [_scrub_pc_info_value(item, extra_names, counts) for item in val]
    return val


def scrub_pc_info(info: dict[str, Any], extra_names: tuple[str, ...] = ()) -> tuple[dict[str, Any], dict[str, int]]:
    """Preserve hardware specs (GPU, CPU, RAM, VRAM, OS) while removing private machine/user fields."""
    names = set(extra_names)
    _collect_private_names(info, names)
    counts: dict[str, int] = {}
    cleaned = _scrub_pc_info_value(info, tuple(sorted(names)), counts)
    return cleaned, counts


def scrub_payload(payload: Any, extra_names: tuple[str, ...] = ()) -> tuple[Any, dict[str, int]]:
    """Scrub nested JSON/dict draft payload and return (scrubbed_copy, counts)."""
    names = set(extra_names)
    _collect_private_names(payload, names)
    counts: dict[str, int] = {}
    cleaned = _scrub_pc_info_value(payload, tuple(sorted(names)), counts)
    return cleaned, counts


def scan_payload_for_pii(payload: Any, extra_names: tuple[str, ...] = ()) -> dict[str, int]:
    """Scan nested JSON/dict draft payload and return aggregated hit counts only."""
    names = set(extra_names)
    _collect_private_names(payload, names)
    name_tuple = tuple(sorted(names))
    totals: dict[str, int] = {}

    def _walk(val: Any) -> None:
        if isinstance(val, str):
            for k, v in scan_pii(val, extra_names=name_tuple).items():
                totals[k] = totals.get(k, 0) + v
        elif isinstance(val, dict):
            for k, v in val.items():
                if isinstance(k, str) and _norm_key(k) in PC_INFO_PRIVATE_KEYS and v not in (None, '', [], {}):
                    totals['user_fields'] = totals.get('user_fields', 0) + 1
                _walk(v)
        elif isinstance(val, (list, tuple)):
            for item in val:
                _walk(item)

    _walk(payload)
    return totals


def _sanitize_zip_member_name(name: str) -> str:
    norm = posixpath.normpath(name.replace('\\', '/')).lstrip('/')
    parts = [p for p in norm.split('/') if p and p not in ('.', '..')]
    if parts and len(parts[0]) == 2 and parts[0][1] == ':':
        parts = parts[1:]
    return '/'.join(parts) or 'entry'


def _scrub_zip_bytes_inner(raw_bytes: bytes, *, depth: int, budget: list[int],
                           extra_names: tuple[str, ...] = ()) -> tuple[bytes, dict[str, dict[str, int]]]:
    if len(raw_bytes) > MAX_ZIP_BYTES:
        raise ValueError(f'Archive exceeds maximum compressed size ({MAX_ZIP_BYTES} bytes).')
    if depth > MAX_ZIP_DEPTH:
        raise ValueError('Nested archive depth limit exceeded.')

    report: dict[str, dict[str, int]] = {}
    in_buf = io.BytesIO(raw_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, 'r') as zin, zipfile.ZipFile(out_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
        infos = zin.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f'Archive exceeds maximum entry count ({MAX_ZIP_ENTRIES}).')
        for item in infos:
            if item.is_dir():
                continue
            if item.file_size > MAX_ZIP_MEMBER_BYTES:
                raise ValueError(f'Archive member {item.filename!r} exceeds size limit.')
            with zin.open(item, 'r') as member:
                data = member.read(MAX_ZIP_MEMBER_BYTES + 1)
            if len(data) > MAX_ZIP_MEMBER_BYTES:
                raise ValueError(f'Archive member {item.filename!r} decompressed past limit.')
            budget[0] += len(data)
            if budget[0] > MAX_ZIP_TOTAL_UNCOMPRESSED:
                raise ValueError('Archive total uncompressed size limit exceeded.')

            safe_name = _sanitize_zip_member_name(item.filename)
            ext = os.path.splitext(safe_name)[1].lower()
            base = os.path.basename(safe_name).lower()

            if ext == '.zip':
                nested_bytes, nested_report = _scrub_zip_bytes_inner(
                    data, depth=depth + 1, budget=budget, extra_names=extra_names,
                )
                for nk, nv in nested_report.items():
                    report[f'{safe_name}/{nk}'] = nv
                data = nested_bytes
            elif base == 'pc-info.json':
                decoded = _decode_text_bytes(data)
                try:
                    parsed = json.loads(decoded)
                    if isinstance(parsed, dict):
                        cleaned, counts = scrub_pc_info(parsed, extra_names=extra_names)
                        if counts:
                            report[safe_name] = counts
                        data = json.dumps(cleaned, indent=2, ensure_ascii=False).encode('utf-8')
                    else:
                        cleaned, counts = scrub_payload(parsed, extra_names=extra_names)
                        if counts:
                            report[safe_name] = counts
                        data = json.dumps(cleaned, indent=2, ensure_ascii=False).encode('utf-8')
                except Exception:
                    text, counts = scrub_text(decoded, extra_names=extra_names)
                    if counts:
                        report[safe_name] = counts
                    data = text.encode('utf-8')
            elif ext in TEXT_EXTS or data.startswith((b'\xff\xfe', b'\xfe\xff')) or (ext not in BINARY_EXTS and b'\x00' not in data[:512]):
                text, counts = scrub_text(_decode_text_bytes(data), extra_names=extra_names)
                if counts:
                    report[safe_name] = counts
                if ext in TEXT_EXTS or counts:
                    data = text.encode('utf-8')

            out_info = zipfile.ZipInfo(filename=safe_name)
            out_info.compress_type = zipfile.ZIP_DEFLATED
            out_info.external_attr = 0o644 << 16
            zout.writestr(out_info, data)
    return out_buf.getvalue(), report


def scrub_zip_bytes(raw_bytes: bytes, extra_names: tuple[str, ...] = ()) -> tuple[bytes, dict[str, dict[str, int]]]:
    """Scrub all text/JSON entries inside a result or crash archive safely."""
    return _scrub_zip_bytes_inner(raw_bytes, depth=0, budget=[0], extra_names=extra_names)


def main() -> int:
    ap = argparse.ArgumentParser(description='Scrub private paths, usernames, and secrets from test artifacts.')
    ap.add_argument('input', help='Path to a .zip archive or text/log file')
    ap.add_argument('-o', '--output', help='Output path (defaults to <name>-scrubbed.<ext>)')
    ap.add_argument('--scan', action='store_true', help='Scan only and print PII hit counts as JSON')
    args = ap.parse_args()

    size = os.path.getsize(args.input)
    if size > MAX_FILE_BYTES:
        raise ValueError(f'Input file exceeds limit ({MAX_FILE_BYTES} bytes).')
    with open(args.input, 'rb') as f:
        raw = f.read(MAX_FILE_BYTES + 1)

    if args.input.lower().endswith('.zip'):
        if args.scan:
            _, summary = scrub_zip_bytes(raw)
            print(json.dumps(summary, indent=2))
            return 0
        out_bytes, report = scrub_zip_bytes(raw)
    else:
        text = _decode_text_bytes(raw)
        if args.scan:
            print(json.dumps(scan_pii(text), indent=2))
            return 0
        scrubbed, counts = scrub_text(text)
        out_bytes = scrubbed.encode('utf-8')
        report = {os.path.basename(args.input): counts} if counts else {}

    out_path = args.output
    if not out_path:
        root, ext = os.path.splitext(args.input)
        out_path = f'{root}-scrubbed{ext}'
    with open(out_path, 'wb') as f:
        f.write(out_bytes)
    print(json.dumps({'output': out_path, 'replacements': report}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
