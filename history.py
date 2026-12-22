"""DPAPI-encrypted SQLite clipboard history: stores copies, searches, pins, reorders, expires items, classifies content, and generates thumbnails."""
import ctypes
import datetime
import hashlib
import hmac
import os
import sqlite3
import struct
import time
import unicodedata
import zlib
from ctypes import wintypes as w

DATA_DIR = os.path.join(os.environ['LOCALAPPDATA'], 'ClipboardHistory')
DB_PATH = os.path.join(DATA_DIR, 'history.db')
HASH_KEY_PATH = os.path.join(DATA_DIR, 'hash_key.bin')

# All copied content (text, thumbnail, raw formats) is stored as DPAPI-encrypted blobs.
# Only type, timestamps, sizes, and line counts are stored in plaintext.
SCHEMA = """
CREATE TABLE IF NOT EXISTS CLIP(
    TP_CLIP TEXT NOT NULL,
    BN_TEXT BLOB,
    BN_THUMBNAIL BLOB,
    LINE_COUNT INTEGER NOT NULL,
    IS_PINNED INTEGER NOT NULL DEFAULT 0,
    PIN_ORDER REAL,
    CREATED_AT REAL NOT NULL,
    LAST_USED_AT REAL NOT NULL,
    BYTE_COUNT INTEGER NOT NULL,
    CONTENT_HASH TEXT NOT NULL UNIQUE,
    ID_CLIP INTEGER PRIMARY KEY AUTOINCREMENT);
CREATE TABLE IF NOT EXISTS FORMAT(
    FORMAT_NAME TEXT NOT NULL,
    BN_DATA BLOB NOT NULL,
    FORMAT_SEQ INTEGER NOT NULL,
    ID_CLIP INTEGER NOT NULL REFERENCES CLIP(ID_CLIP) ON DELETE CASCADE,
    PRIMARY KEY(ID_CLIP, FORMAT_SEQ));
CREATE INDEX IF NOT EXISTS IX_CLIP_USAGE ON CLIP(IS_PINNED, LAST_USED_AT);
"""

TABLE_FORMATS = {'Csv', 'Biff12', 'Biff8', 'XML Spreadsheet'}
SEARCH_TEXT_LIMIT = 20_000  # Full text lives in CF_UNICODETEXT; this slice powers previews and search.

# ---------- DPAPI: only this Windows user on this machine can decrypt ----------
_crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)


