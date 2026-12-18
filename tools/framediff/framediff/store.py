"""A content-addressed store for captures and blobs.

Data is cut into fixed-size chunks (default 64 KiB); each chunk is named by the SHA-256 of its bytes and stored once,
compressed with zlib (the codec is a parameter: `none` or `zlib`). A blob is a manifest: a small JSON file listing its
chunks. Two blobs that share bytes share chunks, so storing a second run of nearly identical frames costs little.
Layout: <root>/chunks/ab/<sha256>.z and <root>/blobs/<sha256 of the manifest>.json. Writes go to a temporary name in the
same directory and are renamed, so a crash leaves no half chunk.
"""
import hashlib
import json
import os
import zlib

CHUNK = 64 * 1024


class Store:
    def __init__(self, root, chunk=CHUNK, codec="zlib"):
        if codec not in ("none", "zlib"):
            raise ValueError("codec must be none or zlib")
        self.root, self.chunk, self.codec = root, chunk, codec
        os.makedirs(os.path.join(root, "chunks"), exist_ok=True)
        os.makedirs(os.path.join(root, "blobs"), exist_ok=True)
        self.stats = dict(chunks_written=0, chunks_reused=0, bytes_in=0, bytes_stored=0)

    def _chunk_path(self, h):
        return os.path.join(self.root, "chunks", h[:2], h + (".z" if self.codec == "zlib" else ".raw"))

    def _put_chunk(self, data):
        h = hashlib.sha256(data).hexdigest()
        for ext in (".z", ".raw"):
            if os.path.exists(os.path.join(self.root, "chunks", h[:2], h + ext)):
                self.stats["chunks_reused"] += 1
                return h
        p = self._chunk_path(h)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        body = zlib.compress(data, 6) if self.codec == "zlib" else data
        tmp = p + ".tmp%d" % os.getpid()
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, p)
        self.stats["chunks_written"] += 1
        self.stats["bytes_stored"] += len(body)
        return h

    def _get_chunk(self, h):
        for ext, dec in ((".z", zlib.decompress), (".raw", lambda b: b)):
            p = os.path.join(self.root, "chunks", h[:2], h + ext)
            if os.path.exists(p):
                with open(p, "rb") as fh:
                    data = dec(fh.read())
                if hashlib.sha256(data).hexdigest() != h:
                    raise ValueError("chunk %s is corrupt" % h)
                return data
        raise KeyError("missing chunk %s" % h)

    def put(self, data, name=None):
        """Stores bytes; returns the blob id."""
        self.stats["bytes_in"] += len(data)
        chunks = [self._put_chunk(data[i:i + self.chunk]) for i in range(0, len(data), self.chunk)]
        man = json.dumps({"size": len(data), "chunk": self.chunk, "chunks": chunks, "name": name}, sort_keys=True).encode()
        bid = hashlib.sha256(man).hexdigest()
        p = os.path.join(self.root, "blobs", bid + ".json")
        if not os.path.exists(p):
            tmp = p + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as fh:
                fh.write(man)
            os.replace(tmp, p)
        return bid

    def put_file(self, path):
        with open(path, "rb") as fh:
            return self.put(fh.read(), os.path.basename(path))

    def manifest(self, bid):
        with open(os.path.join(self.root, "blobs", bid + ".json")) as fh:
            return json.load(fh)

    def get(self, bid):
        m = self.manifest(bid)
        data = b"".join(self._get_chunk(h) for h in m["chunks"])
        if len(data) != m["size"]:
            raise ValueError("blob %s: size %d, manifest says %d" % (bid, len(data), m["size"]))
        return data

    def ls(self):
        out = []
        for f in sorted(os.listdir(os.path.join(self.root, "blobs"))):
            if f.endswith(".json"):
                m = self.manifest(f[:-5])
                out.append((f[:-5], m["size"], m.get("name")))
        return out
