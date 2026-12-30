#!/usr/bin/env python3
"""sdk.py Xcode_27.x.{xip,aea} [/opt/bazelik/Xcode.app]: verify Apple's signature, extract the iOS SDK subset."""
import base64, collections, concurrent.futures as cf, glob, hashlib, hmac, lzma, os, re, shutil, stat, struct, subprocess, sys, tempfile, zlib
import xml.etree.ElementTree as ET
WANT = re.compile(r"(Info|version)\.plist|Developer/(Platforms/iPhoneOS\.platform/((Info|version)\.plist|Developer/(SDKs|usr/lib)(/.*)?)|"
    r"Toolchains/XcodeDefault\.xctoolchain/(ToolchainInfo\.plist|usr/(include|lib/(clang|swift/(apinotes|clang|iphoneos|host/plugins)|swift-[\d.]+/iphoneos))(/.*)?))")
# SHA-256 of Apple Root CA and Apple Root CA - G3 (apple.com/certificateauthority) -> the only issuer accepted under it
ROOTS = {"b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024": "Apple Software Update Certification Authority",
         "63343abfb89a6a03ebb57e9b3f5fa7be7c4f5c756f3017b3a8c488c3653e9179": "Apple Platform Signing ECC CA 1 - G1"}
def need(ok, msg):
    if not ok: sys.exit("error: " + msg)