class _BLOB(ctypes.Structure):
    _fields_ = [('cbData', w.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


for _name in ('CryptProtectData', 'CryptUnprotectData'):
    _fn = getattr(_crypt32, _name)
    _fn.restype = w.BOOL
    _fn.argtypes = (ctypes.POINTER(_BLOB), w.LPVOID, ctypes.POINTER(_BLOB), w.LPVOID, w.LPVOID, w.DWORD,
                    ctypes.POINTER(_BLOB))
_kernel32.LocalFree.argtypes = (w.HLOCAL,)
_ENTROPY = b'ClipboardHistory/store'


def _to_blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(fn, data):
    in_blob, _b1 = _to_blob(data)
    entropy, _b2 = _to_blob(_ENTROPY)
    out_blob = _BLOB()
    if not fn(ctypes.byref(in_blob), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out_blob)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(ctypes.cast(out_blob.pbData, w.LPVOID))


def encrypt(data):
    return None if data is None else _dpapi(_crypt32.CryptProtectData, data)


def decrypt(data):
    return None if data is None else _dpapi(_crypt32.CryptUnprotectData, data)


_HASH_KEY = None


def _hash_key():
    """Random HMAC key encrypted via DPAPI, preventing brute-force guessing of short entries."""
    global _HASH_KEY
    if _HASH_KEY is None:
        if os.path.exists(HASH_KEY_PATH):
            with open(HASH_KEY_PATH, 'rb') as f:
                _HASH_KEY = decrypt(f.read())
        else:
            _HASH_KEY = os.urandom(32)
            with open(HASH_KEY_PATH, 'wb') as f:
                f.write(encrypt(_HASH_KEY))
    return _HASH_KEY


def _encrypt_text(text):
    return encrypt(text[:SEARCH_TEXT_LIMIT].encode('utf-8', 'surrogatepass')) if text else None


def _decrypt_text(data):
    return decrypt(data).decode('utf-8', 'surrogatepass') if data else None


# ---------- database ----------
def _open(path):
    is_new = not os.path.exists(path)
    conn = sqlite3.connect(path, timeout=10)
    if is_new:
        conn.execute('PRAGMA auto_vacuum=FULL')
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA secure_delete=ON')  # overwrite deleted bytes on disk
    conn.executescript(SCHEMA)
    return conn


def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return _open(path)


def _line_count(text):
    return text.count('\n') + 1 if text else 1


def _write_formats(conn, clip_id, clip_formats):
    conn.executemany('INSERT INTO FORMAT(FORMAT_NAME, BN_DATA, FORMAT_SEQ, ID_CLIP) VALUES(?,?,?,?)',
                     [(name, encrypt(zlib.compress(data, 1)), seq, clip_id)
                      for seq, (name, data) in enumerate(clip_formats)])


# ---------- content ----------
def text_from_formats(clip_formats):
    data = dict(clip_formats).get('CF_UNICODETEXT')
    return data.decode('utf-16-le', 'ignore').split('\x00', 1)[0] if data else ''


def files_from_hdrop(data):
    offset, _, _, _, wide = struct.unpack_from('<IiiiI', data, 0)
    body = data[offset:].decode('utf-16-le' if wide else 'mbcs', 'ignore')
    return [p for p in body.split('\x00') if p]


def classify(clip_formats):
    """Returns (clip_type, text) or (None, None) if nothing usable is present."""
    data = dict(clip_formats)
    if 'CF_HDROP' in data:
        files = files_from_hdrop(data['CF_HDROP'])
        if files:
            return 'FILE', '\n'.join(files)
    text = text_from_formats(clip_formats)
    if text.strip():
        lines = text.strip('\r\n').split('\n')
        multiline = len(lines) > 1 or '\t' in text
        is_table = multiline and (bool(data.keys() & TABLE_FORMATS) or all('\t' in line for line in lines[:20]))
        return ('TABLE' if is_table else 'TEXT'), text
    if data.keys() & {'CF_DIB', 'PNG'}:
        return 'IMAGE', None
    return None, None


def content_hash(clip_type, text, clip_formats):
    h = hmac.new(_hash_key(), clip_type.encode(), hashlib.sha256)
    if text is not None:
        h.update(text.encode('utf-8', 'surrogatepass'))
    else:
        data = dict(clip_formats)
        h.update(data.get('CF_DIB') or data.get('PNG') or b'')
    return h.hexdigest()


def _encode_png(width, height, rgb_rows):
    def chunk(chunk_type, data):
        body = chunk_type + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    raw = b''.join(b'\x00' + row for row in rgb_rows)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b'')


def make_thumbnail(dib, max_width=340, max_height=110):
    """Downscales a 24- or 32-bit CF_DIB to a small PNG; returns None for unsupported formats."""
    if not dib or len(dib) < 40:
        return None
    header_size, width, height, _, bits, compression = struct.unpack_from('<IiiHHI', dib, 0)
    if bits not in (24, 32) or compression not in (0, 3) or width <= 0 or height == 0:
        return None
    colors = struct.unpack_from('<I', dib, 32)[0]
    start = header_size + (12 if compression == 3 and header_size == 40 else 0) + colors * 4
    top_down = height < 0
    height = abs(height)
    bpp = bits // 8
    stride = ((width * bits + 31) // 32) * 4
    if start + stride * height > len(dib):
        return None
    scale = max(width / max_width, height / max_height, 1)
    tw, th = max(1, int(width / scale)), max(1, int(height / scale))
    cols = [int(x * scale) * bpp for x in range(tw)]
    rows = []
    for y in range(th):
        src_y = int(y * scale)
        if not top_down:
            src_y = height - 1 - src_y
        base = start + src_y * stride
        row = bytearray(tw * 3)
        row[0::3] = bytes(dib[base + c + 2] for c in cols)
        row[1::3] = bytes(dib[base + c + 1] for c in cols)
        row[2::3] = bytes(dib[base + c] for c in cols)
        rows.append(bytes(row))
    return _encode_png(tw, th, rows)


# ---------- search: decrypted text kept in memory only ----------
_INDEX = None  # {ID_CLIP: normalized text}


def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c)).casefold()


