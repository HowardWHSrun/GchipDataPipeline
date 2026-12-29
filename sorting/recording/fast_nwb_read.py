"""Multi-threaded reader for gzip-compressed, chunked HDF5/NWB trace datasets.

h5py decompresses one chunk at a time under a global lock, so reading 100 s of a
32-channel shank costs ~1.2 s no matter how many threads ask.  This module reads
the compressed chunks straight from the file and inflates them in a thread pool
(zlib releases the GIL).  The bytes returned are exactly the ones h5py returns -
same filters (deflate, optionally after byte shuffle), same values, same dtype - only faster.

Usage
-----
    rec = read_nwb_recording(path)
    enable_parallel_nwb_read(rec)          # in place; no-op if the layout is unsupported

Anything the fast path does not understand (other filters, 1-D data, odd index
types) is passed through to the original h5py dataset.
"""
from __future__ import annotations

import os
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import numpy as np

_H5Z_FILTER_DEFLATE = 1
_H5Z_FILTER_SHUFFLE = 2
_POOL: Optional[ThreadPoolExecutor] = None
_POOL_LOCK = threading.Lock()


def _pool(n_threads: int) -> ThreadPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=n_threads, thread_name_prefix='h5inflate')
        return _POOL


class ParallelChunkedDataset:
    """Drop-in stand-in for a 2-D chunked h5py dataset (read-only ``ds[a:b, channels]``)."""

    def __init__(self, dset, n_threads: Optional[int] = None, allow_shuffle: bool = False):
        import h5py
        if not isinstance(dset, h5py.Dataset):
            raise TypeError('not an h5py dataset')
        if dset.ndim != 2 or dset.chunks is None:
            raise ValueError('need a 2-D chunked dataset')
        if dset.dtype.kind not in 'iuf' or not dset.dtype.isnative:
            raise ValueError(f'unsupported dtype {dset.dtype}')
        plist = dset.id.get_create_plist()
        filters = [plist.get_filter(i)[0] for i in range(plist.get_nfilters())]
        if filters not in ([], [_H5Z_FILTER_DEFLATE], [_H5Z_FILTER_SHUFFLE, _H5Z_FILTER_DEFLATE]):
            raise ValueError(f'unsupported HDF5 filter pipeline {filters}')
        if _H5Z_FILTER_SHUFFLE in filters and not allow_shuffle:
            # Measured on a tools/nwb.py file (chunks 2048 x 128, shuffle + gzip 4): 60 s of a
            # shank took 2.1 s here against 1.4 s with h5py; un-shuffling in numpy costs more
            # than the threads save. h5py reads these.
            raise ValueError('byte-shuffled data: h5py is faster')
        if dset.file.driver not in (None, 'sec2', 'windows', 'stdio'):
            raise ValueError(f'unsupported HDF5 driver {dset.file.driver}')

        self._dset = dset
        self.shape = dset.shape
        self.ndim = 2
        self.dtype = dset.dtype
        self.chunks = dset.chunks
        self._filters = filters
        self._path = dset.file.filename
        self._fill = dset.fillvalue
        self._n_threads = int(n_threads or min(16, os.cpu_count() or 4))
        self._local = threading.local()

        ct, cc = self.chunks
        nt, nc = -(-self.shape[0] // ct), -(-self.shape[1] // cc)
        self._off = np.full((nt, nc), -1, dtype=np.int64)
        self._size = np.zeros((nt, nc), dtype=np.int64)
        self._mask = np.zeros((nt, nc), dtype=np.int64)   # bit k set: filter k skipped for this chunk

        def visit(info):
            i, j = info.chunk_offset[0] // ct, info.chunk_offset[1] // cc
            self._off[i, j] = info.byte_offset
            self._size[i, j] = info.size
            self._mask[i, j] = info.filter_mask

        dset.id.chunk_iter(visit)

    # ---- h5py-like surface -------------------------------------------------------
    def __len__(self):
        return self.shape[0]

    def __getattr__(self, name):          # attrs, name, file, ... -> the real dataset
        return getattr(self._dset, name)

    def __getitem__(self, key):
        try:
            rows, cols = self._parse(key)
        except _Unsupported:
            return self._dset[key]
        return self._read(rows[0], rows[1], cols)

    # ---- internals ---------------------------------------------------------------
    def _parse(self, key):
        if not isinstance(key, tuple):
            key = (key, slice(None))
        if len(key) != 2 or not isinstance(key[0], slice):
            raise _Unsupported
        a, b, step = key[0].indices(self.shape[0])
        if step != 1:
            raise _Unsupported
        c = key[1]
        if isinstance(c, slice):
            cols = np.arange(self.shape[1])[c]
        else:
            cols = np.asarray(c)
            if cols.ndim != 1 or cols.dtype.kind not in 'iu':
                raise _Unsupported
            cols = np.where(cols < 0, cols + self.shape[1], cols)
            if cols.size and (cols.min() < 0 or cols.max() >= self.shape[1]):
                raise _Unsupported
        return (a, max(a, b)), cols.astype(np.int64)

    def _fh(self):
        fh = getattr(self._local, 'fh', None)
        if fh is None:
            fh = self._local.fh = open(self._path, 'rb', buffering=0)
        return fh

    def _chunk(self, i: int, j: int) -> Optional[np.ndarray]:
        off = self._off[i, j]
        if off < 0:
            return None                                   # never written -> fill value
        fh = self._fh()
        fh.seek(int(off))
        buf = fh.read(int(self._size[i, j]))
        mask = int(self._mask[i, j])
        for k in reversed(range(len(self._filters))):        # undo the filters, last first
            if mask >> k & 1:
                continue
            if self._filters[k] == _H5Z_FILTER_DEFLATE:
                buf = zlib.decompress(buf)
            else:                                              # shuffle: byte planes -> values
                size = self.dtype.itemsize
                buf = np.frombuffer(buf, np.uint8).reshape(size, -1).T.tobytes()
        return np.frombuffer(buf, dtype=self.dtype).reshape(self.chunks)

    def _read(self, a: int, b: int, cols: np.ndarray) -> np.ndarray:
        out = np.empty((b - a, len(cols)), dtype=self.dtype)
        if out.size == 0:
            return out
        ct, cc = self.chunks
        col_chunk = cols // cc
        jobs = []
        for j in np.unique(col_chunk):
            k = np.nonzero(col_chunk == j)[0]             # output columns served by chunk column j
            src = cols[k] - j * cc                        # their position inside the chunk
            for i in range(a // ct, (b - 1) // ct + 1):
                jobs.append((i, int(j), k, src))

        def run(batch):
            for i, j, k, src in batch:
                r0, r1 = max(a, i * ct), min(b, (i + 1) * ct)
                data = self._chunk(i, j)
                if data is None:
                    out[r0 - a:r1 - a, k] = self._fill
                elif len(k) == 1:
                    out[r0 - a:r1 - a, k[0]] = data[r0 - i * ct:r1 - i * ct, src[0]]
                else:
                    out[r0 - a:r1 - a, k] = data[r0 - i * ct:r1 - i * ct][:, src]

        n = self._n_threads
        if len(jobs) <= 2 or n <= 1:
            run(jobs)
        else:
            nb = min(len(jobs), n * 4)
            list(_pool(n).map(run, [jobs[q::nb] for q in range(nb)]))
        return out


class _Unsupported(Exception):
    pass


def enable_parallel_nwb_read(recording, n_threads: Optional[int] = None, verbose: bool = True) -> bool:
    """Swap the h5py dataset inside an NWB recording (and its parents) for the parallel reader.

    Works in place on the recording object graph and returns True if at least one
    segment was switched.  Leaves everything untouched when the layout is unsupported.
    """
    seen, switched = set(), 0

    def walk(obj):
        nonlocal switched
        if obj is None or id(obj) in seen:
            return
        seen.add(id(obj))
        for seg in getattr(obj, '_recording_segments', []):
            walk_segment(seg)
        for name in ('_parent', '_parent_recording', 'parent_recording'):
            walk(getattr(obj, name, None))
        kw = getattr(obj, '_kwargs', None)
        if isinstance(kw, dict):
            for key in ('recording', 'parent_recording'):
                walk(kw.get(key))

    def walk_segment(seg):
        nonlocal switched
        if seg is None or id(seg) in seen:
            return
        seen.add(id(seg))
        data = getattr(seg, 'electrical_series_data', None)
        if data is not None and not isinstance(data, ParallelChunkedDataset):
            try:
                seg.electrical_series_data = ParallelChunkedDataset(data, n_threads=n_threads)
                switched += 1
            except Exception as exc:
                if verbose:
                    print(f'[fast_nwb_read] keeping h5py reader ({exc})')
        for name in ('_parent_recording_segment', 'parent_recording_segment', '_parent_segment',
                     'parent_segment'):
            walk_segment(getattr(seg, name, None))

    walk(recording)
    if verbose and switched:
        print(f'[fast_nwb_read] parallel chunk reader enabled on {switched} segment(s)')
    return switched > 0