def signed(ders, sig, digest, md):
    """ders = leaf, intermediate, root. Checks the chain and the signature over digest; returns the leaf's public key (DER)."""
    issuer = ROOTS.get(hashlib.sha256(ders[-1]).hexdigest()); need(issuer and len(ders) == 3, "not signed under a pinned Apple root")
    with tempfile.TemporaryDirectory() as d:
        run = lambda *a: subprocess.run(["openssl", *a], cwd=d, capture_output=True)
        for n, x in zip("lir", ders): open(d + "/" + n, "w").write("-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(x).decode() + "-----END CERTIFICATE-----\n")
        open(d + "/s", "wb").write(sig); open(d + "/h", "wb").write(digest)
        r = run("verify", "-no_check_time", "-ignore_critical", "-auth_level", "0", "-CAfile", "r", "-untrusted", "i", "l"); need(r.returncode == 0, "certificate chain: " + r.stderr.decode())
        cn = re.findall(r"commonName\s*= (.*)", run("x509", "-in", "l", "-noout", "-issuer", "-nameopt", "multiline").stdout.decode()); need(cn == [issuer], f"unexpected signer {cn}")
        r = run("pkeyutl", "-verify", "-certin", "-inkey", "l", "-in", "h", "-sigfile", "s", "-pkeyopt", "digest:" + md); need(r.returncode == 0, "bad signature")
        open(d + "/k", "wb").write(run("x509", "-in", "l", "-noout", "-pubkey").stdout)
        return run("pkey", "-pubin", "-in", "k", "-outform", "DER").stdout
def parallel(jobs):
    """Run (function, args) jobs on all cores, results in order, a bounded number in memory."""
    n, q = os.cpu_count() or 4, collections.deque()
    with cf.ThreadPoolExecutor(n) as ex:
        for f, *a in jobs:
            q.append(ex.submit(f, *a))
            if len(q) > 2 * n: yield q.popleft().result()
        while q: yield q.popleft().result()
def unxz(data, size, sha=None):
    try: out = data if len(data) == size else lzma.decompress(data, lzma.FORMAT_XZ)
    except lzma.LZMAError: out = b""
    need(len(out) == size and (sha is None or hashlib.sha256(out).digest() == sha), "corrupt chunk"); return out
class Stream:
    def __init__(s, chunks): s.it, s.b, s.p, s.pos = chunks, b"", 0, 0
    def take(s, n):
        while n:
            if s.p == len(s.b): s.b, s.p = next(s.it, None), 0; need(s.b, "archive ends early")
            k = min(n, len(s.b) - s.p); yield memoryview(s.b)[s.p:s.p + k]; s.p += k; s.pos += k; n -= k
    def read(s, n): return b"".join(s.take(n))
    def skip(s, n): collections.deque(s.take(n), 0)
def xip(f):
    """xar(Content = pbzx(xz chunks) of an odc cpio): yields path, mode, size, hard-link key, stream."""
    hs, _, tc, _, _ = struct.unpack(">HHQQI", f.read(28)[4:]); f.seek(hs); raw = f.read(tc); heap = hs + tc
    toc = ET.fromstring(zlib.decompress(raw)).find("toc"); at = lambda e: (f.seek(heap + int(e.findtext("offset"))), f.read(int(e.findtext("size"))))[1]
    c, sg = toc.find("checksum"), next(e for e in toc if e.tag.endswith("signature") and e.get("style") == "RSA"); md = c.get("style").lower()
    dg = hashlib.new(md, raw).digest(); need(at(c) == dg, "xar table of contents is corrupt")
    signed([base64.b64decode(e.text) for e in sg.iter() if e.tag.endswith("X509Certificate")], at(sg), dg, md)
    data = next(e for e in toc.iter("file") if e.findtext("name") == "Content").find("data"); ck = data.find("archived-checksum")
    left, h = int(data.findtext("length")), hashlib.new(ck.get("style").lower()); f.seek(heap + int(data.findtext("offset")))
    def rd(n): nonlocal left; b = f.read(n); need(len(b) == n <= left, "truncated .xip"); left -= n; h.update(b); return b
    def jobs():
        need(rd(12)[:4] == b"pbzx", "no pbzx stream")
        while left: size, comp = struct.unpack(">QQ", rd(16)); yield unxz, rd(comp), size
    s = Stream(parallel(jobs()))
    while True:
        b = s.read(76); need(b[:6] == b"070707", "bad cpio header"); o = lambda i, j: int(b[i:j], 8); path = s.read(o(59, 65))[:-1].decode()
        if path == "TRAILER!!!": break
        end = s.pos + o(65, 76); yield path, o(18, 24), o(65, 76), (b[6:18] if o(36, 42) > 1 else None), s, None; s.skip(end - s.pos)
    collections.deque(s.it, 0); need(h.hexdigest() == ck.text.strip(), "Content checksum mismatch")
def aea(f):
    """AEA1 profile 0 (signed, not encrypted), an xz stream per segment, holding an Apple Archive. Layout: github.com/timsutton/xaea doc/FORMAT-NOTES.md"""
    hd = f.read(12); need(hd[4:7] == bytes(3), "not a signed-only .aea"); auth = f.read(struct.unpack("<I", hd[8:])[0])
    sig, ikm, salt, rmac, rh, cm = (f.read(n) for n in (128, 32, 32, 32, 48, 32)); sha = hashlib.sha256(hd + auth + bytes(128) + ikm + salt + rmac + rh + cm)
    ders = [base64.b64decode(x) for x in re.findall(rb"-----BEGIN CERTIFICATE-----(.+?)-----END", auth, re.S)]
    point = signed(ders, sig[:sig[1] + 2], sha.digest(), "sha256")[-65:]
    mac = lambda k, d, s=b"": hmac.digest(k, s + d + struct.pack("<Q", len(s)), "sha256")
    kdf = lambda k, info, s=bytes(32): hmac.digest(hmac.digest(s, k, "sha256"), info + b"\1", "sha256")
    mk = kdf(ikm, b"AEA_AMK" + hd[4:8] + point, salt); need(mac(kdf(mk, b"AEA_RHEK"), rh, cm + auth) == rmac, "root header MAC")
    total, _, _, cap, comp, ck = struct.unpack("<QQIIBB", rh[:26]); need((comp, ck) == (120, 2), "unsupported .aea compression or checksum")
    def jobs(cm, left, k=0):
        while left:
            hs, nx, ms = f.read(cap * 40), f.read(32), f.read(cap * 32); c = kdf(mk, b"AEA_CK" + struct.pack("<I", k)); k += 1
            need(mac(kdf(c, b"AEA_CHEK"), hs, nx + ms) == cm, "cluster MAC"); cm = nx
            for o, z, h in struct.iter_unpack("<II32s", hs):
                if left: left -= o; yield unxz, f.read(z), o, h
    s, width = Stream(parallel(jobs(cm, total))), dict(zip("*1248ABCFGHIJST", (0, 1, 2, 4, 8, 2, 4, 8, 4, 20, 32, 48, 64, 8, 12)))
    while s.pos < total:
        m, z = struct.unpack("<4sH", s.read(6)); need(m in (b"AA01", b"YAA1"), "bad Apple Archive record"); r = s.read(z - 6); e, blobs, i = {}, [], 0
        while i < len(r):
            t, k = r[i:i + 3].decode(), chr(r[i + 3]); w = width[k] if k != "P" else 2 + int.from_bytes(r[i + 4:i + 6], "little")
            e[t] = r[i + 6:i + 4 + w].decode() if k == "P" else int.from_bytes(r[i + 4:i + 4 + w], "little"); i += 4 + w
            if k in "ABC": blobs.append(t)
        need("DAT" in e or not {"HLC", "SLC"} & e.keys(), "a link without data: " + e["PAT"]); kind = {68: stat.S_IFDIR, 70: stat.S_IFREG, 76: stat.S_IFLNK}[e["TYP"]]
        for t in blobs if "DAT" in blobs else blobs + ["DAT"]:
            end = s.pos + e.get(t, 0)
            if t == "DAT": yield e["PAT"], kind | e.get("MOD", 0o644) & 0o777, e.get(t, 0), None, s, e.get("LNK")
            s.skip(end - s.pos)
def main(src, dest="/opt/bazelik/Xcode.app"):
    dest = os.path.realpath(dest); new, aside, links, n = dest + ".new", dest + ".links", {}, 0
    for d in (new, aside): shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    f = open(src, "rb"); magic = f.read(4); f.seek(0); need(magic in (b"xar!", b"AEA1"), "neither a .xip nor an .aea")
    for path, mode, size, key, s, target in (xip if magic == b"xar!" else aea)(f):
        m = re.match(r"(?:\./)?[^/]+\.app/Contents/(.+)", path); rel = m[1] if m else ""; want = WANT.fullmatch(rel); reg = stat.S_ISREG(mode)
        need(".." not in path.split("/"), "unsafe path " + path); key = key if reg else None
        if not want and (not key or key in links): continue
        out = os.path.join(new, "Contents", rel) if want else os.path.join(aside, key.hex()); up = os.path.dirname(out); os.makedirs(up, exist_ok=True)
        need(os.path.realpath(up) == up, "path through a symlink: " + path); n += bool(want)
        if stat.S_ISDIR(mode): os.makedirs(out, exist_ok=True)
        elif stat.S_ISLNK(mode): os.symlink(target or s.read(size).decode(), out)
        elif key in links: os.link(links[key], out)  # its own data here is only a placeholder
        else:
            with open(out, "wb") as w: collections.deque(map(w.write, s.take(size)), 0)
            os.chmod(out, 0o755 if mode & 0o111 else 0o644); links.update({key: out} if key else {})
    sdk = new + "/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk"; need(os.path.isfile(sdk + "/SDKSettings.plist"), "no iPhoneOS SDK inside")
    swift = [re.search(r"Apple Swift version ([\d.]+)", open(p, errors="replace").read(4096)) for p in glob.glob(sdk + "/usr/lib/swift/Swift.swiftmodule/*.swiftinterface")]
    shutil.rmtree(aside); shutil.rmtree(dest + ".old", ignore_errors=True)
    if os.path.exists(dest): os.rename(dest, dest + ".old")
    os.rename(new, dest); print(f"{n} entries -> {dest}; the SDK was built by Swift {swift[0][1] if swift and swift[0] else '?'}")
if __name__ == "__main__": main(*sys.argv[1:])