def _get_index(conn):
    global _INDEX
    if _INDEX is None:
        _INDEX = {i: normalize(_decrypt_text(t) or '') for i, t in conn.execute('SELECT ID_CLIP, BN_TEXT FROM CLIP')}
    return _INDEX


def _index_item(clip_id, text):
    if _INDEX is not None:
        _INDEX[clip_id] = normalize((text or '')[:SEARCH_TEXT_LIMIT])


def _reset_index():
    global _INDEX
    _INDEX = None


# ---------- operations ----------
def save(conn, clip_formats, clip_type, text, thumbnail, now=None):
    """Stores a copy; if identical content exists, updates its timestamp. Returns ID_CLIP."""
    now = now or time.time()
    digest = content_hash(clip_type, text, clip_formats)
    values = (clip_type, _encrypt_text(text), encrypt(thumbnail), _line_count(text),
              sum(len(d) for _, d in clip_formats))
    with conn:
        row = conn.execute('SELECT ID_CLIP FROM CLIP WHERE CONTENT_HASH=?', (digest,)).fetchone()
        if row:
            clip_id = row[0]
            conn.execute('UPDATE CLIP SET TP_CLIP=?, BN_TEXT=?, BN_THUMBNAIL=?, LINE_COUNT=?, BYTE_COUNT=?, '
                         'LAST_USED_AT=? WHERE ID_CLIP=?', values + (now, clip_id))
            conn.execute('DELETE FROM FORMAT WHERE ID_CLIP=?', (clip_id,))
        else:
            clip_id = conn.execute(
                'INSERT INTO CLIP(TP_CLIP, BN_TEXT, BN_THUMBNAIL, LINE_COUNT, BYTE_COUNT, CREATED_AT, LAST_USED_AT, '
                'CONTENT_HASH) VALUES(?,?,?,?,?,?,?,?)', values + (now, now, digest)).lastrowid
        _write_formats(conn, clip_id, clip_formats)
    _index_item(clip_id, text)
    return clip_id


def edit(conn, clip_id, text):
    """Replaces item content with plain text so stale formatting/HTML/formulas cannot mismatch."""
    new_formats = [('CF_UNICODETEXT', (text + '\x00').encode('utf-16-le', 'surrogatepass'))]
    clip_type, _ = classify(new_formats)
    if not clip_type:
        raise ValueError('Text cannot be empty')
    digest = content_hash(clip_type, text, new_formats)
    with conn:
        conn.execute('DELETE FROM CLIP WHERE CONTENT_HASH=? AND ID_CLIP<>?', (digest, clip_id))
        conn.execute('UPDATE CLIP SET TP_CLIP=?, BN_TEXT=?, BN_THUMBNAIL=NULL, LINE_COUNT=?, BYTE_COUNT=?, '
                     'CONTENT_HASH=?, LAST_USED_AT=? WHERE ID_CLIP=?',
                     (clip_type, _encrypt_text(text), _line_count(text), len(new_formats[0][1]), digest, time.time(),
                      clip_id))
        conn.execute('DELETE FROM FORMAT WHERE ID_CLIP=?', (clip_id,))
        _write_formats(conn, clip_id, new_formats)
    _reset_index()


def get_formats(conn, clip_id):
    return [(name, zlib.decompress(decrypt(data))) for name, data in conn.execute(
        'SELECT FORMAT_NAME, BN_DATA FROM FORMAT WHERE ID_CLIP=? ORDER BY FORMAT_SEQ', (clip_id,))]


def list_items(conn, query='', limit=60, offset=0):
    """Returns (pinned, recent, has_more). Each entry: (id, type, preview_text, thumbnail, pinned, last_used, lines)."""
    rows = conn.execute('SELECT ID_CLIP, IS_PINNED FROM CLIP ORDER BY IS_PINNED DESC, PIN_ORDER, LAST_USED_AT DESC').fetchall()
    if query:
        term, index = normalize(query), _get_index(conn)
        rows = [(i, p) for i, p in rows if term in index.get(i, '')]
    pinned_ids = [i for i, p in rows if p] if offset == 0 else []
    recent_ids = [i for i, p in rows if not p]
    page = recent_ids[offset:offset + limit]
    details = {}
    ids = pinned_ids + page
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for clip_id, clip_type, text, thumb, pinned, used, lines in conn.execute(
                'SELECT ID_CLIP, TP_CLIP, BN_TEXT, BN_THUMBNAIL, IS_PINNED, LAST_USED_AT, LINE_COUNT FROM CLIP '
                f'WHERE ID_CLIP IN ({",".join("?" * len(chunk))})', chunk):
            text = _decrypt_text(text)
            details[clip_id] = (clip_id, clip_type, text[:3000] if text else text, decrypt(thumb), pinned, used, lines)
    return ([details[i] for i in pinned_ids], [details[i] for i in page],
            len(recent_ids) > offset + limit)


def touch(conn, clip_id):
    with conn:
        conn.execute('UPDATE CLIP SET LAST_USED_AT=? WHERE ID_CLIP=?', (time.time(), clip_id))


def set_pinned(conn, clip_id, pinned):
    """Pinning moves the item to the top; unpinning refreshes its timestamp so it does not expire immediately."""
    with conn:
        if pinned:
            smallest = conn.execute('SELECT COALESCE(MIN(PIN_ORDER), 0) FROM CLIP WHERE IS_PINNED=1').fetchone()[0]
            conn.execute('UPDATE CLIP SET IS_PINNED=1, PIN_ORDER=? WHERE ID_CLIP=?', (smallest - 1, clip_id))
        else:
            conn.execute('UPDATE CLIP SET IS_PINNED=0, PIN_ORDER=NULL, LAST_USED_AT=? WHERE ID_CLIP=?',
                         (time.time(), clip_id))


def reorder(conn, ordered_ids):
    with conn:
        conn.executemany('UPDATE CLIP SET PIN_ORDER=? WHERE ID_CLIP=?', list(enumerate(ordered_ids)))


def delete(conn, clip_id):
    with conn:
        conn.execute('DELETE FROM CLIP WHERE ID_CLIP=?', (clip_id,))
    _reset_index()


def expire(conn, days):
    cutoff = time.time() - days * 86400
    with conn:
        count = conn.execute('DELETE FROM CLIP WHERE IS_PINNED=0 AND LAST_USED_AT<?', (cutoff,)).rowcount
    if count:
        _reset_index()
    return count


def clear_unpinned(conn):
    with conn:
        count = conn.execute('DELETE FROM CLIP WHERE IS_PINNED=0').rowcount
    _reset_index()
    return count


def stats(conn, path=DB_PATH):
    total, pinned = conn.execute('SELECT COUNT(*), COALESCE(SUM(IS_PINNED), 0) FROM CLIP').fetchone()
    mb = sum(os.path.getsize(path + s) for s in ('', '-wal') if os.path.exists(path + s)) / 2**20
    return total, pinned, mb


def format_when(epoch):
    elapsed = time.time() - epoch
    if elapsed < 60:
        return 'just now'
    if elapsed < 3600:
        return f'{int(elapsed // 60)}m ago'
    dt = datetime.datetime.fromtimestamp(epoch)
    days = (datetime.date.today() - dt.date()).days
    if days == 0:
        return dt.strftime('today %H:%M')
    if days == 1:
        return dt.strftime('yesterday %H:%M')
    return dt.strftime('%Y-%m-%d %H:%M' if days > 300 else '%b %d %H:%M')
